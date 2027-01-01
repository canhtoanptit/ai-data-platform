"""Writes the labelled dataset of the `valid_evaluator` fixture: deterministic, no randomness.

    python make_valid_evaluator_dataset.py [OUT]

OUT defaults to the dataset inside `valid_evaluator/`. Nobody edits the `.jsonl` by hand: a test runs this
script into a temporary file and compares it byte for byte with the committed one.
"""

import json
import sys
from pathlib import Path

DEFAULT_OUT = (
    Path(__file__).parent
    / "valid_evaluator"
    / "evaluations"
    / "datasets"
    / "judge.unsupported-statement.jsonl"
)


def lines() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []

    def row(prefix: str, split: str, label: str, n: int) -> None:
        supported = label == "pass"
        answer = (
            f"It is {20 + n} degrees in Hanoi."
            if supported
            else f"It is {20 + n} degrees in Hanoi and a typhoon is expected tomorrow."
        )
        rows.append(
            {
                "id": f"{prefix}{n:02d}" if split == "test" else f"{prefix}{n}",
                "split": split,
                "shown": {
                    "question": f"What is the weather in Hanoi (case {n})?",
                    "answer": answer,
                    "evidence": [f"Observation: {20 + n} degrees, cloudy, Hanoi."],
                },
                "label": label,
                "mock_result": label,
            }
        )

    for n in range(1, 36):
        row("t-pass-", "test", "pass", n)
    for n in range(1, 36):
        row("t-fail-", "test", "fail", n)
    for n in range(1, 6):
        row("d-pass-", "dev", "pass", n)
    for n in range(1, 6):
        row("d-fail-", "dev", "fail", n)
    return rows


def render() -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lines())


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(), encoding="utf-8")
