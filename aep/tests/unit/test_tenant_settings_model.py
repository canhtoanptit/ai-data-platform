"""`TenantSettings` (02 §3.4): every key with its default, the ranges the document gives, the enumerations;
and `effective_content_capture`, the one comparison of the tenant's capture level with the platform's
ceiling."""

import itertools
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from aep.common.settings import CONTENT_CAPTURE_ORDER, effective_content_capture
from aep.common.types import TenantSettings

pytestmark = pytest.mark.unit

DOCS = Path(__file__).resolve().parents[3] / "docs" / "platform" / "02-contracts.md"


def _load(path: str, value: Any) -> TenantSettings:
    """A settings document holding one key at `path` (dotted)."""
    document: dict[str, Any] = {}
    node = document
    *parents, leaf = path.split(".")
    for name in parents:
        node = node.setdefault(name, {})
    node[leaf] = value
    return TenantSettings.model_validate(document)


def test_quality_defaults() -> None:
    settings = TenantSettings()
    assert settings.quality.review_enabled is False
    assert settings.quality.review_target_per_week == 30
    assert settings.quality.double_review_share == 0.0
    assert settings.quality.online_evaluation == "code"
    assert settings.quality.online_judge_budget_usd_per_day == 5.0
    assert settings.retention.captured_content_days == 14
    assert settings.content_capture == "metadata_only"
    assert TenantSettings.model_validate({}) == settings


def test_quality_ranges() -> None:
    for path, value in (
        ("quality.review_target_per_week", 501),
        ("quality.review_target_per_week", -1),
        ("quality.double_review_share", 0.6),
        ("quality.online_judge_budget_usd_per_day", 1001),
        ("retention.captured_content_days", 0),
        ("retention.captured_content_days", 31),
    ):
        with pytest.raises(ValidationError):
            _load(path, value)
    for path, value in (
        ("quality.review_target_per_week", 0),
        ("quality.review_target_per_week", 500),
        ("quality.double_review_share", 0.0),
        ("quality.double_review_share", 0.5),
        ("quality.online_judge_budget_usd_per_day", 0),
        ("quality.online_judge_budget_usd_per_day", 1000),
        ("retention.captured_content_days", 1),
        ("retention.captured_content_days", 30),
    ):
        _load(path, value)


def test_online_evaluation_takes_three_values() -> None:
    for value in ("off", "code", "judges"):
        assert _load("quality.online_evaluation", value).quality.online_evaluation == value
    for value in ("sometimes", "", "OFF", None):
        with pytest.raises(ValidationError):
            _load("quality.online_evaluation", value)


def test_effective_content_capture_is_the_lower_of_the_two() -> None:
    expected = {
        ("metadata_only", "metadata_only"): "metadata_only",
        ("metadata_only", "reference"): "metadata_only",
        ("metadata_only", "full"): "metadata_only",
        ("reference", "metadata_only"): "metadata_only",
        ("reference", "reference"): "reference",
        ("reference", "full"): "reference",
        ("full", "metadata_only"): "metadata_only",
        ("full", "reference"): "reference",
        ("full", "full"): "full",
    }
    pairs = list(itertools.product(CONTENT_CAPTURE_ORDER, repeat=2))
    assert len(pairs) == 9 and set(pairs) == set(expected)
    for (platform, tenant), lower in expected.items():
        assert effective_content_capture(platform, tenant) == lower
    for bad in (("partial", "full"), ("full", "partial"), ("", "reference")):
        with pytest.raises(ValueError):
            effective_content_capture(*bad)


def test_content_capture_takes_three_values() -> None:
    for value in ("metadata_only", "reference", "full"):
        assert _load("content_capture", value).content_capture == value
    for value in ("partial", "none", "FULL", ""):
        with pytest.raises(ValidationError):
            _load("content_capture", value)


# --- further ----------------------------------------------------------------------------------------------


def test_every_key_of_the_document_has_its_default() -> None:
    """The JSON block of 02 §3.4 is what `TenantSettings()` serialises to, key for key and value for value."""
    text = DOCS.read_text("utf-8")
    section = text[text.index("### 3.4 `TenantSettings`") : text.index("### 3.5")]
    block = re.search(r"```json\n(.*?)```", section, re.S)
    assert block is not None
    documented = json.loads(block.group(1))
    actual = TenantSettings().model_dump(mode="json")
    actual["budget"]["per_request"]["max_cost_usd"] = float(
        Decimal(actual["budget"]["per_request"]["max_cost_usd"])
    )
    assert actual == documented


def test_documented_ranges() -> None:
    for path, bad, good in (
        ("budget.max_concurrent_workflows", 0, 500),
        ("budget.max_concurrent_workflows", 501, 1),
        ("approvals.decision_max_auth_age_seconds", 299, 86400),
        ("approvals.authz_window_seconds", 3599, 604800),
        ("approvals.authz_window_seconds", 604801, 3600),
        ("approvals.reminder_after_fraction", 0.95, 0.9),
        ("guards.injection_block_score", 0.79, 0.80),
    ):
        with pytest.raises(ValidationError):
            _load(path, bad)
        _load(path, good)


def test_unknown_keys_and_values_are_errors() -> None:
    with pytest.raises(ValidationError):
        TenantSettings.model_validate({"no_such_key": True})
    with pytest.raises(ValidationError):
        _load("guards.detection.user_input", "block")
    with pytest.raises(ValidationError):
        _load("model_policy.max_classification_external", "secret")
    with pytest.raises(ValidationError):
        _load("routing.compound_requests", "both")


def test_a_partial_document_keeps_the_other_defaults() -> None:
    settings = TenantSettings.model_validate({"budget": {"daily_cost_usd": 0.0, "monthly_cost_usd": 0.0}})
    assert settings.budget.daily_cost_usd == 0.0
    assert settings.budget.per_request.max_tasks == 8
    assert settings.budget.max_concurrent_workflows == 20
    assert settings.access.broad_principals == ["role:employee"]
