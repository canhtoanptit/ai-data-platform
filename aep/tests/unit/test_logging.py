import json

import pytest
import structlog

from aep.observability.logging import bind_request, clear_request, configure_logging

pytestmark = pytest.mark.unit


def test_log_lines_are_json_with_correlation_ids(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    bind_request("req_X", "0" * 32, "acme")
    try:
        structlog.get_logger().info("something_happened", count=2)
        structlog.get_logger().debug("hidden_by_level")
    finally:
        clear_request()
    (line,) = capsys.readouterr().out.strip().splitlines()
    entry = json.loads(line)
    assert entry["event"] == "something_happened"
    assert (entry["request_id"], entry["trace_id"], entry["tenant_id"]) == ("req_X", "0" * 32, "acme")
    assert entry["level"] == "info"
    assert entry["timestamp"].endswith("Z")


async def test_httpx_request_lines_are_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    """At INFO, httpx writes `HTTP Request: GET <url>` — a tool's arguments in the path and query. Once
    logging is configured it writes warnings and worse only, whatever the root level (the reviewer's e6)."""
    import logging

    import httpx

    from aep.common.hosts import DeploymentHosts
    from aep.tools.egress import build_egress_client

    configure_logging("DEBUG")
    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() == logging.WARNING

    async def resolve(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    client = build_egress_client(
        ["api.example.test"],
        hosts=DeploymentHosts(),
        deadline=5,
        max_bytes=1000,
        proxy=None,
        resolver=resolve,
        inner=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
    )
    with caplog.at_level(logging.DEBUG):
        async with client:
            await client.get("https://api.example.test/items/AKIAIOSFODNN7EXAMPLE?card=4111111111111111")
    assert "AKIAIOSFODNN7EXAMPLE" not in caplog.text and "HTTP Request" not in caplog.text
