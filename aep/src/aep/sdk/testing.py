"""What a pack author tests a tool with (08 §11.2): a context in memory, and the contract check.

Nothing here talks to the platform or to the network. `FakeToolContext` offers the same doors as the
platform's context, each closed unless the test opens it: no secret, no transaction token, and an HTTP client
that refuses every request the way an empty `egress.allowedHosts` does.
"""

import asyncio
import inspect
import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, TypeVar

import httpx
from pydantic import JsonValue, SecretStr

from aep.sdk.contract import compare_schemas
from aep.sdk.pack_yaml import load_pack_yaml
from aep.sdk.tools import ActorRef, SubjectRef, ToolError, ToolLogger, ToolMeta

__all__ = ["FakeToolContext", "assert_tool_contract", "load_manifest"]

T = TypeVar("T")
_DEFAULT_NOW = datetime(2026, 12, 6, 2, 0, tzinfo=UTC)  # the fixed day the platform's own tests use


class _RecordingLogger:
    """Collects what a tool logs, so a test can assert that it did not log an argument."""

    def __init__(self, sink: list[tuple[str, str, dict[str, object]]]) -> None:
        self._sink = sink

    def _log(self, level: str, event: str, fields: dict[str, object]) -> None:
        self._sink.append((level, event, fields))

    def debug(self, event: str, **fields: object) -> None:
        self._log("debug", event, fields)

    def info(self, event: str, **fields: object) -> None:
        self._log("info", event, fields)

    def warning(self, event: str, **fields: object) -> None:
        self._log("warning", event, fields)

    def error(self, event: str, **fields: object) -> None:
        self._log("error", event, fields)


def _refuse_every_request(request: httpx.Request) -> httpx.Response:
    raise ToolError(
        "tool.egress_denied",
        f"The tool tried to reach {request.url.host!r}, which its manifest does not allow.",
        details={"host": request.url.host},
    )


class FakeToolContext:
    """A `ToolContext` for a unit test. `now` is fixed (so are the other defaults) and never advances."""

    def __init__(
        self,
        tenant_id: str,
        *,
        now: datetime | None = None,
        secrets: Mapping[str, str] | None = None,
        http: httpx.AsyncClient | None = None,
        config: Mapping[str, JsonValue] | None = None,
        request_id: str = "req_test",
        subject: SubjectRef | None = None,
        actor_chain: Sequence[ActorRef] = (),
        idempotency_key: str = "idem_test",
        deadline: datetime | None = None,
        locale: str = "en",
        timezone: str = "UTC",
        transaction_tokens: Mapping[str, str] | None = None,
    ) -> None:
        clock = now or _DEFAULT_NOW
        if clock.tzinfo is None:
            raise ValueError("`now` must be timezone-aware (UTC)")
        self.tenant_id = tenant_id
        self.request_id = request_id
        self.subject = subject or SubjectRef(id="subject_test")
        self.actor_chain = tuple(actor_chain)
        self.idempotency_key = idempotency_key
        self.deadline = deadline or clock + timedelta(seconds=10)
        self.locale = locale
        self.timezone = timezone
        self.config: Mapping[str, JsonValue] = dict(config or {})
        self._now = clock
        self._secrets = dict(secrets or {})
        self._tokens = dict(transaction_tokens or {})
        self._http = http or httpx.AsyncClient(transport=httpx.MockTransport(_refuse_every_request))
        self.logged: list[tuple[str, str, dict[str, object]]] = []

    @property
    def http(self) -> httpx.AsyncClient:
        return self._http

    async def secret(self, name: str) -> SecretStr:
        # The platform refuses a name the manifest does not declare; a test that asks for one has a bug.
        if name not in self._secrets:
            raise LookupError(f"secret {name!r} is not declared for this test context")
        return SecretStr(self._secrets[name])

    async def transaction_token(self, audience: str) -> str:
        if audience not in self._tokens:
            raise LookupError(f"no transaction token for audience {audience!r} in this test context")
        return self._tokens[audience]

    async def run_blocking(self, fn: Callable[..., T], *args: object) -> T:
        return await asyncio.to_thread(fn, *args)

    def now(self) -> datetime:
        return self._now

    def log(self) -> ToolLogger:
        return _RecordingLogger(self.logged)


# ------------------------------------------------------------------------------------------ manifests


def _find_pack_root(start: Path) -> Path:
    here = start.resolve()
    for candidate in [here, *here.parents]:
        if (candidate / "pack.yaml").is_file():
            return candidate
    raise FileNotFoundError(f"no pack.yaml above {start}")


def _inside(root: Path, rel: str) -> Path:
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts or "\\" in rel:
        raise ValueError(f"{rel!r} is not a path inside the pack")
    target = root / pure
    if target.is_symlink() or any(p.is_symlink() for p in target.parents if root in p.parents):
        raise ValueError(f"{rel!r} goes through a symbolic link")
    return target


def load_manifest(path: str, *, pack: Path | None = None) -> dict[str, Any]:
    """Read a manifest of the pack the calling test lives in (or of `pack`), by its path inside the pack."""
    if pack is None:
        caller = inspect.stack()[1].filename
        pack = _find_pack_root(Path(caller).parent)
    document = load_pack_yaml(_inside(pack, path).read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path} is not a manifest")
    return document


def assert_tool_contract(tool_fn: Callable[..., Any], manifest_path: str) -> None:
    """Fail when the tool's Pydantic models and the manifest disagree: its id, its version, its entry point,
    or the properties, types and required set of either schema. The pack's own test for rule C2."""
    meta: ToolMeta | None = getattr(tool_fn, "__aep_tool__", None)
    assert meta is not None, f"{tool_fn!r} is not decorated with @tool"
    module_file = inspect.getsourcefile(tool_fn)
    assert module_file is not None, "the tool's source file cannot be found"
    root = _find_pack_root(Path(module_file).parent)
    manifest = load_manifest(manifest_path, pack=root)
    spec = manifest["spec"]
    problems: list[str] = []
    if manifest["metadata"]["id"] != meta.id:
        problems.append(f"id: the manifest says {manifest['metadata']['id']!r}, @tool says {meta.id!r}")
    if manifest["metadata"]["version"] != meta.version:
        problems.append(
            f"version: the manifest says {manifest['metadata']['version']!r}, @tool says {meta.version!r}"
        )
    implementation = spec.get("implementation", {})
    expected = f"{tool_fn.__module__}:{tool_fn.__name__}"
    if implementation.get("type") != "python" or implementation.get("entrypoint") != expected:
        said = implementation.get("entrypoint")
        problems.append(f"entrypoint: the manifest says {said!r}, not {expected!r}")
    for key, model_schema in (
        ("inputSchema", meta.input_model.model_json_schema(mode="validation")),
        ("outputSchema", meta.output_model.model_json_schema(mode="serialization")),
    ):
        rel = spec.get(key)
        if not isinstance(rel, str):
            problems.append(f"{key}: the manifest names no schema")
            continue
        declared = json.loads(_inside(root, rel).read_text(encoding="utf-8"))
        problems += [f"{key}: {line}" for line in compare_schemas(model_schema, declared)]
    assert not problems, "the tool and its manifest disagree:\n  " + "\n  ".join(problems)
