"""The lifecycle table of 08 §9 as a state machine, with no database (WP-1.3): every legal transition passes
for the right actor, every other pair is refused, and the rules about who — the operator plane, the
permission, the submitter, the suspender, a machine, the development autoload — each have a case that fails
without them."""

import itertools
from typing import get_args

import pytest

from aep.common.errors import PlatformError
from aep.common.settings import Settings
from aep.policies.scopes import PLATFORM_PERMISSIONS
from aep.registry.lifecycle import (
    AUTOLOAD_ACTOR,
    TRANSITIONS,
    ReleaseFacts,
    TransitionActor,
    check_transition,
)
from aep.registry.repository import ReleaseStatus

pytestmark = pytest.mark.unit

STATUSES = get_args(ReleaseStatus)
SUBMITTER = "sub-submitter"
SUSPENDER = "sub-suspender"
EVERY_REGISTRY_PERMISSION = frozenset(
    {
        "platform.registry.read",
        "platform.registry.submit",
        "platform.registry.review",
        "platform.registry.activate",
        "platform.killswitch",
    }
)


def actor(subject: str, *permissions: str, tenant: str = "acme", kind: str = "user") -> TransitionActor:
    return TransitionActor(subject, tenant, frozenset(permissions), kind)  # type: ignore[arg-type]


def facts(status: str, *, warnings: frozenset[str] = frozenset()) -> ReleaseFacts:
    return ReleaseFacts(status, SUBMITTER, SUSPENDER, warnings)


def refusal(
    status: str,
    to: str,
    who: TransitionActor,
    settings: Settings,
    comment: str = "a comment",
    **kwargs: object,
) -> PlatformError:
    with pytest.raises(PlatformError) as caught:
        check_transition(facts(status), to, who, comment, settings, **kwargs)  # type: ignore[arg-type]
    return caught.value


def reason(error: PlatformError) -> object:
    return error.details.get("reason")


def right_actor(status: str, to: str) -> TransitionActor:
    """Someone the table lets make this move."""
    rule = TRANSITIONS[(status, to)]
    assert rule.permission is not None
    # The submitter moves a validated release on; the others are somebody else.
    return actor(SUBMITTER if rule.who == "submitter" else "sub-operator", rule.permission)


LEGAL = [pair for pair in TRANSITIONS if pair != ("draft", "validated")]


@pytest.mark.parametrize(("status", "to"), LEGAL)
def test_every_legal_transition_passes_for_the_right_actor(settings: Settings, status: str, to: str) -> None:
    rule = check_transition(facts(status), to, right_actor(status, to), "reviewed and accepted", settings)
    assert rule is TRANSITIONS[(status, to)]


def test_reinstating_asks_the_activation_permission_a_person_and_a_comment(settings: Settings) -> None:
    holder = actor("sub-operator", "platform.registry.activate")
    assert (
        reason(refusal("deprecated", "active", actor("sub-operator", "platform.registry.review"), settings))
        == "permission"
    )
    assert (
        refusal("deprecated", "active", holder, settings, comment=" ").details["reason"] == "comment_required"
    )
    machine = actor("svc", "platform.registry.activate", kind="service")
    assert reason(refusal("deprecated", "active", machine, settings)) == "service.not_permitted"
    # The one who suspended another release may reinstate: separation of duties is for lifting a suspension.
    assert check_transition(facts("deprecated"), "active", holder, "back to the last good one", settings)


def test_the_installers_own_move_is_automatic_and_only_that(settings: Settings) -> None:
    installer = actor("system:validator", tenant="_platform", kind="system")
    assert (
        check_transition(facts("draft"), "validated", installer, "", settings, automatic=True).who
        == "automatic"
    )
    # A person cannot ask for it, whoever they are.
    nobody_special = actor("sub-operator", *EVERY_REGISTRY_PERMISSION)
    assert reason(refusal("draft", "validated", nobody_special, settings)) == "automatic_transition"
    # And the installer cannot make a move that is anyone's to ask for.
    with pytest.raises(PlatformError) as caught:
        check_transition(facts("validated"), "security_review", installer, "", settings, automatic=True)
    assert reason(caught.value) == "illegal_transition"


def test_the_table_is_the_one_of_the_document() -> None:
    assert sorted(TRANSITIONS) == sorted(
        [
            ("draft", "validated"),
            ("validated", "security_review"),
            ("security_review", "approved"),
            ("security_review", "rejected"),
            ("approved", "active"),
            ("active", "deprecated"),
            ("deprecated", "retired"),
            ("active", "suspended"),
            ("deprecated", "suspended"),
            ("deprecated", "active"),
            ("suspended", "active"),
        ]
    )
    # Only the listed permissions are ever asked for, and every one is a platform permission.
    asked = {rule.permission for rule in TRANSITIONS.values() if rule.permission}
    assert asked <= set(PLATFORM_PERMISSIONS)
    assert asked == EVERY_REGISTRY_PERMISSION - {"platform.registry.read"}


@pytest.mark.parametrize(
    ("status", "to"), [p for p in itertools.product(STATUSES, STATUSES) if p not in TRANSITIONS]
)
def test_every_illegal_pair_raises(settings: Settings, status: str, to: str) -> None:
    # Even for someone who holds every permission there is: the table, not the permission, decides.
    error = refusal(status, to, actor("sub-operator", *EVERY_REGISTRY_PERMISSION), settings)
    assert error.code == "conflict.state"
    assert error.details == {"reason": "illegal_transition", "from": status, "to": to}


def test_a_status_the_document_does_not_have_is_refused_too(settings: Settings) -> None:
    assert reason(refusal("active", "published", actor("x", *EVERY_REGISTRY_PERMISSION), settings)) == (
        "illegal_transition"
    )
    assert reason(refusal("archived", "active", actor("x", *EVERY_REGISTRY_PERMISSION), settings)) == (
        "illegal_transition"
    )


def test_reviewer_is_not_the_submitter(settings: Settings) -> None:
    submitter_with_review = actor(SUBMITTER, "platform.registry.review")
    error = refusal("security_review", "approved", submitter_with_review, settings)
    assert (error.code, reason(error), error.details["rule"]) == (
        "policy.denied",
        "separation_of_duties",
        "reviewer_is_submitter",
    )
    # Somebody else with the same permission may.
    other = actor("sub-reviewer", "platform.registry.review")
    assert check_transition(facts("security_review"), "approved", other, "ok", settings).who == "reviewer"


def test_rejecting_asks_a_reviewer_and_a_comment_but_not_a_different_person(settings: Settings) -> None:
    reviewer = actor("sub-reviewer", "platform.registry.review")
    assert (
        reason(refusal("security_review", "rejected", reviewer, settings, comment=" ")) == "comment_required"
    )
    assert check_transition(facts("security_review"), "rejected", reviewer, "no", settings).who == "reviewer"


def test_reactivation_by_the_suspender_is_refused(settings: Settings) -> None:
    suspender = actor(SUSPENDER, "platform.registry.activate")
    error = refusal("suspended", "active", suspender, settings)
    assert (error.code, reason(error), error.details["rule"]) == (
        "policy.denied",
        "separation_of_duties",
        "reactivator_is_suspender",
    )
    other = actor("sub-other", "platform.registry.activate")
    assert check_transition(facts("suspended"), "active", other, "fixed", settings).who == "activator"
    # Before anyone suspended it there is nobody to be: the rule has nothing to compare.
    unknown = ReleaseFacts("suspended", SUBMITTER, None)
    assert check_transition(unknown, "active", suspender, "fixed", settings).who == "activator"


def test_only_the_submitter_moves_a_validated_release_to_review(settings: Settings) -> None:
    other = actor("sub-other", "platform.registry.submit")
    assert reason(refusal("validated", "security_review", other, settings)) == "not_submitter"
    own = actor(SUBMITTER, "platform.registry.submit")
    assert check_transition(facts("validated"), "security_review", own, "", settings).who == "submitter"


def test_the_permission_must_be_the_one_the_move_asks_for(settings: Settings) -> None:
    for status, to in LEGAL:
        rule = TRANSITIONS[(status, to)]
        wrong = EVERY_REGISTRY_PERMISSION - {rule.permission or ""}
        who = actor(SUBMITTER if rule.who == "submitter" else "sub-operator", *wrong)
        error = refusal(status, to, who, settings)
        assert (error.code, reason(error), error.details["permission"]) == (
            "policy.denied",
            "permission",
            rule.permission,
        )


def test_an_operator_permission_counts_only_in_the_operator_tenant(settings: Settings) -> None:
    # `grace` of `globex`: platform_admin by name, with the permission even bound — it must do nothing.
    in_globex = actor("grace", *EVERY_REGISTRY_PERMISSION, tenant="globex")
    for status, to in LEGAL:
        error = refusal(status, to, in_globex, settings)
        assert (error.code, reason(error)) == ("policy.denied", "scope.operator_only")


def test_a_machine_may_submit_and_not_review_or_activate(settings: Settings) -> None:
    pipeline = actor(SUBMITTER, *EVERY_REGISTRY_PERMISSION, kind="service")
    assert check_transition(facts("validated"), "security_review", pipeline, "", settings).who == "submitter"
    for status, to in (
        ("security_review", "approved"),
        ("security_review", "rejected"),
        ("approved", "active"),
        ("active", "suspended"),
    ):
        error = refusal(status, to, pipeline, settings)
        assert (error.code, reason(error)) == ("policy.denied", "service.not_permitted")


@pytest.mark.parametrize(
    ("status", "to"),
    [
        ("security_review", "approved"),
        ("security_review", "rejected"),
        ("active", "suspended"),
        ("suspended", "active"),
    ],
)
def test_these_moves_need_a_comment(settings: Settings, status: str, to: str) -> None:
    who = right_actor(status, to)
    for blank in ("", "   \n"):
        error = refusal(status, to, who, settings, comment=blank)
        assert (error.code, reason(error)) == ("request.invalid", "comment_required")


def test_a_trust_tier_is_one_of_the_two(settings: Settings) -> None:
    reviewer = actor("sub-reviewer", "platform.registry.review")
    error = refusal("security_review", "approved", reviewer, settings, trust_tier="trusted")
    assert (error.code, reason(error)) == ("request.invalid", "trust_tier")
    for tier in ("trusted_in_process", "isolated_remote", None):
        check_transition(facts("security_review"), "approved", reviewer, "ok", settings, trust_tier=tier)


def test_every_warning_is_accepted_by_rule_id_in_the_comment(settings: Settings) -> None:
    reviewer = actor("sub-reviewer", "platform.registry.review")
    warned = facts("security_review", warnings=frozenset({"K3", "K15"}))
    with pytest.raises(PlatformError) as caught:
        check_transition(warned, "approved", reviewer, "checklist done; accepting K3", settings)
    assert (caught.value.code, reason(caught.value), caught.value.details["rules"]) == (
        "conflict.state",
        "warnings_not_accepted",
        ["K15"],
    )
    # Named as a word: `K150` or `K1` do not accept `K15`.
    with pytest.raises(PlatformError):
        check_transition(warned, "approved", reviewer, "accepting K3 and K150", settings)
    check_transition(warned, "approved", reviewer, "accepting K3, K15 as agreed with the owner", settings)
    # Rejecting needs no acceptance.
    check_transition(warned, "rejected", reviewer, "not like this", settings)


def test_the_autoload_exists_only_where_the_settings_say(settings: Settings) -> None:
    loader = TransitionActor.autoload()
    assert loader.subject_id == AUTOLOAD_ACTOR and loader.is_autoload
    # It walks a release through every step with no permission, without a second person and without
    # accepting the warnings (there is no reviewer to write the comment)...
    warned = frozenset({"K3"})
    for status, to in (
        ("validated", "security_review"),
        ("security_review", "approved"),
        ("approved", "active"),
    ):
        check_transition(facts(status, warnings=warned), to, loader, "development autoload", settings)
    # ...in dev and test, with auto-approve on. Never when the switch is off, and never elsewhere.
    off = settings.model_copy(update={"registry_auto_approve": False})
    assert reason(refusal("approved", "active", loader, off)) == "autoload_not_allowed"
    for env in ("staging", "prod"):
        elsewhere = settings.model_copy(update={"env": env})
        assert reason(refusal("approved", "active", loader, elsewhere)) == "autoload_not_allowed"


def test_a_person_cannot_pass_for_the_autoload(settings: Settings) -> None:
    impostor = actor(AUTOLOAD_ACTOR, kind="user")
    assert not impostor.is_autoload
    assert reason(refusal("approved", "active", impostor, settings)) == "permission"
