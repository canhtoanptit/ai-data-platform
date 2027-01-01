"""Prompts are files (05 §12.3): the first line names the prompt and its version, and a stored hash per
`id@version` makes a change of wording without a new version a failing test rather than a silent edit.

    <!-- prompt: platform.planner@2 -->

The header is also how the mock model server tells prompts apart (05 §12.4), so it stays the very first
line of the text a model is sent.
"""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from aep.common.types import ContractModel

PROMPT_FILES = Path(__file__).parent / "prompt_files"
HASHES_FILE = PROMPT_FILES / "PROMPT_HASHES.json"
PROMPT_SUFFIX = ".md"

_ID = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
_HEADER = re.compile(rf"<!--\s*prompt:\s*(?P<id>{_ID})@(?P<version>[0-9]+)\s*-->")


class PromptError(ValueError):
    """A prompt file that cannot be used. The message names the file or the prompt, never its text."""


class Prompt(ContractModel):
    id: str
    version: str
    text: str  # the whole file, header included


def _parse_header(text: str, *, where: str) -> tuple[str, str]:
    first = text.split("\n", 1)[0]
    match = _HEADER.fullmatch(first.strip())
    if match is None:
        raise PromptError(f"{where}: the first line must be '<!-- prompt: <id>@<version> -->'")
    return match["id"], match["version"]


def header_prompt_id(text: str) -> str | None:
    """The prompt id in the header comment on the first line of `text`, or None. The mock server reads it
    from a system message; a message that carries no header simply has no id."""
    match = _HEADER.fullmatch(text.split("\n", 1)[0].strip())
    return None if match is None else match["id"]


def load_prompt(path: Path) -> Prompt:
    text = path.read_text(encoding="utf-8")
    prompt_id, version = _parse_header(text, where=path.name)
    return Prompt(id=prompt_id, version=version, text=text)


def prompt_hash(prompt: Prompt) -> str:
    return hashlib.sha256(prompt.text.encode("utf-8")).hexdigest()


def load_hashes(path: Path = HASHES_FILE) -> dict[str, str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw.items()
    ):
        raise PromptError(f"{path.name}: expected an object of 'id@version' to hash")
    return dict(raw)


def prompt_files(directory: Path = PROMPT_FILES) -> list[Path]:
    return sorted(directory.glob(f"**/*{PROMPT_SUFFIX}"))


def hash_problems(prompts: Iterable[Prompt], hashes: Mapping[str, str]) -> list[str]:
    """What is wrong between the prompts and their registered hashes: a text changed without a version bump,
    a prompt nobody registered, a registered one that no file has any more. Empty when all is in order."""
    problems: list[str] = []
    seen: set[str] = set()
    for prompt in prompts:
        key = f"{prompt.id}@{prompt.version}"
        if key in seen:
            problems.append(f"{key}: two files carry this id and version")
        seen.add(key)
        stored = hashes.get(key)
        if stored is None:
            problems.append(f"{key}: not in PROMPT_HASHES.json")
        elif stored != prompt_hash(prompt):
            problems.append(f"{key}: the text changed; bump the version and register the new hash")
    problems.extend(f"{key}: in PROMPT_HASHES.json, in no file" for key in sorted(set(hashes) - seen))
    return problems


def verify_directory(directory: Path = PROMPT_FILES, hashes_path: Path = HASHES_FILE) -> list[str]:
    """`hash_problems` for every prompt file under `directory` — what the unit test and CI run."""
    return hash_problems((load_prompt(p) for p in prompt_files(directory)), load_hashes(hashes_path))


def compute_hashes(directory: Path = PROMPT_FILES) -> dict[str, str]:
    """The content of PROMPT_HASHES.json for the files as they are now: what the author of a new version
    pastes in."""
    return {f"{p.id}@{p.version}": prompt_hash(p) for p in map(load_prompt, prompt_files(directory))}
