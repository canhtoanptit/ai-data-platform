"""Structured JSON logging. Log identifiers, never content: no tokens, message text, model output or raw
tool arguments (plan rule 15)."""

import logging
from typing import Final

import structlog
from structlog.contextvars import bind_contextvars, clear_contextvars

# At INFO, httpx logs every request line — the URL, and the arguments a tool put in its path and query — and
# httpcore its connection steps. Those belong to the egress client's own records, never to the log.
QUIET_LOGGERS: Final = ("httpx", "httpcore")


def configure_logging(level: str = "INFO") -> None:
    numeric = logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(max(numeric, logging.WARNING))


def bind_request(request_id: str, trace_id: str, tenant_id: str | None = None) -> None:
    """Attach the correlation ids to every log line written while this request is handled."""
    bind_contextvars(request_id=request_id, trace_id=trace_id)
    if tenant_id is not None:
        bind_contextvars(tenant_id=tenant_id)


def clear_request() -> None:
    clear_contextvars()
