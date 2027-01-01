"""Generated policy inputs for the parity of the static engine and OPA (WP-3.1).

`generated(count, seed)` draws each field of an input from a small pool that holds the values the baseline's
rules compare — the subjects, tenants, owners and permissions they test, every known action, each tier,
mode, origin and confirmation — so that most rules both fire and stay silent across a thousand inputs. About
one in ten is then broken one way: a section removed, a key removed (absent, not null), one fact given a value
of the wrong type, an action nobody knows, or an acting agent or an approval that is not whole — among them
the two an independent differential run found the engines disagreeing on before the baseline checked those
shapes (an agent without `allowed_capabilities`, `approver_ids` given as a string). Whole inputs include a
null tenant on a tenant's action, duplicate approvers under dual control, and machines holding
`platform.audit.read`. The draws depend on the seed alone.
"""

import json
import random
from collections.abc import Iterator
from typing import Any, Final

from pydantic import JsonValue

from aep.policies.static import GOVERNED_ACTIONS, INPUT_KEYS, KNOWN_ACTIONS, SHARED_ACTIONS
from tests.support.policy_cases import CONTEXT, NEUTRAL, agent, approval

SEED: Final = 20270101

SUBJECT_IDS: Final = ["u-alice", "u-bob", "u-1"]
TENANTS: Final = ["acme", "globex"]
PERMISSIONS: Final = [
    "weather.read",
    "weather.*",
    "procurement.po.create",
    "platform.*",
    "platform.audit.read",
    "platform.tenant.admin",
    "platform.tenants.manage",
    "platform.approvals.decide",
    "platform.access.admin",
    "platform.insights.read",
    "platform.requests.inspect",
    "platform.quality.review",
    "platform.registry.review",
    "platform.subjects.lock",
    "platform.knowledge.ingest",
    "data.clearance.restricted",
]
RESOURCE_TYPES: Final = [
    "capability",
    "tool",
    "knowledge_source",
    "request",
    "conversation",
    "workflow",
    "tenant",
    "approval",
    "change",
    "subject",
    "baseline",
    "release",
]
RESOURCE_IDS: Final = [
    "weather.current.read",
    "procurement.purchase_order.create",
    "req_1",
    "u-alice",
    "u-1",
    "*",
]
PACKS: Final = [None, "sample_pack", "procurement_pack"]
UNKNOWN_ACTIONS: Final = ["tenent.admin", "capability.invokes", "approval.approve"]

MISTYPED: Final[list[tuple[str, str, Any]]] = [
    ("subject", "operator", "false"),
    ("subject", "type", "agent"),
    ("subject", "permissions", "weather.read"),
    ("subject", "id", 7),
    ("subject", "tenant_id", None),
    ("action", "name", 7),
    ("resource", "type", None),
    ("resource", "id", 5),
    ("resource", "residency", None),
    ("context", "channel", None),
    ("context", "time", 5),
    ("context", "data_residency", None),
    ("context", "tenant_settings", {"r2_requires_approval": "yes", "r3_dual_control": False}),
    ("context", "taint", {"untrusted_content": "no"}),
    ("context", "confirm_requested", "false"),
    ("context", "compensation", 0),
    ("context", "origin", "magic"),
    ("context", "confirmation", "yes"),
]
MALFORMED_AGENTS: Final[list[Any]] = [
    {"id": "sample.briefing_agent", "version": "1.0.0"},  # no allowed_capabilities
    {"id": "sample.briefing_agent", "version": "1.0.0", "allowed_capabilities": "weather.current.read"},
    {"allowed_capabilities": ["weather.current.read"]},
    {},
    "sample.briefing_agent",
]
MALFORMED_APPROVALS: Final[list[dict[str, Any]]] = [
    {"approver_ids": "u-boss"},  # a string, not a list
    {"approver_ids": ["", ""]},
    {"approver_ids": [1]},
    {"status": None},
    {"expires_at": None},
]

# Only a governed action needs these typed; for the others the same values are whole.
MISTYPED_GOVERNED: Final[list[tuple[str, str, Any]]] = [
    ("resource", "risk_tier", "R9"),
    ("resource", "risk_tier", None),
    ("resource", "side_effect", "false"),
    ("resource", "permission", None),
    ("resource", "enabled_for_tenant", None),
    ("resource", "status", 1),
    ("resource", "classification", None),
    ("resource", "execution_type", None),
    ("resource", "external_communication", "no"),
]


def _maybe(rng: random.Random, value: Any, none: float = 0.2) -> Any:
    return None if rng.random() < none else value


def _whole(rng: random.Random) -> dict[str, Any]:
    action = rng.choice(sorted(KNOWN_ACTIONS))
    governed = action in GOVERNED_ACTIONS
    subject_id = rng.choice(SUBJECT_IDS)
    subject = {
        "type": rng.choice(["user", "user", "service"]),
        "id": subject_id,
        "client_id": None,
        "tenant_id": rng.choice(TENANTS),
        "operator": rng.random() < 0.3,
        "roles": [],
        "groups": [],
        "attributes": {},
        "permissions": rng.sample(PERMISSIONS, rng.randint(0, 4)),
    }

    def fact(value: Any) -> Any:  # a governed action's capability facts are always typed
        return value if governed else _maybe(rng, value)

    resource = NEUTRAL | {
        "type": rng.choice(["capability", "tool", "knowledge_source"])
        if governed
        else rng.choice(RESOURCE_TYPES),
        "id": rng.choice(RESOURCE_IDS),
        "version": _maybe(rng, "1.0.0"),
        # A null tenant is a shared thing's; on any other action it is drawn now and then, to be refused.
        "tenant_id": rng.choice([None, *TENANTS])
        if action in SHARED_ACTIONS
        else _maybe(rng, rng.choice(TENANTS), 0.1),
        "owner_id": rng.choice([None, *SUBJECT_IDS]),
        "pack_id": rng.choice(PACKS),
        "domain": _maybe(rng, rng.choice(["sample", "procurement"])),
        "permission": fact(rng.choice(["weather.read", "procurement.po.create", "platform.tenant.admin"])),
        "execution_type": fact(rng.choice(["tool", "workflow", "retrieval"])),
        "risk_tier": fact(rng.choice(["R0", "R1", "R2", "R3", "R4"])),
        "side_effect": fact(rng.random() < 0.4),
        "external_communication": fact(rng.random() < 0.3),
        "approval_mode": rng.choice(["policy", "policy", "always", "never"]),
        "confirmation_mode": rng.choice(["auto", "auto", "always", "never"]),
        "classification": fact(rng.choice(["internal", "internal", "restricted", "public"])),
        "residency": rng.choice(["any", "any", "eu", "us"]),
        "enabled_for_tenant": fact(rng.random() < 0.85),
        "status": fact(rng.choice(["active", "active", "deprecated", "retired", "draft"])),
    }
    approvals = [
        None,
        None,
        None,
        approval(requested_by=subject_id),
        approval(requested_by=subject_id, expected_payload_hash="h2"),
        approval(requested_by=subject_id, expires_at="2026-12-31T00:00:00Z"),
        approval(requested_by=subject_id, approver_ids=[subject_id]),
        approval(requested_by=subject_id, approver_ids=["u-boss", "u-boss-2"]),
        approval(requested_by=subject_id, approver_ids=["u-boss", "u-boss"]),  # one person, twice
        approval(requested_by="u-bob"),
        approval(requested_by=subject_id, status="pending"),
    ]
    context = CONTEXT | {
        "channel": rng.choice(["portal", "api", "teams", "slack"]),
        "tenant_settings": {
            "r2_requires_approval": rng.random() < 0.5,
            "r3_dual_control": rng.random() < 0.5,
        },
        "taint": {"untrusted_content": rng.random() < 0.3},
        "origin": rng.choice(["text", "invoke", "proposal", "service"]),
        "confirm_requested": rng.random() < 0.2,
        "compensation": rng.random() < 0.1,
        "confirmation": rng.choice(["none", "none", "given", "inherited"]),
        "acting_agent": rng.choice([None, None, None, agent("weather.current.read"), agent()]),
        "approval": rng.choice(approvals),
        "data_residency": rng.choice(["any", "any", "eu", "us"]),
    }
    return {
        "subject": subject,
        "actor_chain": [{"type": subject["type"], "id": subject_id}],
        "action": {"name": action},
        "resource": resource,
        "context": context,
    }


def _break(rng: random.Random, document: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    broken: dict[str, Any] = json.loads(json.dumps(document))
    kind = rng.choice(
        ["section", "key", "mistyped", "unknown action", "malformed agent", "malformed approval"]
    )
    if kind == "section":
        section = rng.choice(sorted(INPUT_KEYS))
        del broken[section]
        return f"no {section}", broken
    if kind == "key":
        section = rng.choice(sorted(INPUT_KEYS))
        key = rng.choice(sorted(INPUT_KEYS[section]))
        del broken[section][key]
        return f"no {section}.{key}", broken
    if kind == "mistyped":
        pool = MISTYPED + (MISTYPED_GOVERNED if document["action"]["name"] in GOVERNED_ACTIONS else [])
        section, key, value = rng.choice(pool)
        broken[section][key] = value
        return f"{section}.{key} = {value!r}", broken
    if kind == "malformed agent":
        broken["context"]["acting_agent"] = rng.choice(MALFORMED_AGENTS)
        return f"acting_agent = {broken['context']['acting_agent']!r}", broken
    if kind == "malformed approval":
        patch = rng.choice(MALFORMED_APPROVALS)
        broken["context"]["approval"] = approval(requested_by=broken["subject"]["id"], **patch)
        return f"approval with {patch!r}", broken
    broken["action"]["name"] = rng.choice(UNKNOWN_ACTIONS)
    return "an unknown action", broken


def generated(count: int = 1200, seed: int = SEED) -> Iterator[tuple[str, dict[str, JsonValue]]]:
    """`(how it was made, document)`, `count` of them, about one in ten broken."""
    rng = random.Random(seed)
    for index in range(count):
        document = _whole(rng)
        if rng.random() < 0.1:
            how, document = _break(rng, document)
            yield f"#{index} {how}", document
        else:
            yield f"#{index} whole", document
