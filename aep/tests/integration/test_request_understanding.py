"""A text request is understood before it is refused (WP-2.3): the sample pack installed through the real
installer into `aep_test`, the classifier reading what the database holds, the null router refusing as
before."""

from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from aep.runtime.container import Container
from tests.conftest import TokenHeaders
from tests.support.db import admin_conn
from tests.support.registry import EnablePack

pytestmark = pytest.mark.integration

PACKS = Path(__file__).resolve().parents[3] / "domain_packs"


@pytest.fixture
async def sample(container: Container, enable_pack: EnablePack) -> None:
    await container.registry.installer.autoload(PACKS, ["sample_pack"])
    await enable_pack("acme", "sample_pack")


async def ask(
    client: httpx.AsyncClient, headers: dict[str, str], body: Any
) -> tuple[dict[str, Any], list[Any]]:
    with structlog.testing.capture_logs() as logs:
        response = await client.post("/v1/requests", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json(), [entry for entry in logs if entry["event"] == "request.understood"]


async def test_the_gazetteer_is_in_the_registry_not_only_on_disk(container: Container, sample: None) -> None:
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select manifest->'spec'->'values' from control.registry_item_versions "
            "where kind = 'entity_type' and item_id = 'sample.location'"
        )
        row = await cursor.fetchone()
    assert row is not None and row[0]["danang"] == ["Da Nang", "Danang"]
    snapshot = await container.registry.cache.current()
    [location] = snapshot.entity_types_for("acme")
    assert location.values["hcmc"] == ["Ho Chi Minh City", "Saigon", "HCMC"]


async def test_a_weather_question_is_classified_by_its_pattern_and_routed(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None
) -> None:
    result, logs = await ask(
        client, token_headers("alice"), {"input": {"text": "What is the weather in Hanoi today?"}}
    )
    # Routed to the direct path; until WP-3.3 builds the executor what would run says so (WP-2.4).
    assert result["status"] == "failed" and result["routing"]["execution_mode"] == "direct_tool"
    assert result["error"]["message"] == "execution is not available in this build"
    [line] = logs
    assert (line["classifier"], line["intent_id"], line["confidence"]) == (
        "rules",
        "weather.current_conditions",
        0.95,
    )
    assert line["entities"] == ["date_expression", "location"] and line["outcome"] == "accepted"
    assert line["request_id"] == result["request_id"]
    assert "hanoi" not in repr(line).lower()  # no message text, no entity value


async def test_hello_is_classified_as_nothing(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None
) -> None:
    result, logs = await ask(client, token_headers("alice"), {"input": {"text": "hello"}})
    assert result["status"] == "refused" and result["error"]["code"] == "capability.not_found"
    [line] = logs
    assert (line["classifier"], line["intent_id"], line["outcome"]) == ("llm", None, "unknown")


async def test_a_tenant_whose_pack_is_not_enabled_is_classified_against_nothing(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None
) -> None:
    result, logs = await ask(
        client, token_headers("dave"), {"input": {"text": "What is the weather in Hanoi?"}}
    )
    assert result["status"] == "refused"
    [line] = logs
    assert (
        line["intent_id"] is None and line["classifier"] == "rules"
    )  # globex has no intents: nothing to ask


async def test_a_structured_call_is_not_classified(
    client: httpx.AsyncClient, token_headers: TokenHeaders, sample: None
) -> None:
    _, logs = await ask(
        client,
        token_headers("alice"),
        {"invoke": {"capability_id": "weather.current.read", "arguments": {"location": "hanoi"}}},
    )
    assert logs == []


async def test_the_template_is_stored_with_the_capability_and_the_snapshot_serves_it(
    container: Container, sample: None
) -> None:
    written = "templates/weather-current.md.j2"
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select files from control.registry_item_versions "
            "where kind = 'capability' and item_id = 'weather.current.read'"
        )
        row = await cursor.fetchone()
    assert row is not None and list(row[0]) == [written]
    snapshot = await container.registry.cache.current()
    capability = snapshot.capability("weather.current.read")
    assert capability is not None and capability.files[written] == row[0][written]
