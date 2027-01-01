"""The tool SDK (WP-1.4): the decorator, the error, the context, and the fact that it stands alone."""

import ast
import importlib.util
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from aep.common.errors import ERROR_CATALOGUE
from aep.sdk import ToolContext, ToolDefinitionError, ToolError, ToolMeta, tool
from aep.sdk.testing import FakeToolContext, assert_tool_contract, load_manifest
from aep.sdk.tools import TOOL_ERROR_CODES, ActorRef, SubjectRef
from tests.support.packs import pack_builder
from tests.unit.test_import_contracts import PACK_PATH

pytestmark = pytest.mark.unit

SDK_DIR = Path(__file__).resolve().parents[2] / "src" / "aep" / "sdk"


class In(BaseModel):
    model_config = ConfigDict(extra="forbid")
    n: int


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doubled: int


def test_decorator_records_models() -> None:
    @tool(id="sdk_test.double", version="2.1.0")
    async def double(args: In, ctx: ToolContext) -> Out:
        return Out(doubled=args.n * 2)

    meta = double.__aep_tool__  # type: ignore[attr-defined]
    assert meta == ToolMeta(id="sdk_test.double", version="2.1.0", input_model=In, output_model=Out)


async def test_the_decorated_function_is_the_function() -> None:
    @tool(id="sdk_test.double", version="1.0.0")
    async def double(args: In, ctx: ToolContext) -> Out:
        return Out(doubled=args.n * 2)

    assert (await double(In(n=4), FakeToolContext("acme"))).doubled == 8


def test_sync_function_rejected() -> None:
    with pytest.raises(ToolDefinitionError, match="coroutine"):

        @tool(id="sdk_test.double", version="1.0.0")  # type: ignore[type-var]
        def double(args: In, ctx: ToolContext) -> Out:
            return Out(doubled=1)


@pytest.mark.parametrize(
    "source",
    [
        "async def f(args: In) -> Out: ...",
        "async def f(args: In, ctx: ToolContext, extra: int) -> Out: ...",
        "async def f(ctx: ToolContext, args: In) -> Out: ...",
        "async def f(request: In, ctx: ToolContext) -> Out: ...",
        "async def f(args: In, ctx: ToolContext = None) -> Out: ...",
        "async def f(*, args: In, ctx: ToolContext) -> Out: ...",
        "async def f(args: In, ctx: ToolContext, *rest: int) -> Out: ...",
    ],
)
def test_wrong_signature_rejected(source: str) -> None:
    namespace: dict[str, Any] = {"In": In, "Out": Out, "ToolContext": ToolContext}
    exec(f"async def _unused(): ...\n{source}", namespace)
    with pytest.raises(ToolDefinitionError, match="exactly the parameters"):
        tool(id="sdk_test.double", version="1.0.0")(namespace["f"])


@pytest.mark.parametrize(
    "source",
    [
        "async def f(args: int, ctx: ToolContext) -> Out: ...",
        "async def f(args: In, ctx: ToolContext) -> dict: ...",
        "async def f(args: In, ctx: ToolContext): ...",
        "async def f(args, ctx) -> Out: ...",
    ],
)
def test_models_must_be_declared_by_annotation(source: str) -> None:
    namespace: dict[str, Any] = {"In": In, "Out": Out, "ToolContext": ToolContext}
    exec(source, namespace)
    with pytest.raises(ToolDefinitionError, match="Pydantic model"):
        tool(id="sdk_test.double", version="1.0.0")(namespace["f"])


def test_an_annotation_that_does_not_resolve_is_a_definition_error() -> None:
    namespace: dict[str, Any] = {"Out": Out}
    exec("async def f(args: 'Missing', ctx) -> Out: ...", namespace)
    with pytest.raises(ToolDefinitionError, match="cannot be resolved"):
        tool(id="sdk_test.double", version="1.0.0")(namespace["f"])


@pytest.mark.parametrize(
    ("tool_id", "version"), [("Weather", "1.0.0"), ("a", "1.0.0"), ("w.x", "1.0"), ("w.x", "v1")]
)
def test_id_and_version_must_have_the_documented_form(tool_id: str, version: str) -> None:
    with pytest.raises(ToolDefinitionError):
        tool(id=tool_id, version=version)


def test_tool_error_requires_catalogued_tool_code() -> None:
    assert ToolError("tool.entity_not_found", "nothing", {"entity": "x"}).details == {"entity": "x"}
    with pytest.raises(ValueError, match=r"starts with 'tool\.'"):
        ToolError("request.invalid", "not a tool code")
    with pytest.raises(ValueError, match="not a code of the error catalogue"):
        ToolError("tool.made_up", "invented")
    err = ToolError("tool.business_rule", "refused")
    assert (err.code, err.message, err.details) == ("tool.business_rule", "refused", {})


def test_the_sdk_knows_exactly_the_tool_codes_of_the_catalogue() -> None:
    # The SDK cannot import the catalogue, so its copy is compared with it here.
    assert TOOL_ERROR_CODES == {code for code in ERROR_CATALOGUE if code.startswith("tool.")}


def test_sdk_imports_nothing_from_platform() -> None:
    """The import contract holds, and — without relying on the tool that checks it — so does the source."""
    for path in sorted(SDK_DIR.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            modules = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom) and not node.level
                else []
            )
            for module in modules:
                assert (
                    module.split(".")[0] != "aep" or module == "aep.sdk" or module.startswith("aep.sdk.")
                ), (
                    path.name,
                    module,
                )
    script = Path(sys.executable).parent / "lint-imports"
    result = subprocess.run(
        [str(script), "--contract", "sdk-is-self-contained"],
        cwd=SDK_DIR.parents[2],
        capture_output=True,
        text=True,
        check=False,
        env=PACK_PATH,
    )
    assert result.returncode == 0, result.stdout + result.stderr


# --- the context: what a tool is given, field by field (02 §11.2) --------------------------------------

CONTEXT_MEMBERS = {
    "tenant_id", "request_id", "subject", "actor_chain", "idempotency_key", "deadline", "locale", "timezone",
    "config", "http", "secret", "transaction_token", "run_blocking", "now", "log",
}  # fmt: skip


def test_the_context_protocol_has_exactly_the_members_of_02_section_11_2() -> None:
    members = set(ToolContext.__protocol_attrs__)  # type: ignore[attr-defined]
    assert members == CONTEXT_MEMBERS


def test_the_fake_context_satisfies_the_protocol_and_offers_nothing_more() -> None:
    ctx = FakeToolContext("acme")
    assert isinstance(ctx, ToolContext)
    public = {name for name in dir(ctx) if not name.startswith("_")}
    # `logged` is the fake's own way to show what a tool logged; everything else is the protocol.
    assert public == CONTEXT_MEMBERS | {"logged"}


def test_a_subject_carries_no_name_no_address_no_token_and_no_permissions() -> None:
    assert set(SubjectRef.model_fields) == {"id", "type", "roles", "groups", "attributes"}
    assert set(ActorRef.model_fields) == {"type", "id", "version"}
    subject = SubjectRef(id="8f1c", roles=("employee",), attributes={"team": "ops"})
    with pytest.raises(ValueError, match=r"frozen|immutable"):
        subject.id = "other"  # type: ignore[misc]
    with pytest.raises(ValueError, match="permissions"):
        SubjectRef.model_validate({"id": "x", "permissions": ["a.b"]})


async def test_the_fake_context_defaults_are_closed_and_deterministic() -> None:
    ctx = FakeToolContext("acme")
    assert ctx.tenant_id == "acme" and ctx.now() == ctx.now() == datetime(2026, 12, 6, 2, 0, tzinfo=UTC)
    assert (ctx.locale, ctx.timezone, ctx.config, ctx.actor_chain) == ("en", "UTC", {}, ())
    with pytest.raises(LookupError):
        await ctx.secret("api_key")
    with pytest.raises(LookupError):
        await ctx.transaction_token("cube")
    with pytest.raises(ToolError) as denied:
        await ctx.http.get("http://example.invalid/x")
    assert denied.value.code == "tool.egress_denied"


async def test_the_fake_context_opens_only_what_the_test_gives_it() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": True}))
    )
    ctx = FakeToolContext(
        "acme",
        secrets={"api_key": "s3cret"},
        transaction_tokens={"cube": "tok"},
        http=client,
        config={"region": "eu"},
        now=datetime(2027, 1, 1, tzinfo=UTC),
    )
    secret = await ctx.secret("api_key")
    assert secret.get_secret_value() == "s3cret" and "s3cret" not in repr(secret)
    assert await ctx.transaction_token("cube") == "tok"
    assert (await ctx.http.get("http://api/x")).json() == {"ok": True}
    assert ctx.config == {"region": "eu"} and ctx.now().year == 2027
    assert await ctx.run_blocking(lambda a, b: a + b, 1, 2) == 3
    ctx.log().info("tool.ran", rows=3)
    assert ctx.logged == [("info", "tool.ran", {"rows": 3})]


def test_the_fake_context_refuses_a_naive_clock() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        FakeToolContext("acme", now=datetime(2027, 1, 1))  # noqa: DTZ001


# --- the contract check -----------------------------------------------------------------------------


def _load(root: Path, name: str) -> Any:
    """The tool module of a pack copy, under a module name of its own."""
    spec = importlib.util.spec_from_file_location(name, root / "tools" / "weather.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pack_copy(tmp_path: Path) -> Any:
    builder = pack_builder(tmp_path, "valid_python")
    name = "contract_copy"
    builder.mutate(
        "tools/weather-current.yaml",
        lambda d: d["spec"]["implementation"].update(entrypoint=f"{name}:current_weather"),
    )
    module = _load(builder.root, name)
    yield builder, module
    sys.modules.pop(name, None)


def test_the_contract_check_passes_for_a_pack_that_agrees(pack_copy: Any) -> None:
    _, module = pack_copy
    assert_tool_contract(module.current_weather, "tools/weather-current.yaml")


def test_the_contract_check_names_each_way_a_manifest_can_drift(pack_copy: Any) -> None:
    builder, module = pack_copy
    builder.mutate("schemas/weather-current-input.json", lambda d: d["properties"].pop("units") and None)
    builder.mutate("schemas/weather-current-output.json", lambda d: d.update(required=["location"]))
    builder.mutate(
        "tools/weather-current.yaml",
        lambda d: d["metadata"].update(id="weather_provider.other", version="2.0.0"),
    )
    with pytest.raises(AssertionError) as failure:
        assert_tool_contract(module.current_weather, "tools/weather-current.yaml")
    text = str(failure.value)
    assert "id: the manifest says 'weather_provider.other'" in text
    assert "version: the manifest says '2.0.0'" in text
    assert "inputSchema: /units: in the model only" in text
    assert "outputSchema: /: required" in text


def test_the_contract_check_refuses_a_function_that_is_not_a_tool() -> None:
    async def plain(args: In, ctx: ToolContext) -> Out: ...

    with pytest.raises(AssertionError, match="not decorated"):
        assert_tool_contract(plain, "tools/x.yaml")


def test_the_contract_check_and_load_manifest_stay_inside_the_pack(pack_copy: Any) -> None:
    builder, module = pack_copy
    for bad in ("../pack.yaml", "/etc/passwd", "tools\\x.yaml"):
        with pytest.raises(ValueError, match="not a path inside the pack"):
            load_manifest(bad, pack=builder.root)
    (builder.root / "linked.yaml").symlink_to(builder.root / "pack.yaml")
    with pytest.raises(ValueError, match="symbolic link"):
        load_manifest("linked.yaml", pack=builder.root)
    assert load_manifest("pack.yaml", pack=builder.root)["kind"] == "DomainPack"
    # With no `pack` the manifest is looked for above the calling test file; this one is in no pack.
    assert os.sep in str(Path(__file__)) and module is not None
    with pytest.raises(FileNotFoundError, match=r"no pack\.yaml"):
        load_manifest("pack.yaml")
