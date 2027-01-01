"""The sample pack's `quality` block (WP-4.4, usecases/01 §1.7): `sample.briefing.create` is the pack's first
capability whose answer a model composes, and its agent calls tools — so the pack names who reviews such
answers (a sensitive permission nobody holds by default) and an objective for the capability, and rules
K15-K17 and C15 have nothing to say about it."""

from pathlib import Path

import pytest
import yaml

from aep import __version__
from aep.planning.validator import ExampleChecker
from aep.registry.loader import load_pack
from aep.registry.validator import validate_pack
from tests.support.intents import SAMPLE_PACK
from tests.support.packs import HOSTS, TODAY_CLOCK

pytestmark = pytest.mark.integration


def test_sample_pack_validates_without_k16() -> None:
    report = validate_pack(
        load_pack(SAMPLE_PACK),
        platform_version=__version__,
        granted_tier="trusted_in_process",
        existing={},
        internal_hosts=HOSTS,
        plan_checker=ExampleChecker(),
        clock=TODAY_CLOCK,
    )
    assert report.valid, [i for i in report.issues if i.severity == "error"]
    assert [i for i in report.issues if i.rule in {"K15", "K16", "K17"}] == []
    assert [i for i in report.issues if i.rule == "C15" and i.severity == "error"] == []


def test_review_permission_is_sensitive_and_unbound() -> None:
    pack = yaml.safe_load((Path(SAMPLE_PACK) / "pack.yaml").read_text(encoding="utf-8"))
    spec = pack["spec"]
    assert spec["quality"]["reviewPermission"] == "sample.quality.review"
    assert spec["quality"]["owner"] == "people-operations"
    assert spec["quality"]["objectives"] == [{"capability": "sample.briefing.create", "minPassShare": 0.9}]
    [permission] = [p for p in spec["permissions"] if p["id"] == "sample.quality.review"]
    assert permission.get("sensitive") is True
    assert all("sample.quality.review" not in b["permissions"] for b in spec["roleBindings"])
    # The briefing itself is bound to employees.
    [employee] = [b for b in spec["roleBindings"] if b["principal"] == "role:employee"]
    assert "sample.briefing.read" in employee["permissions"]
