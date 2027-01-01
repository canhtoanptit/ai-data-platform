"""Who may change which tenant setting, and what waits for a second person (02 §21.3).

One case per row of the tightening table, in both directions; the map of classes compared with the settings
model, so a new key without a class fails; and the classification of a whole patch.
"""

from typing import Any

import pytest

from aep.common.errors import PlatformError
from aep.common.types import TenantSettings
from aep.policies.settings_rules import (
    SETTING_CLASS,
    TIGHTENINGS,
    changes,
    classify_patch,
    is_tightening,
    leaf_keys,
    merge_patch,
    patched,
    setting_class,
)

pytestmark = pytest.mark.unit


def settings(**groups: Any) -> TenantSettings:
    return TenantSettings.model_validate(groups)


def classify(before: dict[str, Any], after: dict[str, Any]) -> str:
    return classify_patch(TenantSettings.model_validate(before), TenantSettings.model_validate(after))


# Each row of the table: the key, a value, and a value that closes something more. The forward direction is a
# tightening; the reverse never is.
TABLE: list[tuple[str, Any, Any]] = [
    ("approvals.r2_requires_approval", False, True),
    ("approvals.r3_dual_control", False, True),
    ("approvals.decision_max_auth_age_seconds", 900, 300),
    ("approvals.authz_window_seconds", 604800, 3600),
    ("guards.strict_sources", False, True),
    ("guards.trusted_sources", ["src.a", "src.b"], ["src.a"]),
    ("guards.link_allowlist", ["docs.example", "*.acme.example"], ["docs.example"]),
    ("guards.review_enabled", True, False),
    ("understanding.review_enabled", True, False),
    ("quality.review_enabled", True, False),
    ("content_capture", "reference", "metadata_only"),
    ("quality.online_evaluation", "code", "off"),
    ("model_policy.max_classification_external", "confidential", "internal"),
    ("access.broad_principals", ["role:employee"], ["role:employee", "group:/staff"]),
    ("notifications.webhook_url", "https://hooks.acme.example/aep", None),
    ("retention.captured_content_days", 14, 7),
]


def test_the_table_is_the_documented_rows() -> None:
    assert {key for key, _, _ in TABLE} == set(TIGHTENINGS)


@pytest.mark.parametrize(("key", "looser", "tighter"), TABLE)
def test_each_row_tightens_one_way_only(key: str, looser: Any, tighter: Any) -> None:
    assert is_tightening(key, looser, tighter)
    assert not is_tightening(key, tighter, looser)
    assert not is_tightening(key, looser, looser)


def test_a_list_that_loses_one_entry_and_gains_another_is_not_a_tightening() -> None:
    assert not is_tightening("guards.trusted_sources", ["a", "b"], ["a", "c"])
    assert not is_tightening("access.broad_principals", ["role:employee"], ["group:/staff"])


def test_a_key_outside_the_table_never_tightens() -> None:
    # Moving a detector to `enforce` refuses people's messages: it waits for a second person (02 §21.3).
    assert not is_tightening("guards.detection.user_input", "observe", "enforce")
    assert not is_tightening("notifications.secret_ref", "vault:a", None)
    assert not is_tightening("no.such.key", True, False)


def test_every_settings_key_has_a_class() -> None:
    assert set(leaf_keys(TenantSettings)) == set(SETTING_CLASS)
    assert set(SETTING_CLASS.values()) == {"operator", "ordinary", "security"}


def test_a_key_the_map_does_not_list_is_security() -> None:
    assert setting_class("guards.detection.new_stage") == "security"


def test_two_keys_under_one_prefix_can_differ() -> None:
    assert setting_class("approvals.default_expiry_seconds") == "ordinary"
    assert setting_class("approvals.r2_requires_approval") == "security"
    assert setting_class("understanding.review_sample_rate") == "ordinary"
    assert setting_class("understanding.review_enabled") == "security"


def test_the_operators_keys_are_budget_and_rate_limits() -> None:
    operator = {key for key, cls in SETTING_CLASS.items() if cls == "operator"}
    assert operator == {key for key in SETTING_CLASS if key.startswith(("budget.", "rate_limits."))}


def test_mixed_patch_takes_most_demanding_class() -> None:
    assert classify({}, {"default_locale": "en-GB"}) == "ordinary"
    assert (
        classify({}, {"default_locale": "en-GB", "guards": {"strict_sources": True}}) == "security_tightening"
    )
    assert classify({}, {"default_locale": "en-GB", "guards": {"trusted_sources": ["src.a"]}}) == "security"
    # A tightening and a loosening together are held, by the loosening.
    both = {"guards": {"strict_sources": True, "trusted_sources": ["src.a"]}}
    assert classify({}, both) == "security"
    assert classify({}, {}) == "ordinary"  # nothing changes


def test_operator_and_tenant_keys_do_not_mix() -> None:
    assert classify({}, {"budget": {"monthly_cost_usd": 2000.0}}) == "operator"
    with pytest.raises(PlatformError) as refused:
        classify({}, {"budget": {"monthly_cost_usd": 2000.0}, "default_locale": "en-GB"})
    assert refused.value.code == "request.invalid" and refused.value.spec.http_status == 422
    assert refused.value.details["reason"] == "mixed_owners"


def test_lowering_authz_window_is_a_tightening() -> None:
    wide = {"approvals": {"authz_window_seconds": 604800}}
    narrow = {"approvals": {"authz_window_seconds": 3600}}
    assert classify(wide, narrow) == "security_tightening"
    assert classify(narrow, wide) == "security"


def test_captured_content_days_lowered_is_immediate_raised_is_held() -> None:
    assert classify(
        {"retention": {"captured_content_days": 14}}, {"retention": {"captured_content_days": 3}}
    ) == ("security_tightening")
    assert classify(
        {"retention": {"captured_content_days": 3}}, {"retention": {"captured_content_days": 14}}
    ) == ("security")


def test_quality_keys_have_the_classes_of_02_21_3() -> None:
    assert setting_class("quality.review_enabled") == "security"
    assert setting_class("quality.online_evaluation") == "security"
    assert setting_class("quality.review_target_per_week") == "ordinary"
    assert setting_class("quality.double_review_share") == "ordinary"
    assert setting_class("quality.online_judge_budget_usd_per_day") == "ordinary"
    assert setting_class("content_capture") == "security"
    # Ordinary only when lowered: security, and the lowering is the table's tightening.
    assert setting_class("retention.captured_content_days") == "security"
    assert is_tightening("retention.captured_content_days", 14, 1)


def test_content_capture_towards_metadata_only_is_a_tightening() -> None:
    assert classify({"content_capture": "full"}, {"content_capture": "reference"}) == "security_tightening"
    assert (
        classify({"content_capture": "reference"}, {"content_capture": "metadata_only"})
        == "security_tightening"
    )
    assert (
        classify({"content_capture": "full"}, {"content_capture": "metadata_only"}) == "security_tightening"
    )
    assert classify({"content_capture": "metadata_only"}, {"content_capture": "reference"}) == "security"
    assert not is_tightening("content_capture", "full", "everything")  # an unknown level is nothing


def test_online_evaluation_towards_off_is_a_tightening() -> None:
    def q(level: str) -> dict[str, Any]:
        return {"quality": {"online_evaluation": level}}

    assert classify(q("judges"), q("code")) == "security_tightening"
    assert classify(q("code"), q("off")) == "security_tightening"
    assert classify(q("code"), q("judges")) == "security"
    assert classify(q("off"), q("code")) == "security"


def test_quality_review_enabled_off_is_a_tightening() -> None:
    on, off = {"quality": {"review_enabled": True}}, {"quality": {"review_enabled": False}}
    assert classify(on, off) == "security_tightening"
    assert classify(off, on) == "security"


def test_merge_patch_follows_rfc_7396() -> None:
    stored: Any = {"guards": {"strict_sources": True, "trusted_sources": ["a"]}, "default_locale": "fr"}
    assert merge_patch(stored, {"guards": {"trusted_sources": ["b"]}}) == {
        "guards": {"strict_sources": True, "trusted_sources": ["b"]},
        "default_locale": "fr",
    }
    # `null` removes a member, which then takes its default.
    assert merge_patch(stored, {"default_locale": None}) == {"guards": stored["guards"]}
    assert merge_patch(stored, {"guards": None}) == {"default_locale": "fr"}
    assert merge_patch({"a": 1}, ["replaced"]) == ["replaced"]
    assert merge_patch("x", {"a": {"b": None, "c": 1}}) == {"a": {"c": 1}}


def test_a_patch_is_validated_whole_and_refused_by_field_path_only() -> None:
    _, old, new = patched({}, {"approvals": {"authz_window_seconds": 7200}})
    assert old.approvals.authz_window_seconds == 604800 and new.approvals.authz_window_seconds == 7200
    with pytest.raises(PlatformError) as refused:
        patched({}, {"approvals": {"authz_window_seconds": 60}, "notifications": {"secret_ref": 12345}})
    error = refused.value
    assert error.code == "request.invalid" and error.details["reason"] == "invalid"
    assert error.details["fields"] == ["approvals.authz_window_seconds", "notifications.secret_ref"]
    assert "12345" not in error.message and "60" not in error.message.split(":")[0]
    with pytest.raises(PlatformError):
        patched({}, {"no_such_group": {}})


def test_changes_name_each_key_with_its_old_and_new_value() -> None:
    old = settings()
    new = settings(notifications={"secret_ref": "vault:kv/aep/webhook"}, guards={"strict_sources": True})
    assert changes(old, new) == [
        {"key": "notifications.secret_ref", "old": None, "new": "vault:kv/aep/webhook"},
        {"key": "guards.strict_sources", "old": False, "new": True},
    ]
