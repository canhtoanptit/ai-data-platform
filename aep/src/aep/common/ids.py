"""Identifiers: `<prefix>_<ULID>` (02 §2). IDs are opaque; never parse meaning out of them."""

import re
from enum import StrEnum

from ulid import ULID


class IdPrefix(StrEnum):
    REQUEST = "req"
    CONVERSATION = "conv"
    MESSAGE = "msg"
    PLAN = "plan"
    WORKFLOW_RUN = "wf"
    OUTPUT = "out"
    AGENT_RUN = "run"
    TOOL_EXECUTION = "tex"
    POLICY_DECISION = "pdn"
    AGENT_IDENTITY = "aid"
    SUBJECT_LOCK = "slk"
    APPROVAL_REQUEST = "apr"
    APPROVAL_DECISION = "apd"
    AUDIT_EVENT = "aud"
    OUTBOX_EVENT = "evt"
    MODEL_CALL = "mdl"
    DOCUMENT = "doc"
    CHUNK = "chk"
    EVALUATION_RUN = "evr"
    PACK_RELEASE = "rel"
    REGISTRY_TRANSITION = "rtr"
    ADMIN_CHANGE = "chg"


# 26 upper-case Crockford base-32 characters: no I, L, O or U.
_ULID_BODY = "[0-9A-HJKMNP-TV-Z]{26}"
_PATTERNS = {p: re.compile(f"{p.value}_{_ULID_BODY}") for p in IdPrefix}


def new_id(prefix: str) -> str:
    """A new identifier. An unknown prefix is a programming error (`ValueError`)."""
    return f"{IdPrefix(prefix).value}_{ULID()}"


def is_id(value: str, prefix: str) -> bool:
    """True when `value` is exactly `<prefix>_<26-character ULID>`."""
    return _PATTERNS[IdPrefix(prefix)].fullmatch(value) is not None
