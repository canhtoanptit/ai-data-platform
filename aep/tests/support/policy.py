"""The policy decision point in a test without I/O (00-plan §4): the static rendering of the baseline
(`AEP_ENV=test` only), decisions recorded in memory, and permissions handed in by the test.

`static_policy(...)` gives a `PolicyService` and a `PolicyRevisionWatcher` wired exactly as the container
wires them, but on `StaticPolicyDecisionPoint`, `MemoryDecisionRecorder` and `MemoryBundleLedger`. The
integration and security tests use the real OPA and the real table instead.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Literal

from aep.common.clock import Clock
from aep.common.settings import Settings
from aep.observability.audit import AuditEvent
from aep.policies.denials import DenialFolder
from aep.policies.models import RunningBundle
from aep.policies.revision import PolicyRevisionWatcher
from aep.policies.service import DecisionRecord, PermissionSource, PolicyService
from aep.policies.static import PackRules, StaticPolicyDecisionPoint


class MemoryDecisionRecorder:
    """Every decision recorded, with the audit event it came with (or None)."""

    def __init__(self) -> None:
        self.records: list[DecisionRecord] = []
        self.events: list[AuditEvent] = []
        self.fail: Exception | None = None

    async def record(self, record: DecisionRecord, event: AuditEvent | None) -> None:
        if self.fail is not None:
            raise self.fail
        self.records.append(record)
        if event is not None:
            self.events.append(event)

    def reasons(self, action: str | None = None) -> list[list[str]]:
        return [r.reasons for r in self.records if action is None or r.action == action]


class MemoryBundleLedger:
    def __init__(self) -> None:
        self.recorded: list[RunningBundle] = []

    async def record(self, bundle: RunningBundle) -> bool:
        if any(b.revision == bundle.revision for b in self.recorded):
            return False
        self.recorded.append(bundle)
        return True


class MemoryDecisionEventSink:
    """Where a `DenialFolder` writes the events that close its windows, in memory."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def write(self, event: AuditEvent) -> None:
        self.events.append(event)


class GrantedPermissions:
    """A `PermissionSource` that answers what the test granted: `grant(tenant, principal, permissions)`; a
    principal nobody granted anything holds nothing. Not the resolver's rules — a test that needs the operator
    rule or a machine's ceiling uses the real `PermissionResolver` on fake bindings."""

    def __init__(self) -> None:
        self.grants: dict[tuple[str, str], frozenset[str]] = {}

    def grant(self, tenant_id: str, principal: str, permissions: Sequence[str] | frozenset[str]) -> None:
        self.grants[(tenant_id, principal)] = frozenset(permissions)

    async def resolve(
        self,
        tenant_id: str,
        principals: Sequence[str],
        *,
        subject_type: Literal["user", "service"] = "user",
    ) -> frozenset[str]:
        held: set[str] = set()
        for principal in principals:
            held |= self.grants.get((tenant_id, principal), frozenset())
        return frozenset(held)


def static_policy(
    settings: Settings,
    clock: Clock,
    permissions: PermissionSource,
    *,
    residency: Callable[[str], Awaitable[str]] | None = None,
    packs: Mapping[str, PackRules] | None = None,
    pack_policies: Mapping[str, str] | None = None,
    folder: DenialFolder | None = None,
) -> tuple[PolicyService, PolicyRevisionWatcher, MemoryDecisionRecorder]:
    """`folder`: a `DenialFolder` to fold repeated denials with (the container always has one); without it
    every denial is recorded, which the tests that count records per refusal rely on."""

    async def anywhere(_tenant_id: str) -> str:
        return "any"

    pdp = StaticPolicyDecisionPoint(env=settings.env, packs=packs, pack_policies=pack_policies)
    recorder = MemoryDecisionRecorder()
    service = PolicyService(pdp, recorder, permissions, residency or anywhere, settings, clock, folder=folder)
    return service, PolicyRevisionWatcher(pdp, MemoryBundleLedger(), clock), recorder
