"""The Python adapter: a registered `type: python` tool becomes a callable (08 §5, §11; 02 §11.1).

This is where a pack's code is first imported, so it is the one place that decides whether to. It imports
exactly what the manifest's entry point names — `module:function` with a dotted-identifier module, never a
path, never a name taken from a request — and only when all of these hold:

* the tool is a Python tool of a pack whose release was granted `trusted_in_process` (rule C3 again, at the
  moment it matters: a tier can be changed after validation);
* the module's top-level package is the package the pack declares, and that package is found in the packs
  directory — not in the standard library or `site-packages` under the same name;
* what the function says about itself (`@tool`'s id and version) is what the registry says (rule C1 again: a
  process that imported an older version of the pack must not serve a newer manifest with old code).

A refusal is `tool.not_registered` with a fixed reason; an exception raised by the pack's own top-level code
while importing is never shown (its text is the pack's, and could carry anything).
"""

import importlib
import importlib.util
import re
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog
from pydantic import BaseModel, ValidationError

from aep.common.errors import PlatformError
from aep.common.schemas import validate_instance
from aep.common.types import JsonValue
from aep.registry.views import ToolView
from aep.sdk.tools import ToolContext, ToolError, ToolMeta

__all__ = ["PythonToolAdapter", "ToolCallable"]

_log = structlog.get_logger(__name__)
_ENTRYPOINT = re.compile(r"^(?P<module>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*):(?P<function>[A-Za-z_]\w*)$")
_PACKAGE = re.compile(r"^[A-Za-z_]\w*$")
_MAX_VIOLATIONS = 20


def _refuse(tool: ToolView, reason: str) -> PlatformError:
    # `reason` is one of a fixed set of words, so what the caller sees can be neither the pack's nor a path.
    return PlatformError("tool.not_registered", details={"tool": tool.tool_id, "reason": reason})


@dataclass(frozen=True)
class ToolCallable:
    """A loaded tool: the function with its models, and the one safe way to run it from arguments."""

    tool_id: str
    version: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    function: Callable[[Any, ToolContext], Awaitable[BaseModel]]
    output_schema: Mapping[str, JsonValue] | None

    async def __call__(self, args: BaseModel, ctx: ToolContext) -> BaseModel:
        """The tool as its author wrote it: models in, a model out. Nothing is converted or checked."""
        return await self.function(args, ctx)

    async def run(self, arguments: Mapping[str, JsonValue], ctx: ToolContext) -> dict[str, JsonValue]:
        """Validate the arguments, run the tool and validate what it returned, as JSON.

        Everything that leaves here is a value or a `PlatformError` of the `tool.*` catalogue. A tool's
        `ToolError` passes with its code; any other exception becomes `tool.upstream_error` with the
        catalogue's fixed message and `details.unexpected = true` — the gateway uses the flag to treat the
        outcome of a side-effecting call as unknown (02 §11.7). What the tool returned is checked against
        the output schema of the manifest, never trusted because the author's own model produced it.
        """
        args = self.arguments(arguments)
        try:
            result = await self.function(args, ctx)
        except ToolError as exc:
            raise PlatformError(exc.code, exc.message, details=exc.details, cause=exc) from None
        except Exception as exc:
            _log.warning("tool.unexpected_exception", tool=self.tool_id, error_type=type(exc).__name__)
            raise PlatformError("tool.upstream_error", details={"unexpected": True}) from None
        return self.output(result)

    def arguments(self, arguments: Mapping[str, JsonValue]) -> BaseModel:
        """The arguments as the tool's input model; `tool.input_invalid` naming where, never what."""
        try:
            return self.input_model.model_validate(arguments)
        except ValidationError as exc:
            where: list[JsonValue] = [
                {"path": "/" + "/".join(str(p) for p in e["loc"])} for e in exc.errors()[:_MAX_VIOLATIONS]
            ]
            raise PlatformError("tool.input_invalid", details={"violations": where}) from None

    def output(self, result: object) -> dict[str, JsonValue]:
        """What the tool returned, as JSON, checked against its declared model and the manifest's schema."""
        if not isinstance(result, self.output_model):
            raise PlatformError("tool.output_invalid", details={"reason": "wrong_type"})
        try:
            data: dict[str, JsonValue] = result.model_dump(mode="json")
        except Exception:
            raise PlatformError("tool.output_invalid", details={"reason": "not_serialisable"}) from None
        if self.output_schema is not None:
            violations = validate_instance(self.output_schema, data)
            if violations:
                shown: list[JsonValue] = [
                    {"path": v.path, "message": v.message} for v in violations[:_MAX_VIOLATIONS]
                ]
                raise PlatformError("tool.output_invalid", details={"violations": shown})
        return data


class PythonToolAdapter:
    """Loads Python tools by entry point. `revision` says which registry revision is being served: a loaded
    tool is kept for that revision and looked up again (and checked again) when it moves."""

    def __init__(self, packs_dir: Path, revision: Callable[[], int] = lambda: 0) -> None:
        self._packs_dir = packs_dir.resolve()
        self._revision = revision
        self._served: int | None = None
        self._loaded: dict[tuple[str, str, str], ToolCallable] = {}

    async def run(
        self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
    ) -> dict[str, JsonValue]:
        """The gateway's way in (`ToolAdapter`, WP-3.2): load, validate the arguments into the tool's model,
        call it, and check what it returned. Unlike `ToolCallable.run`, whatever the tool raises passes
        **unchanged** — a `ToolError`, a timeout, an `httpx.TransportError`, anything — because what a failure
        means for the row depends on whether the tool writes, and that is the gateway's to decide (02 §11.4
        step 10, §11.7). Nothing the tool raised is logged here."""
        loaded = self.load(tool)
        args = loaded.arguments(arguments)
        result = await loaded.function(args, tool_ctx)
        return loaded.output(result)

    def load(self, tool: ToolView) -> ToolCallable:
        current = self._revision()
        if current != self._served:
            self._loaded.clear()
            self._served = current
        key = (tool.tool_id, tool.version, tool.release_id)
        loaded = self._loaded.get(key)
        if loaded is None:
            loaded = self._loaded[key] = self._load(tool)
        return loaded

    def _load(self, tool: ToolView) -> ToolCallable:
        if tool.implementation_type != "python" or not tool.entrypoint:
            raise _refuse(tool, "not_python")
        if tool.granted_tier != "trusted_in_process":
            raise _refuse(tool, "tier_not_trusted")
        package = tool.python_package
        if not package or not _PACKAGE.match(package):
            raise _refuse(tool, "no_python_package")
        parts = _ENTRYPOINT.match(tool.entrypoint)
        if parts is None:
            raise _refuse(tool, "bad_entrypoint")
        module_name, function_name = parts["module"], parts["function"]
        if module_name.split(".")[0] != package:
            raise _refuse(tool, "module_outside_pack_package")
        self._require_pack_directory(tool, package)
        try:
            module = importlib.import_module(module_name)
        except (Exception, SystemExit) as exc:  # the pack's own top-level code ran
            _log.warning("tool.import_failed", tool=tool.tool_id, error_type=type(exc).__name__)
            raise _refuse(tool, "import_failed") from None
        function = getattr(module, function_name, None)
        meta: ToolMeta | None = getattr(function, "__aep_tool__", None)
        if meta is None or not callable(function):
            raise _refuse(tool, "not_a_tool")
        if getattr(function, "__module__", "").split(".")[0] != package:
            raise _refuse(tool, "function_from_outside_pack")
        if meta.id != tool.tool_id:
            raise _refuse(tool, "id_mismatch")
        if meta.version != tool.version:
            raise _refuse(tool, "version_mismatch")
        return ToolCallable(
            tool_id=meta.id,
            version=meta.version,
            input_model=meta.input_model,
            output_model=meta.output_model,
            function=function,
            output_schema=tool.output_schema,
        )

    def _require_pack_directory(self, tool: ToolView, package: str) -> None:
        """The package of that name must be the pack's directory under the packs directory. A pack whose
        package is called `json` or `aep` would otherwise be "found" where the real one is."""
        loaded = sys.modules.get(package)
        spec = loaded.__spec__ if loaded is not None else importlib.util.find_spec(package)
        locations = list(spec.submodule_search_locations or []) if spec is not None else []
        wanted = self._packs_dir / package
        if not locations or any(Path(location).resolve() != wanted for location in locations):
            raise _refuse(tool, "package_not_in_packs_directory")
