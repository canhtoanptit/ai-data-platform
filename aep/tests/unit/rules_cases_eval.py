"""Failing mutations for the quality rules: C14 (evaluators) and C15 (the quality block)."""

from collections.abc import Callable
from typing import Any

from tests.unit.rules_support import (
    DELETE,
    KNOW_POL,
    MIN_CAP,
    MIN_ROUTING,
    Case,
    call,
    case,
    edit,
    write,
    write_yaml,
)

EV = "evaluations/evaluators/judge-unsupported-statement.yaml"
DS = "evaluations/datasets/judge.unsupported-statement.jsonl"
PROMPT = "prompts/judge.md"
EVID = "sample.judge.unsupported_statement"
POLICIES_CAP = "capabilities/kb-policies-search.yaml"


def _line(n: int, fn: Callable[[dict[str, Any]], None]):  # type: ignore[no-untyped-def]
    return call(DS, lambda rows: fn(rows[n]))


def _gate(metric: str) -> dict[str, Any]:
    return {"metric": metric, "op": ">=", "threshold": 0.9, "minCases": 10}


def _suite(sid: str, kind: str, metric: str) -> dict[str, Any]:
    return {
        "apiVersion": "aep.platform/v1",
        "kind": "EvaluationSuite",
        "metadata": {
            "id": sid,
            "version": "1.0.0",
            "owner": "platform-samples",
            "title": sid,
            "description": sid,
        },
        "spec": {
            "type": kind,
            "dataset": "evaluations/datasets/answers.jsonl",
            "modes": ["mock"],
            "gates": [_gate(metric)],
            "target": {"capability": "weather.current.read"},
        },
    }


ANSWERS = "".join(
    f'{{"id": "a{n}", "question": "q{n}", "as_user": "alice", "expected_facts": ["f"], "must_cite": ["d"]}}\n'
    for n in range(12)
)


E2E = "".join(
    f'{{"id": "e{n}", "turns": [{{"text": "hello"}}], "assertions": {{"status": "completed"}}}}\n'
    for n in range(12)
)


def _second_evaluator() -> dict[str, Any]:
    return {
        "apiVersion": "aep.platform/v1",
        "kind": "Evaluator",
        "metadata": {
            "id": "sample.judge.second",
            "version": "1.0.0",
            "owner": "platform-samples",
            "title": "Second",
            "description": "On the platform prompt.",
        },
        "spec": {
            "target": {"capability": "weather.current.read"},
            "failureMode": "unsupported_statement",
            "prompt": "platform.knowledge.judge@1",
            "profile": "fast-classifier",
            "shows": ["question", "answer", "evidence"],
            "validation": {"dataset": DS, "minTpr": 0.8, "minTnr": 0.8},
        },
    }


def _fm(n: int, i: str | None = None, desc: str = "x" * 30) -> dict[str, str]:
    return {"id": i or f"mode_{chr(97 + n)}", "title": f"Mode {n}", "description": desc}


Q = "spec.quality"
REVIEW_PERM = {"id": "kb.quality.review", "description": "Review answers that used a tool", "sensitive": True}

CASES: list[Case] = [
    # C14 -----------------------------------------------------------------------------------------
    case("target-not-routable", "C14", "valid_evaluator", edit(MIN_CAP, **{"spec.routable": False})),
    case(
        "target-does-not-exist",
        "C14",
        "valid_evaluator",
        edit(EV, **{"spec.target.capability": "weather.nothing.read"}),
        also=("R1",),
    ),
    case("failure-mode-other", "C14", "valid_evaluator", edit(EV, **{"spec.failureMode": "other"})),
    case(
        "failure-mode-not-in-the-pack-list",
        "C14",
        "valid_evaluator",
        edit(EV, **{"spec.failureMode": "wrong_explanation"}),
    ),
    case(
        "prompt-file-missing",
        "C14",
        "valid_evaluator",
        edit(EV, **{"spec.prompt": "prompts/gone.md"}),
        also=("V3",),
    ),
    case(
        "prompt-without-header",
        "C14",
        "valid_evaluator",
        write(PROMPT, "Does the answer say more than its evidence?\n"),
    ),
    case(
        "prompt-header-names-another-evaluator",
        "C14",
        "valid_evaluator",
        write(PROMPT, "<!-- prompt: sample.judge.other@1.0.0 -->\nx\n"),
    ),
    case(
        "prompt-header-names-another-version",
        "C14",
        "valid_evaluator",
        write(PROMPT, f"<!-- prompt: {EVID}@2.0.0 -->\nx\n"),
    ),
    case(
        "platform-prompt-without-version",
        "C14",
        "valid_evaluator",
        edit(EV, **{"spec.prompt": "platform.unknown"}),
    ),
    case(
        "knowledge-judge-on-judge-default",
        "C14",
        "valid_evaluator",
        edit(EV, **{"spec.prompt": "platform.knowledge.judge@1", "spec.online": DELETE}),
    ),
    case("embedding-profile", "C14", "valid_evaluator", edit(EV, **{"spec.profile": "embedding-default"})),
    case(
        "vision-profile",
        "C14",
        "valid_evaluator",
        edit(EV, **{"spec.profile": "vision-document-understanding"}),
    ),
    case("shows-only-the-question", "C14", "valid_evaluator", edit(EV, **{"spec.shows": ["question"]})),
    case("line-without-an-answer", "C14", "valid_evaluator", _line(0, lambda r: r["shown"].pop("answer"))),
    case("line-without-a-split", "C14", "valid_evaluator", _line(0, lambda r: r.pop("split"))),
    case("line-without-a-label", "C14", "valid_evaluator", _line(0, lambda r: r.pop("label"))),
    case("two-lines-with-one-id", "C14", "valid_evaluator", _line(1, lambda r: r.update(id="t-pass-01"))),
    case(
        "dataset-missing",
        "C14",
        "valid_evaluator",
        edit(EV, **{"spec.validation.dataset": "evaluations/datasets/gone.jsonl"}),
        also=("V3",),
    ),
    case("min-tpr-too-low", "C14", "valid_evaluator", edit(EV, **{"spec.validation.minTpr": 0.4})),
    case("min-tnr-above-one", "C14", "valid_evaluator", edit(EV, **{"spec.validation.minTnr": 1.2})),
    case("sample-rate-above-one", "C14", "valid_evaluator", edit(EV, **{"spec.online.sampleRate": 1.5})),
    case(
        "knowledge-judge-with-an-online-block",
        "C14",
        "valid_evaluator",
        edit(
            EV,
            **{
                "spec.prompt": "platform.knowledge.judge@1",
                "spec.profile": "fast-classifier",
                "spec.online.sampleRate": 0.1,
            },
        ),
    ),
    case(
        "gate-in-a-routing-suite",
        "C14",
        "valid_evaluator",
        call(MIN_ROUTING, lambda d: d["spec"]["gates"].append(_gate(f"evaluator:{EVID}"))),
    ),
    case(
        "gate-names-the-platform-evaluator",
        "C14",
        "valid_evaluator",
        write_yaml(
            "evaluations/grounding.yaml",
            _suite("sample.grounding", "grounding", "evaluator:platform.groundedness"),
        ),
        write("evaluations/datasets/answers.jsonl", ANSWERS),
    ),
    case(
        "gate-names-an-evaluator-on-the-platform-prompt",
        "C14",
        "valid_evaluator",
        write_yaml(
            "evaluations/grounding.yaml",
            _suite("sample.grounding", "grounding", "evaluator:sample.judge.second"),
        ),
        write("evaluations/datasets/answers.jsonl", ANSWERS),
        write_yaml("evaluations/evaluators/second.yaml", _second_evaluator()),
    ),
    case(
        "gate-names-no-evaluator",
        "C14",
        "valid_evaluator",
        write_yaml("evaluations/grounding.yaml", _suite("sample.grounding", "grounding", "evaluator:nobody")),
        write("evaluations/datasets/answers.jsonl", ANSWERS),
    ),
    # C15 -----------------------------------------------------------------------------------------
    case(
        "twenty-one-failure-modes",
        "C15",
        "valid_knowledge",
        edit("pack.yaml", **{f"{Q}.failureModes": [_fm(n) for n in range(21)]}),
    ),
    case(
        "two-modes-with-one-id",
        "C15",
        "valid_knowledge",
        edit("pack.yaml", **{f"{Q}.failureModes": [_fm(0, "same"), _fm(1, "same")]}),
    ),
    case(
        "id-with-capitals-and-a-hyphen",
        "C15",
        "valid_knowledge",
        edit("pack.yaml", **{f"{Q}.failureModes": [_fm(0, "Wrong-Figure")]}),
    ),
    case("id-other", "C15", "valid_knowledge", edit("pack.yaml", **{f"{Q}.failureModes": [_fm(0, "other")]})),
    case(
        "description-of-19",
        "C15",
        "valid_knowledge",
        edit("pack.yaml", **{f"{Q}.failureModes": [_fm(0, desc="x" * 19)]}),
    ),
    case(
        "description-of-301",
        "C15",
        "valid_knowledge",
        edit("pack.yaml", **{f"{Q}.failureModes": [_fm(0, desc="x" * 301)]}),
    ),
    case(
        "review-permission-undeclared",
        "C15",
        "valid_knowledge",
        edit("pack.yaml", **{f"{Q}.reviewPermission": "kb.quality.review"}),
    ),
    case(
        "review-permission-not-sensitive",
        "C15",
        "valid_knowledge",
        call("pack.yaml", lambda d: d["spec"]["permissions"].append({**REVIEW_PERM, "sensitive": False})),
        edit("pack.yaml", **{f"{Q}.reviewPermission": "kb.quality.review"}),
    ),
    case(
        "objective-on-a-capability-that-is-not-routable",
        "C15",
        "valid_knowledge",
        edit(POLICIES_CAP, **{"spec.routable": False}),
    ),
    case(
        "objective-on-a-missing-capability",
        "C15",
        "valid_knowledge",
        edit("pack.yaml", **{f"{Q}.objectives.0.capability": "kb.gone.search"}),
    ),
    case(
        "two-objectives-for-one-capability",
        "C15",
        "valid_knowledge",
        call(
            "pack.yaml",
            lambda d: d["spec"]["quality"]["objectives"].append(dict(d["spec"]["quality"]["objectives"][0])),
        ),
    ),
    case(
        "min-pass-share-zero",
        "C15",
        "valid_knowledge",
        edit("pack.yaml", **{f"{Q}.objectives.0.minPassShare": 0}),
    ),
    case(
        "min-pass-share-above-one",
        "C15",
        "valid_knowledge",
        edit("pack.yaml", **{f"{Q}.objectives.0.minPassShare": 1.2}),
    ),
]

PASSING: list[Case] = [
    case("the-fixture-itself", "C14", "valid_evaluator"),
    case(
        "platform-failure-list-applies-without-a-declared-one",
        "C14",
        "valid_evaluator",
        edit("pack.yaml", **{f"{Q}.failureModes": []}),
        edit(EV, **{"spec.failureMode": "should_have_declined"}),
    ),
    case(
        "knowledge-judge-on-fast-classifier-without-online",
        "C14",
        "valid_evaluator",
        edit(
            EV,
            **{
                "spec.prompt": "platform.knowledge.judge@1",
                "spec.profile": "fast-classifier",
                "spec.online": DELETE,
            },
        ),
    ),
    case(
        "own-prompt-on-fast-classifier",
        "C14",
        "valid_evaluator",
        edit(EV, **{"spec.profile": "fast-classifier"}),
    ),
    case(
        "gate-in-a-grounding-suite",
        "C14",
        "valid_evaluator",
        write_yaml(
            "evaluations/grounding.yaml", _suite("sample.grounding", "grounding", f"evaluator:{EVID}")
        ),
        write("evaluations/datasets/answers.jsonl", ANSWERS),
    ),
    case(
        "gate-in-an-e2e-suite",
        "C14",
        "valid_evaluator",
        write_yaml("evaluations/e2e.yaml", _suite("sample.e2e", "e2e", f"evaluator:{EVID}")),
        write("evaluations/datasets/answers.jsonl", E2E),
    ),
    case(
        "min-pass-share-of-one",
        "C15",
        "valid_knowledge",
        edit("pack.yaml", **{f"{Q}.objectives.0.minPassShare": 1}),
    ),
    case("review-permission-declared-sensitive", "C15", "valid_action"),
    case("no-failure-modes-at-all", "C15", "valid_knowledge", edit("pack.yaml", **{f"{Q}.failureModes": []})),
]

_ = KNOW_POL
