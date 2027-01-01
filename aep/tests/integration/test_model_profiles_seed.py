"""The seven rows of `control.model_profiles` the development seed writes (WP-2.2, 02 §15, 07 §3.2)."""

from pathlib import Path

import pytest
import yaml
from sqlalchemy import text

from aep.common.settings import Settings
from aep.devtools.seed import seed
from aep.models.profiles import DatabaseProfileLoader, ModelProfile
from aep.storage.engine import Engines
from aep.storage.session import platform_session
from tests.support.db import admin_conn

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[3]
MOCK_CONFIG = REPO / "deploy" / "litellm" / "config.mock.yaml"

SIX_PINNED = {
    "fast-classifier": "mock-fast",
    "general-reasoning": "mock-general",
    "high-accuracy-planner": "mock-planner",
    "embedding-default": "mock-embed",
    "reranker-default": "mock-rerank",
    "judge-default": "mock-judge",
}


async def profiles(engines: Engines) -> dict[str, ModelProfile]:
    async with platform_session(engines) as conn:
        rows = (
            (await conn.execute(text("select name from control.model_profiles order by name")))
            .scalars()
            .all()
        )
    loader = DatabaseProfileLoader(engines)
    found = {name: await loader.load(name) for name in rows}
    return {name: profile for name, profile in found.items() if profile is not None}


async def test_seed_creates_seven_profiles_including_judge_default(engines: Engines) -> None:
    rows = await profiles(engines)
    assert set(rows) == {*SIX_PINNED, "vision-document-understanding"}
    assert len(rows) == 7
    judge = rows["judge-default"]
    assert (judge.purpose, judge.gateway_model) == ("chat", "judge-default")
    assert {n: p.purpose for n, p in rows.items()} == {
        "fast-classifier": "chat",
        "general-reasoning": "chat",
        "high-accuracy-planner": "chat",
        "embedding-default": "embedding",
        "reranker-default": "rerank",
        "vision-document-understanding": "vision",
        "judge-default": "chat",
    }
    assert all(p.gateway_model == name and p.status == "active" for name, p in rows.items())
    assert all(
        p.allowed_classifications == ["public", "internal"] and p.allowed_residencies == ["any"]
        for p in rows.values()
    )


def routed_models() -> dict[str, str]:
    """What the mock gateway configuration routes each model group to, without the provider prefix."""
    config = yaml.safe_load(MOCK_CONFIG.read_text(encoding="utf-8"))
    return {
        entry["model_name"]: entry["litellm_params"]["model"].split("/", 1)[1]
        for entry in config["model_list"]
    }


async def test_seed_pins_each_profile_to_its_mock_model(engines: Engines) -> None:
    rows = await profiles(engines)
    routed = routed_models()
    assert {name: rows[name].provider_model for name in SIX_PINNED} == SIX_PINNED
    # The pin is the model the configuration routes the group to: read from the file, not typed twice.
    assert {name: rows[name].provider_model for name in SIX_PINNED} == {
        name: routed[name] for name in SIX_PINNED
    }
    assert all(rows[name].retires_on is None for name in SIX_PINNED)
    # The seventh has no group in the file and stays unpinned.
    assert "vision-document-understanding" not in routed
    assert rows["vision-document-understanding"].provider_model is None


async def test_seed_is_idempotent(engines: Engines, db: Settings) -> None:
    before = await profiles(engines)
    again = await seed(engines, db)
    assert again.model_profiles == 0
    assert await profiles(engines) == before

    # A pin, a routing or a status changed behind its back is put back, and the version is left alone.
    async with admin_conn() as conn:
        await conn.execute(
            "update control.model_profiles set provider_model = 'other', version = 5"
            " where name = 'judge-default'"
        )
        await conn.execute(
            "update control.model_profiles set status = 'disabled' where name = 'fast-classifier'"
        )
    repaired = await seed(engines, db)
    assert repaired.model_profiles == 2
    after = await profiles(engines)
    assert after["judge-default"].provider_model == "mock-judge"
    assert after["judge-default"].version == 5
    assert after["fast-classifier"].status == "active"
    assert (await seed(engines, db)).model_profiles == 0
