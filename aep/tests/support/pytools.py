"""Python tools in a temporary pack, and the registry view of one: for tests of the adapter (WP-1.4).

A pack's package is imported by name and stays in `sys.modules` for the life of the process, so every test
that writes a pack gives it a name of its own and the fixture removes it again.
"""

import itertools
import sys
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from aep.registry.views import ToolView

_NAMES = itertools.count(1)

HEADER = """
from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, ToolError, tool


class In(BaseModel):
    model_config = ConfigDict(extra="forbid")
    n: int


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doubled: int
"""

ECHO = (
    HEADER
    + """

@tool(id="adapter_test.double", version="1.0.0")
async def double(args: In, ctx: ToolContext) -> Out:
    return Out(doubled=args.n * 2)
"""
)

OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"doubled": {"type": "integer"}},
    "required": ["doubled"],
}


class TempPack:
    def __init__(self, root: Path, name: str) -> None:
        self.root, self.name = root, name

    @property
    def packs_dir(self) -> Path:
        return self.root

    def view(self, **over: object) -> ToolView:
        fields: dict[str, object] = {
            "tool_id": "adapter_test.double",
            "version": "1.0.0",
            "pack_id": self.name,
            "release_id": f"rel_{self.name}",
            "status": "active",
            "permission": "adapter.use",
            "risk_tier": "R0",
            "side_effect": False,
            "implementation_type": "python",
            "auth_mode": "none",
            "output_trust": "trusted",
            "output_schema": OUTPUT_SCHEMA,
            "contract_hash": "sha256:test",
            "entrypoint": f"{self.name}.tools.double:double",
            "python_package": self.name,
            "granted_tier": "trusted_in_process",
        }
        fields.update(over)
        return ToolView.model_validate(fields)


PackFactory = Callable[..., TempPack]


@pytest.fixture
def temp_pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[PackFactory]:
    made: list[str] = []

    def make(source: str = ECHO, *, module: str = "double") -> TempPack:
        name = f"adaptertest{next(_NAMES)}"
        package = tmp_path / name
        (package / "tools").mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (package / "tools" / "__init__.py").write_text("")
        (package / "tools" / f"{module}.py").write_text(textwrap.dedent(source))
        monkeypatch.syspath_prepend(str(tmp_path))
        made.append(name)
        return TempPack(tmp_path, name)

    yield make
    for name in [m for m in list(sys.modules) if m.split(".")[0] in made]:
        del sys.modules[name]
