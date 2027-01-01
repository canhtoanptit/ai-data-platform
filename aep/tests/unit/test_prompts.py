"""Prompt files: the header names the prompt, and a stored hash makes a silent change fail (05 §12.3)."""

import json
from pathlib import Path

import pytest

from aep.models.prompts import (
    PROMPT_FILES,
    PromptError,
    compute_hashes,
    hash_problems,
    header_prompt_id,
    load_hashes,
    load_prompt,
    prompt_hash,
    verify_directory,
)

pytestmark = pytest.mark.unit


def write(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def test_header_parsed(tmp_path: Path) -> None:
    path = write(tmp_path, "planner.md", "<!-- prompt: platform.planner@2 -->\nPlan the work.\n")
    prompt = load_prompt(path)
    assert (prompt.id, prompt.version) == ("platform.planner", "2")
    assert prompt.text.startswith("<!-- prompt: platform.planner@2 -->\n")  # the header stays the first line
    assert header_prompt_id(prompt.text) == "platform.planner"


@pytest.mark.parametrize(
    "text",
    [
        "Plan the work.\n",
        "\n<!-- prompt: platform.planner@2 -->\nPlan.\n",  # not on the first line
        "<!-- prompt: platform.planner -->\nPlan.\n",  # no version
        "<!-- prompt: platform.planner@two -->\nPlan.\n",
        "<!-- prompt: @2 -->\nPlan.\n",
        "<!-- prompts: platform.planner@2 -->\nPlan.\n",
        "",
    ],
)
def test_missing_header_rejected(tmp_path: Path, text: str) -> None:
    with pytest.raises(PromptError, match="first line"):
        load_prompt(write(tmp_path, "bad.md", text))
    assert header_prompt_id(text) is None


def test_changed_text_without_version_bump_fails(tmp_path: Path) -> None:
    path = write(tmp_path, "planner.md", "<!-- prompt: platform.planner@2 -->\nPlan the work.\n")
    hashes = tmp_path / "PROMPT_HASHES.json"
    hashes.write_text(json.dumps({"platform.planner@2": prompt_hash(load_prompt(path))}), encoding="utf-8")
    assert verify_directory(tmp_path, hashes) == []

    path.write_text("<!-- prompt: platform.planner@2 -->\nPlan the work, carefully.\n", encoding="utf-8")
    problems = verify_directory(tmp_path, hashes)
    assert len(problems) == 1
    assert "platform.planner@2" in problems[0] and "bump the version" in problems[0]

    # Bumping the version without registering it fails too: a hash is never invented on the way.
    path.write_text("<!-- prompt: platform.planner@3 -->\nPlan the work, carefully.\n", encoding="utf-8")
    problems = verify_directory(tmp_path, hashes)
    assert any("platform.planner@3: not in PROMPT_HASHES.json" in p for p in problems)
    assert any("platform.planner@2: in PROMPT_HASHES.json, in no file" in p for p in problems)

    hashes.write_text(json.dumps(compute_hashes(tmp_path)), encoding="utf-8")
    assert verify_directory(tmp_path, hashes) == []


def test_two_files_with_one_id_and_version_are_a_problem(tmp_path: Path) -> None:
    text = "<!-- prompt: platform.a@1 -->\nBody.\n"
    first, second = (load_prompt(write(tmp_path, name, text)) for name in ("a.md", "b.md"))
    problems = hash_problems([first, second], {"platform.a@1": prompt_hash(first)})
    assert problems == ["platform.a@1: two files carry this id and version"]


def test_the_platforms_own_prompt_files_match_their_hashes() -> None:
    assert verify_directory() == []
    assert PROMPT_FILES.is_dir()
    assert set(load_hashes()) == set(compute_hashes())
