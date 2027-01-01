"""The Python adapter (WP-1.4): what it will import, what it refuses, and what it lets out."""

import sys
from pathlib import Path
from textwrap import dedent

import pytest

from aep.common.errors import PlatformError
from aep.registry.views import ToolView
from aep.sdk.testing import FakeToolContext
from aep.sdk.tools import ToolError
from aep.tools.adapters.python import PythonToolAdapter
from tests.support.pytools import ECHO, HEADER, PackFactory
from tests.support.registry import registry_with

pytestmark = pytest.mark.unit

PACKS = Path(__file__).resolve().parents[3] / "domain_packs"


def _weather_view(tier: str = "trusted_in_process") -> ToolView:
    tool = registry_with(PACKS / "sample_pack", trust_tier=tier).tool("weather_provider.current", 1)
    assert tool is not None
    return tool


def _refusal(adapter: PythonToolAdapter, view: ToolView) -> dict[str, object]:
    with pytest.raises(PlatformError) as refused:
        adapter.load(view)
    assert refused.value.code == "tool.not_registered"
    return refused.value.details


def test_the_registry_view_carries_what_the_adapter_needs() -> None:
    view = _weather_view()
    assert (view.entrypoint, view.python_package, view.granted_tier) == (
        "sample_pack.tools.weather:current_weather",
        "sample_pack",
        "trusted_in_process",
    )


def test_loads_entrypoint() -> None:
    loaded = PythonToolAdapter(PACKS).load(_weather_view())
    # 1.5.0 since WP-4.5: the mock model's compound fixture (1.4.0 since WP-4.4: the briefing answers as
    # `answer`; 1.3.0: the briefing agent; 1.2.1 since WP-4.3), and every item of a release gets a new version
    # with it (00-plan rule 7a).
    assert (loaded.tool_id, loaded.version) == ("weather_provider.current", "1.5.0")
    assert loaded.input_model.__name__ == "CurrentWeatherInput"


async def test_a_loaded_tool_runs_from_json_and_answers_in_json() -> None:
    loaded = PythonToolAdapter(PACKS).load(_weather_view())
    out = await loaded.run({"location": "hanoi"}, FakeToolContext("acme"))
    assert out == {
        "location": "hanoi",
        "temperature_c": 24.0,
        "condition": "cloudy",
        "observed_at": "2026-12-06T02:00:00Z",
        "provider": "mock",
    }


def test_rejects_module_outside_pack_package() -> None:
    adapter = PythonToolAdapter(PACKS)
    for entry in ("antigravity:x", "aep.sdk.tools:tool", "sample_pack_other.tools.weather:current_weather"):
        view = _weather_view().model_copy(update={"entrypoint": entry})
        assert _refusal(adapter, view)["reason"] == "module_outside_pack_package"
    assert "antigravity" not in sys.modules  # not even imported to find out


@pytest.mark.parametrize(
    "entry",
    [
        "../evil:f",
        "/etc/passwd:f",
        "sample_pack/tools/weather.py:current_weather",
        ".sample_pack.tools.weather:current_weather",
        "sample_pack.tools.weather",
        "sample_pack.tools.weather:current_weather; import os",
        "sample_pack..weather:current_weather",
    ],
)
def test_an_entry_point_is_a_dotted_name_and_a_function_name_and_nothing_else(entry: str) -> None:
    view = _weather_view().model_copy(update={"entrypoint": entry})
    assert _refusal(PythonToolAdapter(PACKS), view)["reason"] == "bad_entrypoint"


def test_rejects_isolated_tier() -> None:
    view = _weather_view("isolated_remote")
    assert _refusal(PythonToolAdapter(PACKS), view) == {
        "tool": "weather_provider.current",
        "reason": "tier_not_trusted",
    }
    assert _refusal(PythonToolAdapter(PACKS), _weather_view().model_copy(update={"granted_tier": None}))[
        "reason"
    ] == ("tier_not_trusted")


def test_a_tool_that_is_not_python_is_not_loaded() -> None:
    view = _weather_view().model_copy(update={"implementation_type": "http", "entrypoint": None})
    assert _refusal(PythonToolAdapter(PACKS), view)["reason"] == "not_python"


def test_a_pack_without_a_python_package_loads_nothing() -> None:
    view = _weather_view().model_copy(update={"python_package": None})
    assert _refusal(PythonToolAdapter(PACKS), view)["reason"] == "no_python_package"


def test_id_or_version_mismatch_fails_c1() -> None:
    adapter = PythonToolAdapter(PACKS)
    assert _refusal(adapter, _weather_view().model_copy(update={"tool_id": "weather_provider.other"}))[
        "reason"
    ] == ("id_mismatch")
    assert (
        _refusal(adapter, _weather_view().model_copy(update={"version": "1.0.1"}))["reason"]
        == "version_mismatch"
    )


def test_a_package_named_like_a_library_is_not_the_library_either_way() -> None:
    """A pack that declares `json` as its package is not handed the standard library's."""
    view = _weather_view().model_copy(update={"python_package": "json", "entrypoint": "json.tool:main"})
    assert _refusal(PythonToolAdapter(PACKS), view)["reason"] == "package_not_in_packs_directory"
    assert "json.tool" not in sys.modules


def test_the_package_must_be_the_one_in_the_packs_directory(tmp_path: Path) -> None:
    assert (
        _refusal(PythonToolAdapter(tmp_path), _weather_view())["reason"] == "package_not_in_packs_directory"
    )
    missing = _weather_view().model_copy(
        update={"python_package": "no_such_pack", "entrypoint": "no_such_pack.t:f"}
    )
    assert _refusal(PythonToolAdapter(PACKS), missing)["reason"] == "package_not_in_packs_directory"


def test_the_function_must_be_a_tool_of_the_pack(temp_pack: PackFactory) -> None:
    pack = temp_pack(
        HEADER
        + dedent(
            """
            async def plain(args: In, ctx: ToolContext) -> Out:
                return Out(doubled=1)

            from aep.sdk.tools import tool as _tool
            """
        ),
        module="plain",
    )
    adapter = PythonToolAdapter(pack.packs_dir)
    view = pack.view(entrypoint=f"{pack.name}.tools.plain:plain")
    assert _refusal(adapter, view)["reason"] == "not_a_tool"
    assert (
        _refusal(adapter, pack.view(entrypoint=f"{pack.name}.tools.plain:nothing"))["reason"] == "not_a_tool"
    )
    # A tool re-exported from outside the pack is not the pack's code.
    reexport = temp_pack("from aep.sdk.tools import tool\n", module="reexport")
    outside = reexport.view(entrypoint=f"{reexport.name}.tools.reexport:tool")
    assert _refusal(PythonToolAdapter(reexport.packs_dir), outside)["reason"] == "not_a_tool"


def test_a_function_imported_from_another_package_is_refused(temp_pack: PackFactory) -> None:
    other = temp_pack(ECHO)
    pack = temp_pack(f"from {other.name}.tools.double import double\n", module="borrowed")
    view = pack.view(entrypoint=f"{pack.name}.tools.borrowed:double")
    assert _refusal(PythonToolAdapter(pack.packs_dir), view)["reason"] == "function_from_outside_pack"


def test_an_exception_while_importing_never_reaches_the_caller(temp_pack: PackFactory) -> None:
    pack = temp_pack('raise RuntimeError("the secret in this message")\n', module="boom")
    adapter = PythonToolAdapter(pack.packs_dir)
    with pytest.raises(PlatformError) as refused:
        adapter.load(pack.view(entrypoint=f"{pack.name}.tools.boom:f"))
    assert refused.value.details["reason"] == "import_failed"
    assert "secret" not in str(refused.value) and refused.value.__cause__ is None


def test_a_pack_that_exits_while_importing_does_not_stop_the_process(temp_pack: PackFactory) -> None:
    pack = temp_pack("raise SystemExit(3)\n", module="leave")
    view = pack.view(entrypoint=f"{pack.name}.tools.leave:f")
    assert _refusal(PythonToolAdapter(pack.packs_dir), view)["reason"] == "import_failed"


def test_loading_is_cached_for_one_registry_revision_and_checked_again_after(temp_pack: PackFactory) -> None:
    pack = temp_pack()
    revision = [1]
    adapter = PythonToolAdapter(pack.packs_dir, lambda: revision[0])
    first = adapter.load(pack.view())
    assert adapter.load(pack.view()) is first
    revision[0] = 2
    second = adapter.load(pack.view())
    assert second is not first and adapter.load(pack.view()) is second


def test_code_imported_earlier_is_not_served_for_a_newer_manifest(temp_pack: PackFactory) -> None:
    pack = temp_pack()
    revision = [1]
    adapter = PythonToolAdapter(pack.packs_dir, lambda: revision[0])
    adapter.load(pack.view())
    revision[0] = (
        2  # the registry moved to a release whose manifest says 2.0.0; this process has 1.0.0 loaded
    )
    assert (
        _refusal(adapter, pack.view(version="2.0.0", release_id="rel_next"))["reason"] == "version_mismatch"
    )


# --- running a loaded tool: what comes out is a value or a catalogued error ---------------------------------

TOOLS = (
    HEADER
    + """

class Wrong(BaseModel):
    doubled: int


@tool(id="adapter_test.double", version="1.0.0")
async def double(args: In, ctx: ToolContext) -> Out:
    if args.n == 13:
        raise ToolError("tool.business_rule", "Thirteen is not allowed.", details={"n": 13})
    if args.n == 14:
        raise RuntimeError("password=hunter2 in the connection string")
    if args.n == 15:
        return Wrong(doubled=30)  # type: ignore[return-value]
    if args.n == 16:
        return Out.model_construct(doubled="not a number")  # a model that was never validated
    if args.n == 17:
        return {"doubled": 34}  # type: ignore[return-value]
    return Out(doubled=args.n * 2)
"""
)


async def _run(
    pack_source: str, temp_pack: PackFactory, arguments: dict[str, object], **over: object
) -> object:
    pack = temp_pack(pack_source)
    loaded = PythonToolAdapter(pack.packs_dir).load(pack.view(**over))
    return await loaded.run(arguments, FakeToolContext("acme"))  # type: ignore[arg-type]


async def test_a_tool_error_passes_with_its_catalogue_code(temp_pack: PackFactory) -> None:
    with pytest.raises(PlatformError) as err:
        await _run(TOOLS, temp_pack, {"n": 13})
    assert (err.value.code, err.value.message, err.value.details) == (
        "tool.business_rule",
        "Thirteen is not allowed.",
        {"n": 13},
    )


async def test_an_unexpected_exception_never_leaks_its_message(temp_pack: PackFactory) -> None:
    with pytest.raises(PlatformError) as err:
        await _run(TOOLS, temp_pack, {"n": 14})
    assert err.value.code == "tool.upstream_error" and err.value.details == {"unexpected": True}
    info = err.value.to_error_info().model_dump_json()
    assert "hunter2" not in info and "hunter2" not in str(err.value)
    assert err.value.__cause__ is None and err.value.__suppress_context__


async def test_arguments_are_validated_and_the_error_names_where_not_what(temp_pack: PackFactory) -> None:
    with pytest.raises(PlatformError) as err:
        await _run(TOOLS, temp_pack, {"n": "my-password-123", "extra": 1})
    assert err.value.code == "tool.input_invalid"
    assert "my-password-123" not in err.value.to_error_info().model_dump_json()
    assert {"path": "/n"} in err.value.details["violations"]  # type: ignore[operator]


@pytest.mark.parametrize("n", [15, 17])
async def test_what_the_tool_returns_must_be_its_declared_model(temp_pack: PackFactory, n: int) -> None:
    with pytest.raises(PlatformError) as err:
        await _run(TOOLS, temp_pack, {"n": n})
    assert (err.value.code, err.value.details) == ("tool.output_invalid", {"reason": "wrong_type"})


@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings")
async def test_what_the_tool_returns_is_checked_against_the_manifests_schema(temp_pack: PackFactory) -> None:
    # The model is the author's; the schema is the registry's. A model that was never validated says
    # `doubled: "not a number"`, and Pydantic would serialise it without complaint.
    with pytest.raises(PlatformError) as err:
        await _run(TOOLS, temp_pack, {"n": 16})
    assert err.value.code == "tool.output_invalid"
    violations = err.value.details["violations"]
    assert violations == [{"path": "/doubled", "message": "does not satisfy `type`"}]  # type: ignore[comparison-overlap]
    assert "not a number" not in err.value.to_error_info().model_dump_json()


async def test_a_good_answer_is_json(temp_pack: PackFactory) -> None:
    assert await _run(TOOLS, temp_pack, {"n": 4}) == {"doubled": 8}


async def test_the_authors_own_call_is_not_wrapped(temp_pack: PackFactory) -> None:
    pack = temp_pack(TOOLS)
    loaded = PythonToolAdapter(pack.packs_dir).load(pack.view())
    with pytest.raises(RuntimeError):
        await loaded(loaded.input_model(n=14), FakeToolContext("acme"))


# --- `run`, the gateway's way in (WP-3.2) -------------------------------------------------------------------


async def test_the_gateways_run_passes_what_the_tool_raised_unchanged(temp_pack: PackFactory) -> None:
    # What a failure means for the row depends on whether the tool writes: the gateway decides (02 §11.7).
    pack = temp_pack(TOOLS)
    adapter = PythonToolAdapter(pack.packs_dir)
    with pytest.raises(RuntimeError):
        await adapter.run(pack.view(), {"n": 14}, FakeToolContext("acme"))
    with pytest.raises(ToolError) as tool_error:
        await adapter.run(pack.view(), {"n": 13}, FakeToolContext("acme"))
    assert tool_error.value.code == "tool.business_rule"
    # Arguments and the answer are still checked here, as `ToolCallable.run` checks them.
    with pytest.raises(PlatformError) as invalid:
        await adapter.run(pack.view(), {"n": "x"}, FakeToolContext("acme"))
    assert invalid.value.code == "tool.input_invalid"
    assert await adapter.run(pack.view(), {"n": 4}, FakeToolContext("acme")) == {"doubled": 8}
