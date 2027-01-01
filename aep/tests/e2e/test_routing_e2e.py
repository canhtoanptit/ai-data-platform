"""Routing against the running stack (WP-2.4): real Keycloak tokens, the real policy engine, the sample pack
the development stack installs. The model is the mock behind LiteLLM; nothing here needs it — the weather
questions are settled by a pattern, and what is asked of an unknown request is refused before any execution.

Needs `make aep-up`. A test whose service is unreachable skips and says so."""

import os
import socket
from functools import cache
from typing import Any

import httpx
import pytest

from aep.devtools.dev_token import fetch_user_token

pytestmark = pytest.mark.e2e

KEYCLOAK_PORT = int(os.environ.get("KEYCLOAK_PORT", "8180"))
AEP_PORT = int(os.environ.get("AEP_PORT", "8100"))
ISSUER = f"http://localhost:{KEYCLOAK_PORT}/realms/aep"
API = f"http://localhost:{AEP_PORT}"


@cache
def _listening(port: int) -> bool:
    try:
        with socket.create_connection(("localhost", port), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture(autouse=True)
def stack() -> None:
    for service, port in (("keycloak", KEYCLOAK_PORT), ("aep-api", AEP_PORT)):
        if not _listening(port):
            pytest.skip(f"{service} unreachable on localhost:{port} — run `make aep-up`")


def ask(user: str, body: dict[str, Any], *, route_only: bool = True) -> httpx.Response:
    token = fetch_user_token(user, issuer=ISSUER)
    options = {"route_only": True} if route_only else {}
    return httpx.post(
        f"{API}/v1/requests",
        json={**body, "options": options},
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )


def test_the_weather_question_is_routed_to_a_direct_tool_with_no_model_call() -> None:
    response = ask("alice", {"input": {"text": "What is the weather in Hanoi today?"}})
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


def test_a_missing_entity_is_asked_for_and_the_reply_completes_it() -> None:
    first = ask("alice", {"input": {"text": "What is the weather?"}}).json()
    assert first["status"] == "waiting_input" and first["clarification"]["missing"] == ["location"]
    second = ask("alice", {"input": {"text": "Hanoi"}, "conversation_id": first["conversation_id"]}).json()
    assert second["status"] == "completed" and second["routing"]["execution_mode"] == "direct_tool"
    assert second["routing"]["entities"]["location"]["value"] == "hanoi"


def test_an_unknown_request_is_refused_naming_only_what_the_caller_may_use() -> None:
    result = ask("alice", {"input": {"text": "Book me a flight to Rome"}}).json()
    assert result["status"] == "refused" and result["error"]["code"] == "capability.not_found"
    # The sample pack's routable capabilities, in the snapshot's order (its plan intent's two reads since
    # WP-4.3, the briefing since WP-4.4).
    assert result["error"]["message"].endswith(
        "Here is what I can do for you: Compare two periods; Sales revenue; Location briefing;"
        " Current weather."
    )


def test_a_structured_call_to_a_capability_that_is_not_there_is_404() -> None:
    response = ask("alice", {"invoke": {"capability_id": "nothing.here", "arguments": {}}})
    assert response.status_code == 404 and response.json()["code"] == "capability.not_found"
    invalid = ask("alice", {"invoke": {"capability_id": "weather.current.read", "arguments": {"units": 3}}})
    assert invalid.status_code == 422 and invalid.json()["fields"] == ["location", "units"]
