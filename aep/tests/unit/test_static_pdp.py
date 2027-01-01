"""The static rendering of the baseline (`aep.policies.static`): one case per reason code, the
obligations, and the refusal to run anywhere but `AEP_ENV=test`. The same cases run against OPA in
`test_static_and_opa_agree` (tests/integration/test_policy_opa.py), which keeps the two from drifting.
"""

import pytest

from aep.common.errors import PlatformError
from aep.common.settings import Settings
from aep.policies.models import PolicyInput
from aep.policies.static import StaticPolicyDecisionPoint, evaluate_document
from aep.runtime.container import build_policy_decision_point
from tests.support.policy_cases import CASES, INVALID_CASES, PACK_CASES, Case

pytestmark = pytest.mark.unit

# Every reason code the baseline can produce (04 §4.3), and one besides for a pack's own rule.
REASON_CODES = {
    "input.invalid",
    "action.unknown",
    "tenant.mismatch",
    "scope.operator_only",
    "service.not_permitted",
    "permission.missing",
    "change.self",
    "change.not_requester",
    "lock.self",
    "baseline.self_approval",
    "capability.disabled",
    "capability.not_active",
    "agent.not_allowlisted",
    "agent.callee_forbidden",
    "agent.side_effect_forbidden",
    "agent.external_after_untrusted",
    "risk.r4_restricted",
    "classification.exceeds_clearance",
    "residency.violation",
    "owner.mismatch",
    "approval.self",
    "approval.invalid",
    "pack.sample_pack.po_external_channel",
}


def test_there_is_a_case_for_each_reason_code_alone() -> None:
    cases = CASES + PACK_CASES + INVALID_CASES
    alone = {c.reasons[0] for c in cases if len(c.reasons) == 1 and c.reasons != ["ok"]}
    assert alone == REASON_CODES


@pytest.mark.parametrize("case", CASES + PACK_CASES + INVALID_CASES, ids=lambda c: c.name)
async def test_case(case: Case) -> None:
    if case.whole:
        decision = await StaticPolicyDecisionPoint(env="test", packs=case.packs).evaluate(
            PolicyInput.model_validate(case.document)
        )
    else:  # `PolicyInput` refuses it: the platform cannot build one, a query by hand can
        decision = evaluate_document(case.document, packs=case.packs)
    assert decision.reasons == case.reasons
    assert decision.allow is (case.reasons == ["ok"])
    assert decision.obligations.require_approval.required is case.approval
    assert decision.obligations.require_confirmation.required is case.confirmation
    assert decision.policy_revision == "static"


def test_min_approvals_is_two_only_under_dual_control_for_r3() -> None:
    dual = next(c for c in CASES if c.name == "dual control, one approver")
    assert evaluate_document(dual.document).obligations.require_approval.min_approvals == 2
    r3 = next(c for c in CASES if c.name == "r3 asks for approval")
    assert evaluate_document(r3.document).obligations.require_approval.min_approvals == 1


def test_approval_rule_names_why_it_was_asked() -> None:
    tainted = next(c for c in CASES if c.name == "tainted side effect")
    assert evaluate_document(tainted.document).obligations.require_approval.rule == "taint.requires_approval"
    r3 = next(c for c in CASES if c.name == "r3 asks for approval")
    assert evaluate_document(r3.document).obligations.require_approval.rule == "risk.approval_required"


def test_a_pack_cannot_allow() -> None:
    """A pack contributes denials and the approval flag; nothing it returns turns a denial into an allow."""
    from aep.policies.static import PackRules

    refused = next(c for c in CASES if c.name == "permission.missing")
    lenient = {"sample_pack": PackRules(deny=lambda _i: [], require_approval=lambda _i: False)}
    assert evaluate_document(refused.document, packs=lenient).reasons == ["permission.missing"]
    asks = {"sample_pack": PackRules(require_approval=lambda _i: True)}  # the weather capability's own pack
    allowed = next(c for c in CASES if c.name == "allow")
    decision = evaluate_document(allowed.document, packs=asks)
    assert decision.allow and decision.obligations.require_approval.required


@pytest.mark.parametrize("env", ["dev", "staging", "prod", ""])
def test_refused_outside_test_env(env: str) -> None:
    with pytest.raises(PlatformError) as refused:
        StaticPolicyDecisionPoint(env=env)
    assert refused.value.code == "internal.error"


def test_the_settings_refuse_the_static_engine_outside_test(settings: Settings) -> None:
    slipped = settings.model_copy(update={"env": "dev", "policy_engine": "static"})
    with pytest.raises(ValueError, match="AEP_POLICY_ENGINE=static is refused"):
        slipped.validate_for_env()  # what create_app runs at start-up
    # And the container's builder, handed settings that were never validated, refuses again.
    with pytest.raises(PlatformError):
        build_policy_decision_point(slipped, None)  # type: ignore[arg-type]


def test_the_container_builds_the_static_engine_only_for_test(settings: Settings) -> None:
    built = build_policy_decision_point(settings.model_copy(update={"policy_engine": "static"}), None)  # type: ignore[arg-type]
    assert isinstance(built, StaticPolicyDecisionPoint)


def test_an_absent_key_is_not_a_null_one() -> None:
    """The whole-input check reads the document itself: a key present with null passes `keys_present`, the
    same key absent does not."""
    from aep.policies.static import keys_present

    whole = next(c for c in CASES if c.name == "allow").document
    assert keys_present(whole)
    with_null = {**whole, "context": {**whole["context"], "acting_agent": None}}  # type: ignore[dict-item]
    assert keys_present(with_null)
    without = {**whole, "context": {k: v for k, v in whole["context"].items() if k != "acting_agent"}}  # type: ignore[union-attr]
    assert not keys_present(without)


def test_a_pack_is_read_only_for_its_own_resources() -> None:
    from aep.policies.static import PackRules

    everything = {
        "other_pack": PackRules(deny=lambda _i: ["everything"], require_approval=lambda _i: True),
        "sample_pack": PackRules(deny=lambda _i: ["no_weather"]),
    }
    allowed = next(c for c in CASES if c.name == "allow")  # weather.current.read, of sample_pack
    assert evaluate_document(allowed.document, packs=everything).reasons == ["pack.sample_pack.no_weather"]
    del everything["sample_pack"]
    decision = evaluate_document(allowed.document, packs=everything)
    assert decision.allow and not decision.obligations.require_approval.required


def test_known_actions_are_the_contracts() -> None:
    """The actions of the table in 02 §12.3 are the baseline's `known_actions` — the static engine's here, and
    OPA's through the parity tests (an action one side knows and the other does not is `action.unknown` on
    one side only)."""
    import re
    from pathlib import Path

    from aep.policies.static import KNOWN_ACTIONS

    text = (Path(__file__).resolve().parents[3] / "docs" / "platform" / "02-contracts.md").read_text("utf-8")
    section = text[text.index("### 12.3 Actions") : text.index("### 12.4 Decision")]
    documented = set()
    for line in section.splitlines():
        if line.startswith("| `"):
            first = line.split("|")[1]
            documented |= set(re.findall(r"`([a-z_]+\.[a-z_]+)`", first))
    assert documented == set(KNOWN_ACTIONS), (
        sorted(documented - KNOWN_ACTIONS),
        sorted(KNOWN_ACTIONS - documented),
    )


def test_the_static_engine_answers_every_generated_input() -> None:
    """The generator of the parity test, run through the static engine alone: no input makes it raise, and
    about one in ten is not whole."""
    from aep.policies.static import input_whole
    from tests.support.policy_cases import SAMPLE_PACK
    from tests.support.policy_generated import generated

    documents = list(generated())
    for _how, document in documents:
        decision = evaluate_document(document, packs=SAMPLE_PACK)
        assert decision.allow == (decision.reasons == ["ok"])
    broken = sum(1 for _, d in documents if not input_whole(d))
    assert 0.05 * len(documents) < broken < 0.2 * len(documents)


def test_the_generated_inputs_hold_the_reviewers_two_divergences() -> None:
    """The differential run of the review found two inputs on which the engines disagreed before the baseline
    checked the shapes of the optional objects: an acting agent without `allowed_capabilities`, and
    `approver_ids` given as a string. The parity test's generated set holds both, so it would have caught
    each."""
    from tests.support.policy_generated import generated

    documents = [d for _, d in generated()]

    def context(d: dict[str, object]) -> dict[str, object]:
        part = d.get("context")
        return part if isinstance(part, dict) else {}

    agents = [context(d).get("acting_agent") for d in documents]
    approvals = [context(d).get("approval") for d in documents]
    assert any(isinstance(a, dict) and "id" in a and "allowed_capabilities" not in a for a in agents)
    assert any(isinstance(a, dict) and isinstance(a.get("approver_ids"), str) for a in approvals)
    assert any(isinstance(a, dict) and a.get("approver_ids") == ["u-boss", "u-boss"] for a in approvals)
