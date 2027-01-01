"""Policy inputs with the answer the baseline gives (04 §4.3), shared by the static engine's tests and the
parity test against OPA (`test_static_and_opa_agree`).

Each case is a complete input of 02 §12.1 — `NEUTRAL` and `CONTEXT` carry every key, and `PolicyInput`
refuses one it does not list — with the reasons, and the two obligations, the rules must produce. The
static tests assert those answers; the parity test asserts that OPA gives the same for every case, so a
rule changed on one side only is caught by whichever cases exercise it.
"""

import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import JsonValue

from aep.policies.models import PolicyInput
from aep.policies.static import PackRules

NEUTRAL: dict[str, Any] = {
    "type": "tenant",
    "id": "*",
    "version": None,
    "tenant_id": None,
    "owner_id": None,
    "pack_id": None,
    "domain": None,
    "permission": None,
    "execution_type": None,
    "risk_tier": None,
    "side_effect": None,
    "external_communication": None,
    "approval_mode": "policy",
    "confirmation_mode": "auto",
    "classification": None,
    "residency": "any",
    "enabled_for_tenant": None,
    "status": None,
}

WEATHER: dict[str, Any] = NEUTRAL | {
    "type": "capability",
    "id": "weather.current.read",
    "version": "1.0.0",
    "pack_id": "sample_pack",
    "domain": "sample",
    "permission": "weather.read",
    "execution_type": "tool",
    "risk_tier": "R1",
    "side_effect": False,
    "external_communication": False,
    "classification": "internal",
    "enabled_for_tenant": True,
    "status": "active",
}

PURCHASE_ORDER: dict[str, Any] = WEATHER | {
    "id": "procurement.purchase_order.create",
    "pack_id": "procurement_pack",
    "domain": "procurement",
    "permission": "procurement.po.create",
    "risk_tier": "R2",
    "side_effect": True,
}

R3 = PURCHASE_ORDER | {"risk_tier": "R3"}

CONTEXT: dict[str, Any] = {
    "request_id": "req_01",
    "channel": "portal",
    "execution_mode": None,
    "environment": "test",
    "time": "2027-01-01T00:00:00Z",
    "tenant_settings": {"r2_requires_approval": False, "r3_dual_control": False},
    "taint": {"untrusted_content": False},
    "origin": "invoke",
    "confirm_requested": False,
    "compensation": False,
    "confirmation": "none",
    "acting_agent": None,
    "approval": None,
    "arguments_summary": None,
    "data_residency": "any",
}

EVERYTHING = ["platform.*", "data.*", "weather.*", "procurement.*"]


def person(sub: str, tenant: str, operator: bool, permissions: list[str]) -> dict[str, Any]:
    return {
        "type": "user",
        "id": sub,
        "client_id": None,
        "tenant_id": tenant,
        "operator": operator,
        "roles": [],
        "groups": [],
        "attributes": {},
        "permissions": permissions,
    }


def machine(sub: str, tenant: str, operator: bool, permissions: list[str]) -> dict[str, Any]:
    return person(sub, tenant, operator, permissions) | {"type": "service", "client_id": "release-pipeline"}


ALICE = person("u-alice", "acme", True, ["weather.read", "procurement.po.create"])
OPERATOR = person("u-carol", "acme", True, ["platform.tenants.manage"])
GRACE = person("u-grace", "globex", False, ["platform.tenant.admin", "platform.access.admin"])


def of_tenant(kind: str, id_: str, tenant: str | None, owner: str | None, **more: Any) -> dict[str, Any]:
    return NEUTRAL | {"type": kind, "id": id_, "tenant_id": tenant, "owner_id": owner} | more


def doc(
    subject: dict[str, Any], action: str, resource: dict[str, Any], **context: Any
) -> dict[str, JsonValue]:
    """A complete input; `PolicyInput` refuses a key 02 §12.1 does not list."""
    document = {
        "subject": subject,
        "actor_chain": [{"type": subject["type"], "id": subject["id"]}],
        "action": {"name": action},
        "resource": NEUTRAL | resource,
        "context": CONTEXT | context,
    }
    return PolicyInput.model_validate(document).document()


def approval(**patch: Any) -> dict[str, Any]:
    return {
        "approval_id": "apr_01",
        "status": "approved",
        "payload_hash": "h1",
        "expected_payload_hash": "h1",
        "approver_ids": ["u-boss"],
        "requested_by": "u-alice",
        "expires_at": "2027-01-02T00:00:00Z",
    } | patch


def agent(*allowed: str) -> dict[str, Any]:
    return {"id": "sample.briefing_agent", "version": "1.0.0", "allowed_capabilities": list(allowed)}


@dataclass(frozen=True)
class Case:
    name: str
    document: dict[str, JsonValue]
    reasons: list[str]
    approval: bool = False
    confirmation: bool = False
    packs: dict[str, PackRules] = field(default_factory=dict)

    @property
    def whole(self) -> bool:
        return "input.invalid" not in self.reasons


def broken(
    document: dict[str, JsonValue],
    *,
    without_section: str | None = None,
    without_key: tuple[str, str] | None = None,
    patch: tuple[str, str, Any] | None = None,
) -> dict[str, JsonValue]:
    """A copy of a whole input made not whole — a section gone, a key gone (absent, not null), or one fact
    set to a value of the wrong type. Raw: it never goes through `PolicyInput`, which would refuse it."""
    copy: dict[str, Any] = json.loads(json.dumps(document))
    if without_section is not None:
        del copy[without_section]
    if without_key is not None:
        section, key = without_key
        del copy[section][key]
    if patch is not None:
        section, key, value = patch
        copy[section][key] = value
    return copy


TAINTED = {"untrusted_content": True}
DUAL = {"r2_requires_approval": False, "r3_dual_control": True}
MAIL = WEATHER | {"id": "mail.send", "external_communication": True}

CASES: list[Case] = [
    Case("allow", doc(ALICE, "capability.invoke", WEATHER), ["ok"]),
    Case("wildcard", doc(person("u-1", "acme", True, ["weather.*"]), "capability.invoke", WEATHER), ["ok"]),
    Case(
        "permission.missing",
        doc(person("u-1", "acme", True, []), "capability.invoke", WEATHER),
        ["permission.missing"],
    ),
    Case(
        "tenant.mismatch",
        doc(ALICE, "request.read", of_tenant("request", "req_2", "globex", "u-alice")),
        ["tenant.mismatch"],
    ),
    Case(
        "operator reaches tenants.manage",
        doc(OPERATOR, "tenants.manage", of_tenant("tenant", "globex", "globex", None)),
        ["ok"],
    ),
    Case(
        "operator does not reach tenant.admin",
        doc(
            OPERATOR | {"permissions": EVERYTHING},
            "tenant.admin",
            of_tenant("tenant", "globex", "globex", None),
        ),
        ["tenant.mismatch"],
    ),
    Case(
        "scope.operator_only",
        doc(
            person("u-grace", "globex", False, ["platform.registry.submit"]),
            "registry.submit",
            of_tenant("release", "*", None, None),
        ),
        ["scope.operator_only"],
    ),
    Case(
        "operator tenant without the permission",
        doc(ALICE, "tenants.manage", of_tenant("tenant", "acme", "acme", None)),
        ["permission.missing"],
    ),
    Case(
        "service.not_permitted",
        doc(
            machine("svc-1", "acme", True, EVERYTHING),
            "access.admin",
            of_tenant("tenant", "acme", "acme", None),
        ),
        ["service.not_permitted"],
    ),
    Case(
        "machine may submit a release",
        doc(
            machine("svc-1", "acme", True, ["platform.registry.submit"]),
            "registry.submit",
            of_tenant("release", "*", None, None),
        ),
        ["ok"],
    ),
    Case(
        "machine of the operator tenant locking elsewhere",
        doc(
            machine("svc-1", "acme", True, ["platform.tenants.manage", "platform.subjects.lock"]),
            "subjects.lock",
            of_tenant("subject", "u-dave", "globex", None),
        ),
        ["tenant.mismatch"],
    ),
    Case(
        "change.self",
        doc(
            person("u-frank", "acme", True, ["platform.access.admin"]),
            "admin_change.decide",
            of_tenant("admin_change", "chg_1", "acme", "u-frank", permission="platform.access.admin"),
        ),
        ["change.self"],
    ),
    Case(
        "change.not_requester",
        doc(
            person("u-frank", "acme", True, ["platform.access.admin"]),
            "admin_change.cancel",
            of_tenant("admin_change", "chg_1", "acme", "u-erin", permission="platform.access.admin"),
        ),
        ["change.not_requester"],
    ),
    Case(
        "decide needs the change's permission",
        doc(
            person("u-frank", "acme", True, ["platform.tenant.admin"]),
            "admin_change.decide",
            of_tenant("admin_change", "chg_1", "acme", "u-erin", permission="platform.access.admin"),
        ),
        ["permission.missing"],
    ),
    Case(
        "operator decides a tenant's change",
        doc(
            OPERATOR,
            "admin_change.decide",
            of_tenant("admin_change", "chg_1", "globex", "u-grace", permission="platform.access.admin"),
        ),
        ["ok"],
    ),
    Case(
        "lock.self",
        doc(
            person("u-frank", "acme", True, ["platform.access.admin"]),
            "subjects.unlock",
            of_tenant("subject", "u-bob", "acme", "u-frank"),
        ),
        ["lock.self"],
    ),
    Case(
        "subjects.read open to an auditor",
        doc(
            person("u-1", "acme", True, ["platform.audit.read"]),
            "subjects.read",
            of_tenant("tenant", "acme", "acme", None),
        ),
        ["ok"],
    ),
    Case(
        "access.read is not the operator's",
        doc(
            person("u-carol", "acme", True, EVERYTHING),
            "access.read",
            of_tenant("access_report", "globex", "globex", None),
        ),
        ["tenant.mismatch"],
    ),
    Case(
        "access.read without a permission",
        doc(
            person("u-1", "acme", True, ["platform.tenant.admin"]),
            "access.read",
            of_tenant("access_report", "acme", "acme", None),
        ),
        ["permission.missing"],
    ),
    Case(
        "subjects.read without a permission",
        doc(
            person("u-1", "acme", True, ["platform.tenant.admin"]),
            "subjects.read",
            of_tenant("tenant", "acme", "acme", None),
        ),
        ["permission.missing"],
    ),
    Case(
        "requests.search without a permission",
        doc(
            person("u-1", "acme", True, ["platform.quality.review"]),
            "requests.search",
            of_tenant("request", "*", "acme", None),
        ),
        ["permission.missing"],
    ),
    Case(
        "lock.self on oneself",
        doc(
            person("u-frank", "acme", True, ["platform.subjects.lock"]),
            "subjects.lock",
            of_tenant("subject", "u-frank", "acme", None),
        ),
        ["lock.self"],
    ),
    Case(
        "usage.read without a permission",
        doc(
            person("u-1", "acme", True, ["platform.access.admin"]),
            "usage.read",
            of_tenant("usage", "acme", "acme", None),
        ),
        ["permission.missing"],
    ),
    Case(
        "baseline.self_approval",
        doc(
            person("u-erin", "acme", True, ["platform.registry.review"]),
            "evaluations.approve_baseline",
            of_tenant("evaluation_run", "evr_1", None, "u-erin"),
        ),
        ["baseline.self_approval"],
    ),
    # The quality actions of deep dive 08: an allow and a denial each.
    Case(
        "quality.review allowed",
        doc(
            person("u-1", "acme", True, ["platform.quality.review"]),
            "quality.review",
            of_tenant("quality", "acme", "acme", None),
        ),
        ["ok"],
    ),
    Case(
        "quality.review denied",
        doc(
            person("u-1", "acme", True, ["platform.audit.read"]),
            "quality.review",
            of_tenant("quality", "acme", "acme", None),
        ),
        ["permission.missing"],
    ),
    Case(
        "quality.read allowed",
        doc(
            person("u-1", "acme", True, ["platform.audit.read"]),
            "quality.read",
            of_tenant("quality", "acme", "acme", None),
        ),
        ["ok"],
    ),
    Case(
        "quality.read denied",
        doc(
            person("u-1", "acme", True, ["platform.tenant.admin"]),
            "quality.read",
            of_tenant("quality", "acme", "acme", None),
        ),
        ["permission.missing"],
    ),
    Case(
        "request.inspect allowed",
        doc(
            person("u-1", "acme", True, ["platform.requests.inspect"]),
            "request.inspect",
            of_tenant("request", "req_1", "acme", "u-dave"),
        ),
        ["ok"],
    ),
    Case(
        "request.inspect denied",
        doc(
            person("u-1", "acme", True, ["platform.quality.review", "platform.audit.read"]),
            "request.inspect",
            of_tenant("request", "req_1", "acme", "u-dave"),
        ),
        ["permission.missing"],
    ),
    Case(
        "quality actions refused to a machine",
        doc(
            machine("svc-1", "acme", True, EVERYTHING),
            "quality.read",
            of_tenant("quality", "acme", "acme", None),
        ),
        ["service.not_permitted"],
    ),
    Case(
        "reports.read",
        doc(
            person("u-1", "acme", True, ["platform.tenant.admin"]),
            "reports.read",
            of_tenant("report", "cost", "acme", None),
        ),
        ["permission.missing"],
    ),
    Case(
        "requests.search",
        doc(
            person("u-1", "acme", True, ["platform.requests.inspect"]),
            "requests.search",
            of_tenant("request", "*", "acme", None),
        ),
        ["ok"],
    ),
    Case(
        "capability.disabled",
        doc(ALICE, "capability.invoke", WEATHER | {"enabled_for_tenant": False}),
        ["capability.disabled"],
    ),
    Case(
        "capability.not_active",
        doc(ALICE, "capability.invoke", WEATHER | {"status": "suspended"}),
        ["capability.not_active"],
    ),
    Case(
        "deprecated is still active",
        doc(ALICE, "capability.invoke", WEATHER | {"status": "deprecated"}),
        ["ok"],
    ),
    Case(
        "agent.not_allowlisted",
        doc(ALICE, "capability.invoke", WEATHER, acting_agent=agent("sales.revenue.read")),
        ["agent.not_allowlisted"],
    ),
    Case(
        "agent.side_effect_forbidden",
        doc(
            ALICE,
            "capability.invoke",
            PURCHASE_ORDER,
            acting_agent=agent("procurement.purchase_order.create"),
        ),
        ["agent.side_effect_forbidden"],
    ),
    Case(
        "agent.callee_forbidden: an agent",
        doc(
            ALICE,
            "capability.invoke",
            WEATHER | {"id": "sample.briefing.create", "execution_type": "agent"},
            acting_agent=agent("sample.briefing.create"),
        ),
        ["agent.callee_forbidden"],
    ),
    Case(
        "agent.callee_forbidden: a workflow",
        doc(
            ALICE,
            "capability.invoke",
            WEATHER | {"id": "procurement.po.start", "execution_type": "workflow"},
            acting_agent=agent("procurement.po.start"),
        ),
        ["agent.callee_forbidden"],
    ),
    Case(
        "agent calls a retrieval",
        doc(
            ALICE,
            "capability.invoke",
            WEATHER | {"id": "kb.policies.search", "execution_type": "retrieval"},
            acting_agent=agent("kb.policies.search"),
        ),
        ["ok"],
    ),
    Case(
        "agent.external_after_untrusted",
        doc(ALICE, "capability.invoke", MAIL, acting_agent=agent("mail.send"), taint=TAINTED),
        ["agent.external_after_untrusted"],
        approval=True,
    ),
    Case(
        "agent external before untrusted",
        doc(ALICE, "capability.invoke", MAIL, acting_agent=agent("mail.send")),
        ["ok"],
    ),
    Case(
        "risk.r4_restricted",
        doc(ALICE, "capability.invoke", WEATHER | {"risk_tier": "R4"}),
        ["risk.r4_restricted"],
    ),
    Case(
        "classification.exceeds_clearance",
        doc(ALICE, "capability.invoke", WEATHER | {"classification": "restricted"}),
        ["classification.exceeds_clearance"],
    ),
    Case(
        "residency.violation",
        doc(ALICE, "capability.invoke", WEATHER | {"residency": "us"}, data_residency="eu"),
        ["residency.violation"],
    ),
    Case(
        "residency any on the resource",
        doc(ALICE, "tenant.admin", of_tenant("tenant", "acme", "acme", None), data_residency="eu"),
        ["permission.missing"],
    ),
    Case(
        "owner.mismatch",
        doc(ALICE, "request.read", of_tenant("request", "req_2", "acme", "u-bob")),
        ["owner.mismatch"],
    ),
    Case(
        "an auditor does not read another's request",
        doc(
            person("u-1", "acme", True, ["platform.audit.read"]),
            "request.read",
            of_tenant("request", "req_2", "acme", "u-bob"),
        ),
        ["owner.mismatch"],
    ),
    Case(
        "an auditor reads another's trace",
        doc(
            person("u-1", "acme", True, ["platform.audit.read"]),
            "trace.read",
            of_tenant("request", "req_2", "acme", "u-bob"),
        ),
        ["ok"],
    ),
    Case(
        "a tenant admin does not read another's trace",
        doc(
            person("u-1", "acme", True, ["platform.tenant.admin"]),
            "trace.read",
            of_tenant("request", "req_2", "acme", "u-bob"),
        ),
        ["owner.mismatch"],
    ),
    Case(
        "a tenant admin reads a workflow",
        doc(
            person("u-1", "acme", True, ["platform.tenant.admin"]),
            "workflow.read",
            of_tenant("workflow", "wf_2", "acme", "u-bob"),
        ),
        ["ok"],
    ),
    Case(
        "a tenant admin does not delete another's conversation",
        doc(
            person("u-1", "acme", True, ["platform.tenant.admin"]),
            "conversation.delete",
            of_tenant("conversation", "conv_2", "acme", "u-bob"),
        ),
        ["owner.mismatch"],
    ),
    Case(
        "a tenant admin cancels a workflow",
        doc(
            person("u-1", "acme", True, ["platform.tenant.admin"]),
            "workflow.cancel",
            of_tenant("workflow", "wf_2", "acme", "u-bob"),
        ),
        ["ok"],
    ),
    Case(
        "admin_change.read by a person",
        doc(person("u-1", "acme", False, []), "admin_change.read", of_tenant("tenant", "acme", "acme", None)),
        ["ok"],
    ),
    Case(
        "admin_change.read by a machine",
        doc(
            machine("svc-1", "acme", True, EVERYTHING),
            "admin_change.read",
            of_tenant("tenant", "acme", "acme", None),
        ),
        ["service.not_permitted"],
    ),
    Case(
        "action.unknown",
        doc(
            person("u-1", "acme", True, EVERYTHING), "tenent.admin", of_tenant("tenant", "acme", "acme", None)
        ),
        ["action.unknown"],
    ),
    Case(
        "owner.mismatch on a write",
        doc(
            person("u-1", "acme", True, ["platform.audit.read"]),
            "conversation.delete",
            of_tenant("conversation", "conv_2", "acme", "u-bob"),
        ),
        ["owner.mismatch"],
    ),
    Case(
        "nothing found is nobody's",
        doc(ALICE, "conversation.read", of_tenant("conversation", "conv_9", "acme", None)),
        ["owner.mismatch"],
    ),
    Case(
        "approval.self",
        doc(
            person("u-alice", "acme", True, ["platform.approvals.decide"]),
            "approval.decide",
            of_tenant("approval", "apr_1", "acme", "u-alice"),
        ),
        ["approval.self"],
    ),
    Case(
        "approval.read by anyone else",
        doc(
            person("u-1", "acme", True, ["platform.tenant.admin"]),
            "approval.read",
            of_tenant("approval", "apr_1", "acme", "u-bob"),
        ),
        ["owner.mismatch"],
    ),
    Case("r3 asks for approval", doc(ALICE, "capability.invoke", R3), ["ok"], approval=True),
    Case("r2 without the setting", doc(ALICE, "capability.invoke", PURCHASE_ORDER), ["ok"]),
    Case(
        "r2 with the setting",
        doc(
            ALICE,
            "capability.invoke",
            PURCHASE_ORDER,
            tenant_settings={"r2_requires_approval": True, "r3_dual_control": False},
        ),
        ["ok"],
        approval=True,
    ),
    Case(
        "approval mode always",
        doc(ALICE, "capability.invoke", WEATHER | {"approval_mode": "always"}),
        ["ok"],
        approval=True,
    ),
    Case(
        "tainted side effect",
        doc(ALICE, "capability.invoke", PURCHASE_ORDER, taint=TAINTED),
        ["ok"],
        approval=True,
    ),
    Case("valid approval", doc(ALICE, "capability.invoke", R3, approval=approval()), ["ok"]),
    Case(
        "approval.invalid: hash",
        doc(ALICE, "capability.invoke", R3, approval=approval(expected_payload_hash="h2")),
        ["approval.invalid"],
        approval=True,
    ),
    Case(
        "approval.invalid: expired",
        doc(ALICE, "capability.invoke", R3, approval=approval(expires_at="2026-12-31T23:59:59Z")),
        ["approval.invalid"],
        approval=True,
    ),
    Case(
        "approval.invalid: requester approved",
        doc(ALICE, "capability.invoke", R3, approval=approval(approver_ids=["u-alice"])),
        ["approval.invalid"],
        approval=True,
    ),
    Case(
        "dual control, one approver",
        doc(ALICE, "capability.invoke", R3, tenant_settings=DUAL, approval=approval()),
        ["approval.invalid"],
        approval=True,
    ),
    Case(
        "dual control, two approvers",
        doc(
            ALICE,
            "capability.invoke",
            R3,
            tenant_settings=DUAL,
            approval=approval(approver_ids=["u-boss", "u-other"]),
        ),
        ["ok"],
    ),
    Case(
        "workflow carries no obligation",
        doc(ALICE, "capability.invoke", R3 | {"execution_type": "workflow"}, origin="text"),
        ["ok"],
    ),
    Case(
        "text origin confirms",
        doc(ALICE, "capability.invoke", PURCHASE_ORDER, origin="text"),
        ["ok"],
        confirmation=True,
    ),
    Case(
        "proposal origin confirms whatever the mode",
        doc(ALICE, "capability.invoke", PURCHASE_ORDER | {"confirmation_mode": "never"}, origin="proposal"),
        ["ok"],
        confirmation=True,
    ),
    Case("invoke origin does not", doc(ALICE, "capability.invoke", PURCHASE_ORDER), ["ok"]),
    Case(
        "confirm requested does not override never",
        doc(
            ALICE,
            "capability.invoke",
            PURCHASE_ORDER | {"confirmation_mode": "never"},
            confirm_requested=True,
        ),
        ["ok"],
    ),
    Case(
        "confirmation given",
        doc(ALICE, "capability.invoke", PURCHASE_ORDER, origin="text", confirmation="given"),
        ["ok"],
    ),
    Case(
        "a machine is not asked to confirm",
        doc(
            machine("svc-1", "acme", True, ["procurement.po.create"]),
            "capability.invoke",
            PURCHASE_ORDER,
            origin="text",
        ),
        ["ok"],
    ),
    Case(
        "compensation carries neither",
        doc(ALICE, "capability.invoke", R3, origin="text", compensation=True),
        ["ok"],
    ),
    Case(
        "both obligations",
        doc(ALICE, "capability.invoke", R3, origin="text"),
        ["ok"],
        approval=True,
        confirmation=True,
    ),
    Case(
        "several reasons, sorted",
        doc(
            person("u-1", "globex", False, []),
            "capability.invoke",
            WEATHER
            | {"tenant_id": "acme", "risk_tier": "R4", "enabled_for_tenant": False, "status": "retired"},
        ),
        [
            "capability.disabled",
            "capability.not_active",
            "permission.missing",
            "risk.r4_restricted",
            "tenant.mismatch",
        ],
    ),
]

# The sample pack's rule (usecases/01 §1.5), rendered as the static engine takes a pack, for the cases that
# run against the real bundle — which holds it.
SAMPLE_PACK = {
    "sample_pack": PackRules(
        deny=lambda i: (
            ["po_external_channel"]
            if str((i.get("resource") or {}).get("id", "")).startswith("procurement.")  # type: ignore[union-attr]
            and (i.get("context") or {}).get("channel") in ("teams", "slack")  # type: ignore[union-attr]
            else []
        )
    )
}

PACK_CASES: list[Case] = [
    Case(
        "pack.sample_pack.po_external_channel",
        doc(ALICE, "capability.invoke", PURCHASE_ORDER | {"pack_id": "sample_pack"}, channel="teams"),
        ["pack.sample_pack.po_external_channel"],
        packs=SAMPLE_PACK,
    ),
    Case(
        "the pack leaves an internal channel alone",
        doc(ALICE, "capability.invoke", PURCHASE_ORDER | {"pack_id": "sample_pack"}, channel="portal"),
        ["ok"],
        packs=SAMPLE_PACK,
    ),
    Case(
        "the pack's rule does not reach another pack's capability",
        doc(ALICE, "capability.invoke", PURCHASE_ORDER, channel="teams"),
        ["ok"],
        packs=SAMPLE_PACK,
    ),
    Case(
        "the pack's rule does not reach administration",
        doc(
            person("u-1", "acme", True, ["platform.tenant.admin"]),
            "tenant.admin",
            of_tenant("tenant", "acme", "acme", None),
            channel="teams",
        ),
        ["ok"],
        packs=SAMPLE_PACK,
    ),
]

_WHOLE = doc(ALICE, "capability.invoke", WEATHER)
_ADMIN = doc(
    person("u-1", "acme", True, ["platform.tenant.admin"]),
    "tenant.admin",
    of_tenant("tenant", "acme", "acme", None),
)

# Inputs that are not whole (04 §4.3): `input.invalid`, with `action.unknown` when the action is not known.
INVALID_CASES: list[Case] = [
    Case("empty input", {}, ["action.unknown", "input.invalid"]),
    *[
        Case(
            f"no {section}",
            broken(_WHOLE, without_section=section),
            ["action.unknown", "input.invalid"] if section == "action" else ["input.invalid"],
        )
        for section in ("subject", "action", "resource", "context")
    ],
    Case("no subject.operator", broken(_WHOLE, without_key=("subject", "operator")), ["input.invalid"]),
    Case("no resource.residency", broken(_ADMIN, without_key=("resource", "residency")), ["input.invalid"]),
    Case(
        "no context.acting_agent", broken(_WHOLE, without_key=("context", "acting_agent")), ["input.invalid"]
    ),
    Case(
        "no action.name", broken(_WHOLE, without_key=("action", "name")), ["action.unknown", "input.invalid"]
    ),
    Case("operator as a string", broken(_WHOLE, patch=("subject", "operator", "false")), ["input.invalid"]),
    Case("permissions as a string", broken(_ADMIN, patch=("subject", "permissions", "x")), ["input.invalid"]),
    Case("an unknown origin", broken(_WHOLE, patch=("context", "origin", "magic")), ["input.invalid"]),
    Case(
        "an action named by a number",
        broken(_WHOLE, patch=("action", "name", 7)),
        ["action.unknown", "input.invalid"],
    ),
    Case(
        "a governed action with a null tier",
        broken(_WHOLE, patch=("resource", "risk_tier", None)),
        ["input.invalid"],
    ),
    Case("a tier outside R0-R4", broken(_WHOLE, patch=("resource", "risk_tier", "R5")), ["input.invalid"]),
    Case(
        "a governed action with a null side effect",
        broken(_WHOLE, patch=("resource", "side_effect", None)),
        ["input.invalid"],
    ),
]

# Round 2 (04 §4.3): the two optional objects are null or whole; dual control counts people; a tenant's thing
# names its tenant; what opens to someone other than the owner opens to a person.
_R3_DUAL = dict(tenant_settings=DUAL)
INVALID_CASES += [
    Case(
        "an acting agent without allowed_capabilities",  # the reviewer's first divergence: Rego allowed
        broken(
            _WHOLE, patch=("context", "acting_agent", {"id": "sample.briefing_agent", "version": "1.0.0"})
        ),
        ["input.invalid"],
    ),
    Case(
        "an acting agent as a string",
        broken(_WHOLE, patch=("context", "acting_agent", "x")),
        ["input.invalid"],
    ),
    Case(
        "approver_ids as a string",  # the reviewer's second divergence
        broken(_WHOLE, patch=("context", "approval", approval(approver_ids="u-boss"))),
        ["input.invalid"],
    ),
    Case(
        "an empty approver id",
        broken(_WHOLE, patch=("context", "approval", approval(approver_ids=["", ""]))),
        ["input.invalid"],
    ),
    Case(
        "an approval without a status",
        broken(_WHOLE, patch=("context", "approval", approval(status=None))),
        ["input.invalid"],
    ),
]

CASES += [
    Case(
        "dual control: the same approver twice is one approval",
        doc(ALICE, "capability.invoke", R3, approval=approval(approver_ids=["u-boss", "u-boss"]), **_R3_DUAL),
        ["approval.invalid"],
        approval=True,
        confirmation=False,
    ),
    Case(
        "dual control: two different approvers",
        doc(
            ALICE, "capability.invoke", R3, approval=approval(approver_ids=["u-boss", "u-chief"]), **_R3_DUAL
        ),
        ["ok"],
    ),
    Case(
        "a tenant's thing with a null tenant is invalid, the other rules still read",
        doc(person("u-1", "acme", False, []), "tenant.admin", NEUTRAL),
        ["input.invalid", "permission.missing"],
    ),
    Case(
        "a request with a null tenant is invalid",
        doc(ALICE, "request.read", of_tenant("request", "req_1", None, "u-alice")),
        ["input.invalid"],
    ),
    Case(
        "a shared thing may have a null tenant",
        doc(person("u-carol", "acme", True, ["platform.registry.read"]), "registry.read", NEUTRAL),
        ["ok"],
    ),
    Case(
        "a machine with platform.audit.read does not read another's trace",
        doc(
            machine("svc-siem", "acme", True, ["platform.audit.read"]),
            "trace.read",
            of_tenant("request", "req_1", "acme", "u-alice"),
        ),
        ["owner.mismatch"],
    ),
    Case(
        "a machine with platform.tenant.admin does not cancel another's workflow",
        doc(
            machine("svc-siem", "acme", True, ["platform.tenant.admin"]),
            "workflow.cancel",
            of_tenant("workflow", "wf_1", "acme", "u-alice"),
        ),
        ["owner.mismatch"],
    ),
    Case(
        "a machine with platform.approvals.decide does not read another's approval",
        doc(
            machine("svc-siem", "acme", True, ["platform.approvals.decide", "platform.audit.read"]),
            "approval.read",
            of_tenant("approval", "apr_1", "acme", "u-alice"),
        ),
        ["owner.mismatch"],
    ),
    Case(
        "a machine reads its own workflow",
        doc(
            machine("svc-siem", "acme", True, []),
            "workflow.read",
            of_tenant("workflow", "wf_1", "acme", "svc-siem"),
        ),
        ["ok"],
    ),
]
