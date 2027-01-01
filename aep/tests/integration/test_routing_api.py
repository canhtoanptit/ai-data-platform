"""Routing through the HTTP API with the real policy engine (WP-2.4).

`test_routing.py` runs the router on an in-memory registry and the static engine; this file runs the
composition root as the platform is built — the sample pack installed through the real installer, the tenant's
enablement in the database, OPA deciding — and reads the answers as a client sees them. The model is the
scripted fake the test container carries: no request here reaches a model gateway."""

from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from aep.runtime.container import Container
from tests.conftest import TokenHeaders
from tests.integration.test_requests_api import count, rows
from tests.support.audit_rows import audit_rows
from tests.support.registry import EnablePack

pytestmark = pytest.mark.integration

PACKS = Path(__file__).resolve().parents[3] / "domain_packs"


@pytest.fixture
async def sample(container: Container, enable_pack: EnablePack) -> None:
    await container.registry.installer.autoload(PACKS, ["sample_pack"])
    await enable_pack("acme", "sample_pack")


async def ask(
    client: httpx.AsyncClient, headers: dict[str, str], body: dict[str, Any], *, route_only: bool = True
) -> httpx.Response:
    options = {"route_only": route_only} if route_only else {}
    return await client.post("/v1/requests", json={**body, "options": options}, headers=headers)


async def test_the_weather_question_routes_to_a_direct_tool_with_no_model_call_and_no_decision_stored(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None, container: Container
) -> None:
    with structlog.testing.capture_logs() as logs:
        response = await ask(
            client, token_headers("alice"), {"input": {"text": "What is the weather in Hanoi today?"}}
        )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "completed" and result["output"] is None
    routing = result["routing"]
    assert (routing["execution_mode"], routing["capability"], routing["planner_required"]) == (
        "direct_tool",
        "weather.current.read",
        False,
    )
    assert result["usage"]["model_calls"] == 0 and result["usage"]["tool_calls"] == 0
    assert routing["intent_title"] == "Current weather"
    later = await client.get(f"/v1/requests/{result['request_id']}", headers=token_headers("alice"))
    assert later.status_code == 200 and later.json()["routing"]["intent_title"] == "Current weather"
    # A routed request is a question to the policy engine, not a decision: nothing stored, nothing audited.
    assert await count("runtime.policy_decisions", "action = 'capability.invoke'") == 0
    assert [e for e in await audit_rows("acme", "policy.evaluated")] == []
    [decided] = [
        e for e in await audit_rows("acme", "routing.decided") if e["request_id"] == result["request_id"]
    ]
    assert decided["details"]["execution_mode"] == "direct_tool"
    # The log says what was decided, in identifiers and codes; it never carries the words.
    routed = [entry for entry in logs if entry["event"] == "request.routed"]
    assert len(routed) == 1 and routed[0]["execution_mode"] == "direct_tool"
    assert "hanoi" not in repr(logs).lower() and "weather in" not in repr(logs).lower()


async def test_a_missing_entity_is_asked_for_and_the_reply_completes_the_request(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None
) -> None:
    first = (await ask(client, token_headers("alice"), {"input": {"text": "What is the weather?"}})).json()
    assert first["status"] == "waiting_input"
    assert first["clarification"] == {
        "question": "Which location?",
        "missing": ["location"],
        "options": ["Da Nang", "Hanoi", "Ho Chi Minh City"],  # the type's values, alphabetically
    }
    second = await ask(
        client,
        token_headers("alice"),
        {"input": {"text": "Hanoi"}, "conversation_id": first["conversation_id"]},
    )
    routing = second.json()["routing"]
    assert second.json()["status"] == "completed"
    assert (routing["execution_mode"], routing["entities"]["location"]["value"]) == ("direct_tool", "hanoi")
    [row] = await rows(
        "select pending_clarification as p from runtime.conversations where conversation_id = %s",
        first["conversation_id"],
    )
    assert row["p"] is None


async def test_an_unknown_request_is_refused_and_names_only_what_the_caller_may_use(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None
) -> None:
    result = (
        await ask(client, token_headers("alice"), {"input": {"text": "Book me a flight to Rome"}})
    ).json()
    assert result["status"] == "refused" and result["error"]["code"] == "capability.not_found"
    # The sample pack's routable capabilities, in the snapshot's order (the two reads of its plan intent since
    # WP-4.3, the briefing since WP-4.4).
    assert result["error"]["message"].endswith(
        "Here is what I can do for you: Compare two periods; Sales revenue; Location briefing;"
        " Current weather."
    )
    # Another tenant has not enabled the pack: nothing to list, and no capability named.
    other = (
        await ask(client, token_headers("dave"), {"input": {"text": "What is the weather in Hanoi?"}})
    ).json()
    assert other["status"] == "refused" and "Current weather" not in other["error"]["message"]
    assert "weather" not in other["error"]["message"].lower()


async def test_a_structured_call_to_a_capability_that_is_not_there_is_404_and_bad_arguments_are_422(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None
) -> None:
    unknown = await ask(
        client, token_headers("alice"), {"invoke": {"capability_id": "nothing.here", "arguments": {}}}
    )
    assert unknown.status_code == 404 and unknown.json()["code"] == "capability.not_found"
    elsewhere = await ask(
        client, token_headers("dave"), {"invoke": {"capability_id": "weather.current.read", "arguments": {}}}
    )
    assert elsewhere.status_code == 404  # the pack is not enabled in globex: it is not there for them
    invalid = await ask(
        client,
        token_headers("alice"),
        {"invoke": {"capability_id": "weather.current.read", "arguments": {"units": 3}}},
    )
    assert invalid.status_code == 422 and invalid.json()["code"] == "request.invalid"
    assert invalid.json()["reason"] == "invalid_arguments" and invalid.json()["fields"] == [
        "location",
        "units",
    ]
    missing = await ask(
        client, token_headers("alice"), {"invoke": {"capability_id": "weather.current.read", "arguments": {}}}
    )
    assert missing.status_code == 422 and missing.json()["fields"] == ["location"]
    ok = await ask(
        client,
        token_headers("alice"),
        {"invoke": {"capability_id": "weather.current.read", "arguments": {"location": "hanoi"}}},
    )
    assert ok.status_code == 200 and ok.json()["routing"]["execution_mode"] == "direct_tool"
    statuses = [
        r["status"] for r in await rows("select status from runtime.requests order by created_at, request_id")
    ]
    assert statuses.count("refused") == 4 and statuses.count("completed") == 1  # every one was stored


async def test_a_routed_weather_question_is_executed_and_answered_from_the_template(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None
) -> None:
    """WP-3.3: what used to fail saying execution was not built now runs — one tool, no model — and is
    answered from the capability's template."""
    response = await ask(
        client,
        token_headers("alice"),
        {"input": {"text": "What is the weather in Hanoi today?"}},
        route_only=False,
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "completed" and result["routing"]["execution_mode"] == "direct_tool"
    assert result["error"] is None and "24" in result["output"]["text"]
    assert result["usage"]["model_calls"] == 0 and result["usage"]["tool_calls"] == 1
