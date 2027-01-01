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
