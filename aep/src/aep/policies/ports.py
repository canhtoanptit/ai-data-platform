"""The policy decision point (02 §12.5).

Two implementations: `OpaPolicyDecisionPoint` (HTTP, the only one a running platform uses) and
`StaticPolicyDecisionPoint`, the same rules in Python for unit tests, refused outside `AEP_ENV=test`.

Neither has an "allow on error" path. A decision point that cannot answer raises
`PlatformError("policy.unavailable")`; it never returns a decision it did not get.
"""

from typing import Protocol

from aep.policies.models import PolicyDecision, PolicyInput, RunningBundle


class PolicyDecisionPoint(Protocol):
    async def evaluate(self, request: PolicyInput) -> PolicyDecision:
        """The decision for one input, without a `decision_id` (the platform assigns it when it stores it)."""
        ...

    async def revision(self) -> str:
        """The revision of the rules being served (`data.aep.meta.revision`)."""
        ...


class BundleMeta(Protocol):
    """What the running bundle says about itself (`data.aep.meta`): read by the revision watcher and by the
    activation precondition of a pack that ships a policy file (04 §4.2)."""

    async def meta(self) -> RunningBundle: ...
