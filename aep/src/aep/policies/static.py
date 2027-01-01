"""`StaticPolicyDecisionPoint`: the baseline of 04 §4.3 rendered in Python, line for line, for unit tests.

It exists so that a unit test can exercise everything that asks the engine without a running OPA. It is not a
second policy: the container refuses to build it unless `AEP_ENV=test` (`Settings.validate_for_env` refuses
`AEP_POLICY_ENGINE=static` elsewhere, and the constructor refuses again), and
`tests/integration/test_static_and_opa_agree` compares its answers with OPA's over a table of inputs, so the
two cannot drift without a test failing.

The order below is the order of `authz.rego`; each Python name is the Rego name. Where Rego has an undefined
value — `null` compared with something, a missing pack — the rendering takes the branch Rego takes: a
comparison with `null` is simply true or false, and a rule whose body cannot be satisfied adds nothing.

**An input that is not whole.** The baseline first asks whether the input is the whole document of 02 §12.1
(`input_whole`: every key of every section present — an absent key is not a null one, so that check reads the
document itself, never `_get` —, the compared facts of their types, and a governed action's capability facts
typed) and whether the action is known (`action_known`). For an input that is not whole this rendering answers
`input.invalid`, with `action.unknown` when the action is not known too, and **does not evaluate the other
rules**: OPA does evaluate them, and may add reasons a rule can still read, so the parity tests ask only that
both deny, both carry `input.invalid`, and OPA's reasons contain these. For a whole input every rule is
rendered and the answers are equal.

Pack rules are Python here (`PackRules`), given by the test that needs them: Rego cannot be run without OPA.
As in the baseline, only the rules of the pack named by `resource.pack_id` are read.
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final

from pydantic import JsonValue

from aep.common.errors import PlatformError
from aep.policies.models import (
    Obligations,
    PolicyDecision,
    PolicyInput,
    RequireApproval,
    RequireConfirmation,
    RunningBundle,
)

STATIC_REVISION: Final = "static"

# ---------- helpers ----------------------------------------------------------

GOVERNED_ACTIONS: Final = frozenset({"capability.invoke", "tool.execute", "knowledge.read"})

OWNER_READ_ACTIONS: Final = frozenset({"request.read", "conversation.read", "workflow.read", "trace.read"})
OWNER_WRITE_ACTIONS: Final = frozenset({"conversation.delete", "workflow.cancel"})

PLATFORM_PERMISSION: Final[Mapping[str, str]] = {
    "registry.read": "platform.registry.read",
    "registry.submit": "platform.registry.submit",
    "registry.review": "platform.registry.review",
    "registry.activate": "platform.registry.activate",
    "tenant.admin": "platform.tenant.admin",
    "audit.read": "platform.audit.read",
    "killswitch.use": "platform.killswitch",
    "approval.decide": "platform.approvals.decide",
    "understanding.review": "platform.understanding.review",
    "knowledge.write": "platform.knowledge.ingest",
    "knowledge.review": "platform.knowledge.review",
    "guards.review": "platform.guards.review",
    "quality.review": "platform.quality.review",
    "request.inspect": "platform.requests.inspect",
    "tenants.manage": "platform.tenants.manage",
    "audit.read_platform": "platform.tenants.manage",
    "access.admin": "platform.access.admin",
    "subjects.lock": "platform.subjects.lock",
    "subjects.unlock": "platform.access.admin",
    "quality.export": "platform.quality.review",
    "evaluations.read": "platform.registry.read",
    "models.read": "platform.registry.read",
    "evaluations.approve_baseline": "platform.registry.review",
}

OPERATOR_ACTIONS: Final = frozenset(
    {
        "registry.read",
        "registry.submit",
        "registry.review",
        "registry.activate",
        "killswitch.use",
        "tenants.manage",
        "audit.read_platform",
        "evaluations.read",
        "models.read",
        "evaluations.approve_baseline",
    }
)

OPERATOR_REACH: Final = frozenset(
    {
        "tenants.manage",
        "admin_change.decide",
        "admin_change.cancel",
        "subjects.lock",
        "subjects.unlock",
        "subjects.read",
        "usage.read",
    }
)

ADMIN_ACTIONS: Final = frozenset(PLATFORM_PERMISSION) | frozenset(
    {
        "admin_change.decide",
        "admin_change.cancel",
        "admin_change.read",
        "access.read",
        "subjects.read",
        "usage.read",
        "quality.read",
        "reports.read",
        "requests.search",
    }
)

MACHINE_ADMIN_ACTIONS: Final = frozenset(
    {"registry.submit", "registry.read", "knowledge.write", "audit.read", "subjects.lock"}
)

# shared_actions := governed | operator_actions | {"model.use"}: where a null resource tenant is accepted
SHARED_ACTIONS: Final = GOVERNED_ACTIONS | OPERATOR_ACTIONS | frozenset({"model.use"})

# known_actions := governed | owner_read | owner_write | admin_actions | {approval.read, model.use, me.work}
KNOWN_ACTIONS: Final = (
    GOVERNED_ACTIONS
    | OWNER_READ_ACTIONS
    | OWNER_WRITE_ACTIONS
    | ADMIN_ACTIONS
    | frozenset({"approval.read", "model.use", "me.work"})
)

# ---------- the input must be whole, and the action known --------------------

INPUT_KEYS: Final[Mapping[str, frozenset[str]]] = {
    "subject": frozenset(
        {"type", "id", "client_id", "tenant_id", "operator", "roles", "groups", "attributes", "permissions"}
    ),
    "action": frozenset({"name"}),
    "resource": frozenset(
        {
            "type",
            "id",
            "version",
            "tenant_id",
            "owner_id",
            "pack_id",
            "domain",
            "permission",
            "execution_type",
            "risk_tier",
            "side_effect",
            "external_communication",
            "approval_mode",
            "confirmation_mode",
            "classification",
            "residency",
            "enabled_for_tenant",
            "status",
        }
    ),
    "context": frozenset(
        {
            "request_id",
            "channel",
            "execution_mode",
            "environment",
            "time",
            "tenant_settings",
            "taint",
            "origin",
            "confirm_requested",
            "compensation",
            "confirmation",
            "acting_agent",
            "approval",
            "arguments_summary",
            "data_residency",
        }
    ),
}

RISK_TIERS: Final = frozenset({"R0", "R1", "R2", "R3", "R4"})


def _one_of(value: object, allowed: frozenset[str] | set[str]) -> bool:
    """`value in {...}` over strings: false for anything that is not one of them, hashable or not."""
    return isinstance(value, str) and value in allowed


def keys_present(document: Mapping[str, JsonValue]) -> bool:
    """`every section, keys in input_keys { count(keys - object.keys(input[section])) == 0 }`: a section that
    is absent, or not an object, fails as `object.keys` would; an absent key is not a null one."""
    for section, keys in INPUT_KEYS.items():
        part = document.get(section)
        if not isinstance(part, dict) or not keys <= part.keys():
            return False
    return True


def facts_typed(document: Mapping[str, JsonValue]) -> bool:
    def get(*path: str) -> object:
        return _get(document, *path)  # null and absent both fail a type check

    return (
        _one_of(get("subject", "type"), {"user", "service"})
        and isinstance(get("subject", "id"), str)
        and isinstance(get("subject", "tenant_id"), str)
        and isinstance(get("subject", "operator"), bool)
        and isinstance(get("subject", "permissions"), list)
        and isinstance(get("action", "name"), str)
        and isinstance(get("resource", "type"), str)
        and isinstance(get("resource", "id"), str)
        and isinstance(get("resource", "residency"), str)
        and isinstance(get("context", "channel"), str)
        and isinstance(get("context", "time"), str)
        and isinstance(get("context", "data_residency"), str)
        and isinstance(get("context", "tenant_settings", "r2_requires_approval"), bool)
        and isinstance(get("context", "tenant_settings", "r3_dual_control"), bool)
        and isinstance(get("context", "taint", "untrusted_content"), bool)
        and isinstance(get("context", "confirm_requested"), bool)
        and isinstance(get("context", "compensation"), bool)
        and _one_of(get("context", "origin"), {"text", "invoke", "proposal", "service"})
        and _one_of(get("context", "confirmation"), {"none", "given", "inherited"})
        and agent_shaped(document)
        and approval_shaped(document)
    )


def agent_shaped(document: Mapping[str, JsonValue]) -> bool:
    """`context.acting_agent` is null, or has a string id and a list of allowed capabilities."""
    agent = _get(document, "context", "acting_agent")
    if agent is None:
        return True
    return isinstance(_get(agent, "id"), str) and isinstance(_get(agent, "allowed_capabilities"), list)


def approval_shaped(document: Mapping[str, JsonValue]) -> bool:
    """`context.approval` is null, or whole: five strings and a list of non-empty string approver ids."""
    a = _get(document, "context", "approval")
    if a is None:
        return True
    if not isinstance(a, dict):
        return False
    approvers = a.get("approver_ids")
    return (
        all(isinstance(a.get(k), str) for k in ("status", "payload_hash", "expected_payload_hash"))
        and isinstance(a.get("requested_by"), str)
        and isinstance(a.get("expires_at"), str)
        and isinstance(approvers, list)
        and all(isinstance(i, str) and i != "" for i in approvers)
    )


def governed_facts_typed(document: Mapping[str, JsonValue]) -> bool:
    def get(key: str) -> object:
        return _get(document, "resource", key)

    return (
        isinstance(get("permission"), str)
        and isinstance(get("execution_type"), str)
        and isinstance(get("status"), str)
        and isinstance(get("classification"), str)
        and isinstance(get("side_effect"), bool)
        and isinstance(get("external_communication"), bool)
        and isinstance(get("enabled_for_tenant"), bool)
        and _one_of(get("risk_tier"), RISK_TIERS)
    )


def action_governed(document: Mapping[str, JsonValue]) -> bool:
    return _one_of(_get(document, "action", "name"), GOVERNED_ACTIONS)


def action_known(document: Mapping[str, JsonValue]) -> bool:
    return _one_of(_get(document, "action", "name"), KNOWN_ACTIONS)


def input_whole(document: Mapping[str, JsonValue]) -> bool:
    if not (keys_present(document) and facts_typed(document)):
        return False
    return not action_governed(document) or governed_facts_typed(document)


@dataclass(frozen=True)
class PackRules:
    """A pack's two names (04 §4.4), as Python: `deny` returns the rule names that fire for an input,
    `require_approval` whether the pack asks for an approval."""

    deny: Callable[[Mapping[str, JsonValue]], Iterable[str]] = lambda _input: ()
    require_approval: Callable[[Mapping[str, JsonValue]], bool] = lambda _input: False


def _get(doc: object, *path: str) -> object:
    """`input.a.b.c`: the value, or None for null and for undefined alike — every rule below treats them the
    same way Rego does for the comparisons it makes."""
    for key in path:
        if not isinstance(doc, dict):
            return None
        doc = doc.get(key)
    return doc


@dataclass
class _Eval:
    input: Mapping[str, JsonValue]
    packs: Mapping[str, PackRules] = field(default_factory=dict)

    def get(self, *path: str) -> object:
        return _get(self.input, *path)

    # has_permission(p) if p in input.subject.permissions
    # has_permission(p) if { some granted in ...; endswith(granted, ".*"); startswith(p, trim_suffix(granted,
    # "*")) }
    def has_permission(self, p: object) -> bool:
        permissions = self.get("subject", "permissions")
        if not isinstance(permissions, list):
            return False
        if p in permissions:
            return True
        if not isinstance(p, str):
            return False  # startswith(null, …) is an error in Rego: the body is undefined
        return any(
            isinstance(granted, str) and granted.endswith(".*") and p.startswith(granted.removesuffix("*"))
            for granted in permissions
        )

    # status_ok if input.resource.status in {"active", "deprecated"}
    def status_ok(self) -> bool:
        return self.get("resource", "status") in ("active", "deprecated")

    # person_holds(p) if { input.subject.type == "user"; has_permission(p) }
    def person_holds(self, p: str) -> bool:
        return self.get("subject", "type") == "user" and self.has_permission(p)

    # operator_on_tenant if { operator == true; type == "user"; action in operator_reach; tenants.manage }
    def operator_on_tenant(self) -> bool:
        return (
            self.get("subject", "operator") is True
            and self.get("subject", "type") == "user"
            and self.get("action", "name") in OPERATOR_REACH
            and self.has_permission("platform.tenants.manage")
        )

    # ---------- deny rules: each adds one reason code -----------------------------

    def deny(self) -> set[str]:
        """The reasons for a whole input (`input_whole`); see the module's docstring for one that is not."""
        out: set[str] = set()
        if not action_known(self.input):
            out.add("action.unknown")
        action = self.get("action", "name")
        # A tenant's thing names its tenant: a null resource tenant only for what every tenant shares.
        if self.get("resource", "tenant_id") is None and action not in SHARED_ACTIONS:
            out.add("input.invalid")
        resource_tenant = self.get("resource", "tenant_id")
        subject_id = self.get("subject", "id")
        owner = self.get("resource", "owner_id")
        governed = action in GOVERNED_ACTIONS

        if (
            resource_tenant is not None
            and resource_tenant != self.get("subject", "tenant_id")
            and not self.operator_on_tenant()
        ):
            out.add("tenant.mismatch")

        if action in OPERATOR_ACTIONS and self.get("subject", "operator") is not True:
            out.add("scope.operator_only")

        if (
            self.get("subject", "type") == "service"
            and action in ADMIN_ACTIONS
            and action not in MACHINE_ADMIN_ACTIONS
        ):
            out.add("service.not_permitted")

        if governed and not self.has_permission(self.get("resource", "permission")):
            out.add("permission.missing")

        required = PLATFORM_PERMISSION.get(action) if isinstance(action, str) else None
        if required is not None and not self.has_permission(required) and not self.operator_on_tenant():
            out.add("permission.missing")

        if (
            action == "admin_change.decide"
            and not self.has_permission(self.get("resource", "permission"))
            and not self.operator_on_tenant()
        ):
            out.add("permission.missing")

        if action == "admin_change.decide" and owner == subject_id:
            out.add("change.self")

        if action == "admin_change.cancel" and owner != subject_id:
            out.add("change.not_requester")

        if action in ("subjects.lock", "subjects.unlock") and self.get("resource", "id") == subject_id:
            out.add("lock.self")

        if action == "subjects.unlock" and owner == subject_id:
            out.add("lock.self")

        if (
            action == "access.read"
            and not self.has_permission("platform.access.admin")
            and not self.has_permission("platform.audit.read")
        ):
            out.add("permission.missing")

        if (
            action == "subjects.read"
            and not self.has_permission("platform.access.admin")
            and not self.has_permission("platform.audit.read")
            and not self.operator_on_tenant()
        ):
            out.add("permission.missing")

        if (
            action == "usage.read"
            and not self.has_permission("platform.tenant.admin")
            and not self.has_permission("platform.audit.read")
            and not self.has_permission("platform.insights.read")
            and not self.operator_on_tenant()
        ):
            out.add("permission.missing")

        if (
            action == "quality.read"
            and not self.has_permission("platform.quality.review")
            and not self.has_permission("platform.audit.read")
            and not self.has_permission("platform.insights.read")
        ):
            out.add("permission.missing")

        if (
            action == "reports.read"
            and not self.has_permission("platform.insights.read")
            and not self.has_permission("platform.audit.read")
        ):
            out.add("permission.missing")

        if (
            action == "requests.search"
            and not self.has_permission("platform.requests.inspect")
            and not self.has_permission("platform.audit.read")
        ):
            out.add("permission.missing")

        if action == "evaluations.approve_baseline" and owner is not None and owner == subject_id:
            out.add("baseline.self_approval")

        if governed and self.get("resource", "enabled_for_tenant") is False:
            out.add("capability.disabled")

        if governed and not self.status_ok():
            out.add("capability.not_active")

        agent = self.get("context", "acting_agent")
        if agent is not None and action == "capability.invoke":
            allowed = _get(agent, "allowed_capabilities")
            if not (isinstance(allowed, list) and self.get("resource", "id") in allowed):
                out.add("agent.not_allowlisted")

        if agent is not None and self.get("resource", "side_effect") is True:
            out.add("agent.side_effect_forbidden")

        if (
            agent is not None
            and action == "capability.invoke"
            and self.get("resource", "execution_type") in ("agent", "workflow")
        ):
            out.add("agent.callee_forbidden")

        if (
            agent is not None
            and self.get("context", "taint", "untrusted_content") is True
            and self.get("resource", "external_communication") is True
        ):
            out.add("agent.external_after_untrusted")

        if self.get("resource", "risk_tier") == "R4":
            out.add("risk.r4_restricted")

        if self.get("resource", "classification") == "restricted" and not self.has_permission(
            "data.clearance.restricted"
        ):
            out.add("classification.exceeds_clearance")

        residency = self.get("context", "data_residency")
        resource_residency = self.get("resource", "residency")
        if residency != "any" and resource_residency != "any" and resource_residency != residency:
            out.add("residency.violation")

        # request.read and conversation.read: the owner's, and nobody else's
        if action in ("request.read", "conversation.read") and owner != subject_id:
            out.add("owner.mismatch")

        if action == "trace.read" and owner != subject_id and not self.person_holds("platform.audit.read"):
            out.add("owner.mismatch")

        if (
            action == "workflow.read"
            and owner != subject_id
            and not self.person_holds("platform.audit.read")
            and not self.person_holds("platform.tenant.admin")
        ):
            out.add("owner.mismatch")

        # conversation.delete: the owner's only; workflow.cancel: the owner's or a tenant administrator's
        if action == "conversation.delete" and owner != subject_id:
            out.add("owner.mismatch")

        if (
            action == "workflow.cancel"
            and owner != subject_id
            and not self.person_holds("platform.tenant.admin")
        ):
            out.add("owner.mismatch")

        if (
            action == "approval.read"
            and owner != subject_id
            and not self.person_holds("platform.approvals.decide")
            and not self.person_holds("platform.audit.read")
        ):
            out.add("owner.mismatch")

        if action == "approval.decide" and owner == subject_id:
            out.add("approval.self")

        if self.get("context", "approval") is not None and not self.approval_valid():
            out.add("approval.invalid")

        # Pack rules can only add denials, and only those of the resource's own pack.
        pack_id, pack = self.own_pack()
        if pack is not None:
            for rule in pack.deny(self.input):
                out.add(f"pack.{pack_id}.{rule}")
        return out

    # packs[input.resource.pack_id]
    def own_pack(self) -> tuple[str, PackRules | None]:
        pack_id = self.get("resource", "pack_id")
        if not isinstance(pack_id, str):
            return "", None
        return pack_id, self.packs.get(pack_id)

    # ---------- approval obligation -------------------------------------------------

    def approval_by_risk(self) -> bool:
        tier = self.get("resource", "risk_tier")
        if tier == "R3":
            return True
        if tier == "R2" and self.get("context", "tenant_settings", "r2_requires_approval") is True:
            return True
        if self.get("resource", "approval_mode") == "always":
            return True
        _, pack = self.own_pack()
        return pack is not None and pack.require_approval(self.input) is True

    def approval_by_taint(self) -> bool:
        tainted = self.get("context", "taint", "untrusted_content") is True
        return tainted and (
            self.get("resource", "side_effect") is True
            or self.get("resource", "external_communication") is True
        )

    def approval_needed(self) -> bool:
        return self.approval_by_risk() or self.approval_by_taint()

    def approval_rule(self) -> str:
        if self.approval_by_taint() and not self.approval_by_risk():
            return "taint.requires_approval"
        return "risk.approval_required"

    def min_approvals(self) -> int:
        if (
            self.get("resource", "risk_tier") == "R3"
            and self.get("context", "tenant_settings", "r3_dual_control") is True
        ):
            return 2
        return 1

    def requester_is_approver(self) -> bool:
        approvers = self.get("context", "approval", "approver_ids")
        return isinstance(approvers, list) and self.get("context", "approval", "requested_by") in approvers

    def approval_valid(self) -> bool:
        a = self.get("context", "approval")
        if not isinstance(a, dict):
            return False
        approvers = a.get("approver_ids")
        expires = _rfc3339(a.get("expires_at"))
        now = _rfc3339(self.get("context", "time"))
        return (
            a.get("status") == "approved"
            and a.get("payload_hash") == a.get("expected_payload_hash")
            and a.get("requested_by") == self.get("subject", "id")
            and not self.requester_is_approver()
            and isinstance(approvers, list)
            and len(set(approvers)) >= self.min_approvals()  # people, not entries
            and expires is not None
            and now is not None
            and expires > now
        )

    def approval_required(self) -> bool:
        return (
            self.get("action", "name") in GOVERNED_ACTIONS
            and self.get("resource", "execution_type") != "workflow"
            and self.get("context", "compensation") is not True
            and self.approval_needed()
            and not self.approval_valid()
        )

    # ---------- confirmation obligation ---------------------------------------------

    def confirmation_needed(self) -> bool:
        mode = self.get("resource", "confirmation_mode")
        origin = self.get("context", "origin")
        return (
            mode == "always"
            or (mode == "auto" and origin == "text")
            or origin == "proposal"
            or (mode != "never" and self.get("context", "confirm_requested") is True)
        )

    def confirmation_required(self) -> bool:
        return (
            self.get("action", "name") in GOVERNED_ACTIONS
            and self.get("resource", "execution_type") != "workflow"
            and self.get("resource", "side_effect") is True
            and self.get("subject", "type") == "user"
            and self.get("context", "compensation") is not True
            and self.get("context", "confirmation") == "none"
            and self.confirmation_needed()
        )

    # ---------- decision ------------------------------------------------------------

    def decision(self, revision: str) -> PolicyDecision:
        if not input_whole(self.input):
            return _not_whole(self.input, revision)
        denied = self.deny()
        return PolicyDecision(
            allow=not denied,
            reasons=["ok"] if not denied else sorted(denied),
            obligations=Obligations(
                require_approval=RequireApproval(
                    required=self.approval_required(),
                    approver_principals=["role:approver"],
                    min_approvals=self.min_approvals(),
                    expires_in_seconds=86400,
                    rule=self.approval_rule(),
                ),
                require_confirmation=RequireConfirmation(
                    required=self.confirmation_required(), rule="confirmation.required"
                ),
                redact_fields=[],
                max_rows=None,
                log_level="metadata_only",
            ),
            policy_revision=revision,
        )


def _not_whole(document: Mapping[str, JsonValue], revision: str) -> PolicyDecision:
    """`input.invalid`, and `action.unknown` when it applies; no other rule evaluated, no obligation."""
    reasons = ["input.invalid"] if action_known(document) else ["action.unknown", "input.invalid"]
    return PolicyDecision(
        allow=False,
        reasons=reasons,
        obligations=Obligations(
            require_approval=RequireApproval(
                required=False,
                approver_principals=["role:approver"],
                min_approvals=1,
                expires_in_seconds=86400,
                rule="risk.approval_required",
            ),
            require_confirmation=RequireConfirmation(required=False, rule="confirmation.required"),
            redact_fields=[],
            max_rows=None,
            log_level="metadata_only",
        ),
        policy_revision=revision,
    )


def _rfc3339(value: object) -> datetime | None:
    """`time.parse_rfc3339_ns`: an instant, or None where Rego's call would be an error (and the body
    fail)."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def evaluate_document(
    document: Mapping[str, JsonValue],
    *,
    packs: Mapping[str, PackRules] | None = None,
    revision: str = STATIC_REVISION,
) -> PolicyDecision:
    """The baseline over one input document, as `data.aep.authz.decision` would answer it."""
    return _Eval(document, dict(packs or {})).decision(revision)


class StaticPolicyDecisionPoint:
    """Refused outside `AEP_ENV=test` (02 §12.5): `env` is the deployment's, passed by whoever builds it."""

    def __init__(
        self,
        *,
        env: str,
        packs: Mapping[str, PackRules] | None = None,
        revision: str = STATIC_REVISION,
        pack_policies: Mapping[str, str] | None = None,
    ) -> None:
        if env != "test":
            raise PlatformError(
                "internal.error", "The static policy decision point is refused unless AEP_ENV=test."
            )
        self._packs = dict(packs or {})
        self._revision = revision
        # What a test says the "running bundle" holds; by default nothing, so no release that ships a policy
        # file is activated against the static engine (04 §4.2).
        self.pack_policies = dict(pack_policies or {})

    async def evaluate(self, request: PolicyInput) -> PolicyDecision:
        return evaluate_document(request.document(), packs=self._packs, revision=self._revision)

    async def revision(self) -> str:
        return self._revision

    async def meta(self) -> RunningBundle:
        return RunningBundle(
            revision=self._revision, content_hash="", sources=[], pack_policies=dict(self.pack_policies)
        )
