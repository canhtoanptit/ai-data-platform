"""The declarative HTTP adapter (05 §9, 08 §5; WP-3.2), against `respx`: no network.

The adapter is given a `ToolContext` whose `http` is a plain client that `respx` answers, so what is tested is
the adapter's own work — the URL, the query, the headers, the body, the idempotency key, the status mapping
and the response mapping. The egress client's checks have their own tests (`test_egress.py`).
"""

import json
from typing import Any

import httpx
import pytest
import respx

from aep.common.errors import PlatformError
from aep.common.types import JsonValue
from aep.registry.views import HttpToolView, ToolView
from aep.sdk.testing import FakeToolContext
from aep.sdk.tools import ToolError
from aep.tools.adapters.http import HttpToolAdapter, build_url, resolve_pointer

pytestmark = pytest.mark.unit

BASE = "https://api.testing.example"


def view(*, side_effect: bool = False, **http: Any) -> ToolView:
    spec: dict[str, Any] = {"method": "GET", "url_template": f"{BASE}/items/{{item_id}}"}
    spec.update(http)
    return ToolView(
        tool_id="testing.http_get",
        version="1.0.0",
        pack_id="testing_pack",
        release_id="rel_test",
        status="active",
        permission="testing.use",
        risk_tier="R0",
        side_effect=side_effect,
        implementation_type="http",
        auth_mode="none",
        output_trust="untrusted",
        contract_hash="sha256:test",
        allowed_hosts=["api.testing.example"],
        http=HttpToolView(**spec),
    )


def with_idempotency(tool: ToolView, **fields: Any) -> ToolView:
    return tool.model_copy(update=fields)


class Ctx(FakeToolContext):
    """The fake context, with the credential headers step 9 would have resolved."""

    def __init__(self, http: httpx.AsyncClient, headers: dict[str, str] | None = None) -> None:
        super().__init__("acme", http=http, idempotency_key="idem_0123456789abcdef0123456789abcdef")
        self.connector_headers = headers or {}


async def run(tool: ToolView, arguments: dict[str, JsonValue], **ctx: Any) -> dict[str, JsonValue]:
    async with httpx.AsyncClient() as http:
        return await HttpToolAdapter().run(tool, arguments, Ctx(http, **ctx))


@respx.mock
async def test_path_values_are_encoded() -> None:
    route = respx.get(url__startswith=BASE).mock(return_value=httpx.Response(200, json={"id": "x"}))
    await run(view(), {"item_id": "../admin"})
    sent = route.calls.last.request
    # One segment, not a step up the tree: `/items/..%2Fadmin`, never `/admin`.
    assert sent.url.raw_path == b"/items/..%2Fadmin"
    for value, raw in (
        ("a b/c?d#e", b"/items/a%20b%2Fc%3Fd%23e"),
        ("100%", b"/items/100%25"),
        (42, b"/items/42"),
    ):
        await run(view(), {"item_id": value})
        assert route.calls.last.request.url.raw_path == raw


async def test_a_dot_segment_value_is_refused() -> None:
    for value in (".", ".."):
        with pytest.raises(PlatformError) as error:
            await run(view(), {"item_id": value})
        assert error.value.code == "tool.input_invalid" and error.value.details["reason"] == "dot_segment"


async def test_missing_empty_or_structured_path_value_is_refused() -> None:
    for arguments, reason in (
        ({}, "missing"),
        ({"item_id": ""}, "empty"),
        ({"item_id": {"a": 1}}, "not_a_scalar"),
    ):
        with pytest.raises(PlatformError) as error:
            await run(view(), arguments)  # type: ignore[arg-type]
        assert (error.value.code, error.value.details["reason"]) == ("tool.input_invalid", reason)


@respx.mock
async def test_host_cannot_come_from_argument() -> None:
    route = respx.get(url__startswith=BASE).mock(return_value=httpx.Response(200, json={}))
    for value in ("evil.example.net", "@evil.example.net", "//evil.example.net/x", "x:y@evil.example.net"):
        await run(view(), {"item_id": value})
        assert route.calls.last.request.url.host == "api.testing.example"
    # A placeholder in the template's origin is refused outright (rule SF7 says so at validation too).
    for template in ("https://{host}/items", "https://api.testing.example:{port}/x", "{scheme}://x/y"):
        tool = view(url_template=template)
        with pytest.raises(PlatformError) as error:
            build_url(tool, template, {"host": "evil.example.net", "port": 1, "scheme": "http"})
        assert error.value.code == "tool.not_registered"
    with pytest.raises(PlatformError):
        build_url(view(), f"{BASE}/x#{{frag}}", {"frag": "y"})


@respx.mock
async def test_query_headers_and_body_take_whole_values() -> None:
    route = respx.post(f"{BASE}/orders").mock(return_value=httpx.Response(201, json={"order": {"id": "o1"}}))
    tool = view(
        method="POST",
        url_template=f"{BASE}/orders",
        query={"dry": "{dry}", "tag": "{tags}", "absent": "{nothing}", "fixed": "v1"},
        headers={"Accept": "application/json", "X-Customer": "{customer.id}", "X-Absent": "{nothing}"},
        body={"qty": "{qty}", "customer": {"id": "{customer.id}"}, "note": "{nothing}", "kind": "standard"},
        response_mapping={"id": "/order/id"},
    )
    output = await run(tool, {"dry": False, "tags": ["a", "b"], "customer": {"id": "c-9"}, "qty": 3})
    assert output == {"id": "o1"}
    sent = route.calls.last.request
    assert sent.url.params.multi_items() == [("dry", "false"), ("tag", "a"), ("tag", "b"), ("fixed", "v1")]
    assert sent.headers["x-customer"] == "c-9" and "x-absent" not in sent.headers
    # Typed: the number stays a number; an absent argument leaves its field out.
    assert json.loads(sent.content) == {"qty": 3, "customer": {"id": "c-9"}, "kind": "standard"}


async def test_a_placeholder_inside_text_is_refused_never_concatenated() -> None:
    for spec in (
        {"query": {"q": "name:{name}"}},
        {"headers": {"X-Name": "Bearer {name}"}},
        {"method": "POST", "body": {"text": "Hello {name}"}},
    ):
        with pytest.raises(PlatformError) as error:
            await run(view(**spec), {"item_id": "1", "name": "x"})
        assert error.value.code == "tool.not_registered"


async def test_a_header_value_with_a_control_character_or_non_ascii_is_refused() -> None:
    tool = view(headers={"X-Name": "{name}"})
    for value, reason in (("a\r\nX-Injected: 1", "control_character"), ("café", "not_ascii")):
        with pytest.raises(PlatformError) as error:
            await run(tool, {"item_id": "1", "name": value})
        assert error.value.details["reason"] == reason


@respx.mock
async def test_response_mapping() -> None:
    body = {"item": {"id": "i-1", "name": "Widget", "tags": ["x", "y"], "a/b": 1, "m~n": 2}, "noise": "drop"}
    respx.get(url__startswith=BASE).mock(return_value=httpx.Response(200, json=body))
    tool = view(
        response_mapping={
            "id": "/item/id",
            "name": "/item/name",
            "second_tag": "/item/tags/1",
            "slash": "/item/a~1b",
            "tilde": "/item/m~0n",
            "missing": "/item/price",
            "out_of_range": "/item/tags/9",
        }
    )
    output = await run(tool, {"item_id": "i-1"})
    # A pointer that names nothing leaves its field out: the output schema decides whether that is allowed.
    assert output == {"id": "i-1", "name": "Widget", "second_tag": "y", "slash": 1, "tilde": 2}


@respx.mock
async def test_without_a_mapping_the_body_is_the_output() -> None:
    respx.get(url__startswith=BASE).mock(return_value=httpx.Response(200, json={"id": "i-1"}))
    assert await run(view(), {"item_id": "i-1"}) == {"id": "i-1"}
    respx.get(url__startswith=BASE).mock(return_value=httpx.Response(200, json=[1, 2]))
    with pytest.raises(PlatformError) as error:
        await run(view(), {"item_id": "i-1"})
    assert error.value.details == {"reason": "not_an_object"}


@respx.mock
async def test_a_body_that_is_not_json_is_output_invalid() -> None:
    # `1e999` and `-1e999` are valid JSON numbers that parse to infinity: refused like NaN (round 3).
    for content in (
        b"<html>upstream page</html>",
        b'{"n": NaN}',
        b"[" * 100_000,
        b'{"item": {"id": "1", "price": 1e999}}',
        b'{"item": {"id": "1", "price": -1e999}}',
        b"",
    ):
        respx.get(url__startswith=BASE).mock(return_value=httpx.Response(200, content=content))
        with pytest.raises(PlatformError) as error:
            await run(view(), {"item_id": "1"})
        assert error.value.code == "tool.output_invalid" and error.value.details == {"reason": "not_json"}


def test_resolve_pointer() -> None:
    document = {"a": [{"b": 1}], "": 2}
    assert resolve_pointer(document, "") == document
    assert resolve_pointer(document, "/a/0/b") == 1
    assert resolve_pointer(document, "/") == 2
    for pointer in ("a", "/a/01", "/a/-", "/a/0/b/c", "/x"):
        with pytest.raises(KeyError):
            resolve_pointer(document, pointer)


@pytest.mark.parametrize(
    ("status", "side_effect", "code"),
    [
        (404, False, "tool.entity_not_found"),
        (409, False, "tool.business_rule"),
        (422, True, "tool.business_rule"),
        (429, False, "tool.rate_limited"),
        (400, False, "tool.upstream_error"),
        (401, False, "tool.upstream_error"),
        (403, True, "tool.upstream_error"),
        (500, False, "tool.upstream_unavailable"),
        (503, False, "tool.upstream_unavailable"),
        (500, True, "tool.outcome_unknown"),
        (502, True, "tool.outcome_unknown"),
        (304, False, "tool.upstream_error"),
    ],
)
@respx.mock
async def test_status_mapping(status: int, side_effect: bool, code: str) -> None:
    respx.route(url__startswith=BASE).mock(return_value=httpx.Response(status, text="upstream says no"))
    method = "POST" if side_effect else "GET"
    with pytest.raises(ToolError) as error:
        await run(view(side_effect=side_effect, method=method), {"item_id": "1"})
    assert error.value.code == code and error.value.details == {"status": status}


@respx.mock
async def test_idempotency_header_sent() -> None:
    route = respx.route(url__startswith=BASE).mock(return_value=httpx.Response(200, json={}))
    key = "idem_0123456789abcdef0123456789abcdef"
    supported = with_idempotency(view(method="POST"), idempotency_supported=True)
    await run(supported, {"item_id": "1"})
    assert route.calls.last.request.headers["idempotency-key"] == key
    named = with_idempotency(
        view(method="POST"), idempotency_supported=True, idempotency_key_header="X-Request-Id"
    )
    await run(named, {"item_id": "1"})
    assert route.calls.last.request.headers["x-request-id"] == key
    # Named without support: sent anyway, so a `reconcile` look-up can find the record by it (05 §9).
    field = with_idempotency(view(method="POST", body={"qty": "{qty}"}), idempotency_key_field="client_ref")
    await run(field, {"item_id": "1", "qty": 2})
    assert json.loads(route.calls.last.request.content) == {"qty": 2, "client_ref": key}
    assert "idempotency-key" not in route.calls.last.request.headers
    # Neither supported nor named: not sent.
    await run(view(), {"item_id": "1"})
    assert "idempotency-key" not in route.calls.last.request.headers


@respx.mock
async def test_credential_headers_are_added_last() -> None:
    route = respx.get(url__startswith=BASE).mock(return_value=httpx.Response(200, json={}))
    tool = view(headers={"X-Api-Key": "{spoof}"})
    await run(tool, {"item_id": "1", "spoof": "from-the-caller"}, headers={"X-Api-Key": "from-the-secret"})
    assert route.calls.last.request.headers["x-api-key"] == "from-the-secret"


@respx.mock
async def test_upstream_text_not_in_error() -> None:
    marker = "UPSTREAM-SECRET-TEXT"
    for status in (400, 404, 409, 500):
        respx.route(url__startswith=BASE).mock(
            return_value=httpx.Response(status, json={"error": marker, "trace": marker})
        )
        with pytest.raises(ToolError) as error:
            await run(view(), {"item_id": "1"})
        assert marker not in str(error.value) and marker not in json.dumps(error.value.details)
        assert marker not in error.value.message


async def test_a_tool_that_is_not_http_is_refused() -> None:
    tool = view().model_copy(update={"http": None})
    with pytest.raises(PlatformError) as error:
        await run(tool, {"item_id": "1"})
    assert error.value.details["reason"] == "not_http"
