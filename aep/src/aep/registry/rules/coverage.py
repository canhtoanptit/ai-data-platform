"""Coverage rules K1-K17 (08 §12). Severity `warning`: they never fail validation, a reviewer reads them
before a release may serve real users (08 §9)."""

import math
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

from aep.common.compound import compound_hint
from aep.common.patterns import PatternError, compile_pattern
from aep.common.stats import wilson
from aep.common.text import fold
from aep.registry.issues import Issue, warning
from aep.registry.loader import PackBundle
from aep.registry.manifests import CapabilitySpec
from aep.registry.rules.context import Entry, Rule, RuleEnv
from aep.registry.rules.contracts import KNOWLEDGE_JUDGE
from aep.registry.rules.contracts import STEP_REF as _STEP_REF
from aep.registry.rules.safety import model_members
from aep.registry.rules.safety import query_members as _query_members

Case = dict[str, Any]


def _cases(bundle: PackBundle, env: RuleEnv, *types: str) -> Iterator[tuple[Entry[Any], Case]]:
    for suite in env.ix.suites.values():
        if suite.spec.type in types:
            for case in bundle.datasets.get(suite.spec.dataset, []):
                yield suite, case


def _text(case: Case) -> str:
    for key in ("text", "question", "query"):
        if isinstance(case.get(key), str):
            return str(case[key])
    return ""


def _is_routable_intent(env: RuleEnv, intent: Entry[Any]) -> bool:
    if intent.spec.strategy == "plan":
        return True
    caps = [env.ix.caps[c] for c in intent.spec.capabilities if c in env.ix.caps]
    return not caps or any(c.spec.routable for c in caps)


def _routable_intents(env: RuleEnv) -> list[Entry[Any]]:
    return [i for i in env.ix.intents.values() if _is_routable_intent(env, i)]


def rule_K1(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A routable intent has at least 8 examples, and examples beside its patterns."""
    out = []
    for it in _routable_intents(env):
        s = it.spec
        if s.patterns and not s.examples:
            out.append(warning("K1", it.file, "/spec/examples", "the intent has patterns but no examples"))
        elif len(s.examples) < 8:
            out.append(
                warning(
                    "K1", it.file, "/spec/examples", f"{len(s.examples)} examples; at least 8 are expected"
                )
            )
    return out


def rule_K2(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A required entity has a clarifying prompt."""
    return [
        warning(
            "K2",
            it.file,
            f"/spec/entities/{n}/prompt",
            f"required entity {e.name!r} has no prompt to ask for it",
        )
        for it in env.ix.intents.values()
        for n, e in enumerate(it.spec.entities)
        if e.required and not (e.prompt and any(v.strip() for v in e.prompt.values()))
    ]


def _expects_none(suite_type: str, case: Case) -> bool:
    if suite_type == "intent":
        return case.get("expected_intent") in ("none", None)
    return not case.get("expected_parts") and case.get("expected_capability") in (None, "none")


def _case_capabilities(case: Case) -> set[str]:
    caps = {case["expected_capability"]} if isinstance(case.get("expected_capability"), str) else set()
    for part in case.get("expected_parts") or []:
        if isinstance(part, dict) and isinstance(part.get("expected_capability"), str):
            caps.add(part["expected_capability"])
    return caps


def rule_K3(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Routing and intent suites cover each routable intent, and what should be declined."""
    intents = _routable_intents(env)
    if not intents:
        return []
    cases = list(_cases(bundle, env, "routing", "intent"))
    out = []
    for it in intents:
        n = sum(
            1
            for suite, c in cases
            if c.get("expected_intent") == it.id or _case_capabilities(c) & set(it.spec.capabilities)
        )
        if n < 10:
            out.append(
                warning(
                    "K3", it.file, "/spec", f"{n} routing/intent cases for {it.id}; at least 10 are expected"
                )
            )
    none = sum(1 for suite, c in cases if _expects_none(suite.spec.type, c))
    if none < 10:
        out.append(
            warning("K3", env.ix.pack_file, "", f"{none} cases expecting no intent; at least 10 are expected")
        )
    return out


def rule_K4(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Test cases are not copies of the examples, and no example belongs to two intents."""
    ix, out = env.ix, []
    examples: dict[str, list[tuple[str, str]]] = {}
    for it in ix.intents.values():
        for ex in it.spec.examples:
            examples.setdefault(fold(ex), []).append((it.id, it.file))
    for owners in examples.values():
        if len({o[0] for o in owners}) > 1:
            out.append(
                warning(
                    "K4",
                    owners[1][1],
                    "/spec/examples",
                    f"an example is shared by {sorted({o[0] for o in owners})}",
                )
            )
    for suite, case in _cases(bundle, env, "routing", "intent", "planner"):
        if fold(_text(case)) in examples and _text(case):
            out.append(
                warning(
                    "K4",
                    suite.file,
                    "/spec/dataset",
                    f"a dataset case repeats an example of {examples[fold(_text(case))][0][0]}",
                )
            )
    for a in ix.intents.values():
        for b in ix.intents.values():
            if a.id == b.id:
                continue
            for p in b.spec.patterns:
                try:
                    rx = compile_pattern(p)
                except PatternError:
                    continue  # SF11 reports it
                for ex in a.spec.examples:
                    if rx.search(fold(ex)):
                        out.append(
                            warning(
                                "K4",
                                a.file,
                                "/spec/examples",
                                f"an example of {a.id} matches a pattern of {b.id}",
                            )
                        )
                        break
    return out


def _verified_members(bundle: PackBundle, model_id: str) -> set[str]:
    used: set[str] = set()
    for q in bundle.verified_queries.get(model_id, []):
        used.update(m.split(".", 1)[-1] for m in _query_members(q.query))
    return used


def rule_K5(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A semantic model has verified queries, and each member appears in at least one."""
    out = []
    for model in env.ix.models.values():
        queries = bundle.verified_queries.get(model.id, [])
        if len(queries) < 5:
            out.append(
                warning(
                    "K5",
                    model.file,
                    "/spec/verifiedQueries",
                    f"{len(queries)} verified queries; at least 5 are expected",
                )
            )
        used = _verified_members(bundle, model.id)
        for name in model_members(model):
            if name not in used:
                out.append(
                    warning("K5", model.file, "/spec", f"member {name!r} is used by no verified query")
                )
    return out


def _model_suite_cases(bundle: PackBundle, env: RuleEnv, model_id: str) -> list[Case]:
    return [
        c
        for suite, c in _cases(bundle, env, "semantic_query")
        if suite.spec.target and suite.spec.target.semantic_model == model_id
    ]


def rule_K6(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A semantic model's suites are big enough, include declines, and use more than one user."""
    out = []
    for model in env.ix.models.values():
        cases = _model_suite_cases(bundle, env, model.id)
        if len(cases) < 30:
            out.append(
                warning(
                    "K6",
                    model.file,
                    "/spec",
                    f"{len(cases)} semantic_query cases for {model.id}; at least 30 are expected",
                )
            )
        declines = sum(1 for c in cases if c.get("expected_outcome") == "cannot_answer")
        if declines < 5:
            out.append(
                warning(
                    "K6",
                    model.file,
                    "/spec",
                    f"{declines} cases expecting cannot_answer; at least 5 are expected",
                )
            )
        if len({c.get("as_user") for c in cases}) <= 1:
            out.append(warning("K6", model.file, "/spec", "the cases are for only one user"))
    return out


def rule_K7(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A test question is not a verified question: that measures recall of an example."""
    out = []
    for model in env.ix.models.values():
        known = {fold(q) for v in bundle.verified_queries.get(model.id, []) for q in v.questions}
        for c in _model_suite_cases(bundle, env, model.id):
            if isinstance(c.get("question"), str) and fold(c["question"]) in known:
                out.append(
                    warning("K7", model.file, "/spec", f"case {c['question']!r} repeats a verified question")
                )
    return out


def rule_K8(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Each retrieval capability has enough cases to calibrate the gate and to notice a wrong answer."""
    ix, out = env.ix, []
    for cap in ix.caps.values():
        if cap.spec.execution_type != "retrieval":
            continue

        def mine(kind: str, cap_id: str = cap.id) -> list[Case]:
            return [
                c
                for s, c in _cases(bundle, env, kind)
                if s.spec.target and s.spec.target.capability == cap_id
            ]

        retrieval, grounding = mine("retrieval"), mine("grounding")
        f = cap.file
        if len(retrieval) < 20:
            out.append(
                warning(
                    "K8",
                    f,
                    "/spec",
                    f"{len(retrieval)} retrieval cases for {cap.id}; at least 20 are expected",
                )
            )
        if len(grounding) < 12:
            out.append(
                warning(
                    "K8",
                    f,
                    "/spec",
                    f"{len(grounding)} grounding cases for {cap.id}; at least 12 are expected",
                )
            )
        if sum(1 for c in grounding if c.get("expected_outcome") == "insufficient") < 3:
            out.append(
                warning("K8", f, "/spec", f"fewer than 3 grounding cases expecting insufficient for {cap.id}")
            )
        if len({c.get("as_user") for c in [*retrieval, *grounding]}) <= 1:
            out.append(warning("K8", f, "/spec", f"the cases for {cap.id} are for only one user"))
    return out


def rule_K9(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """An approved answer that expires soon (or has expired) is a stale answer waiting to happen."""
    out, horizon = [], env.today + timedelta(days=30)
    for src in env.ix.sources.values():
        for doc in bundle.knowledge_documents.get(src.id, []):
            if doc.kind != "approved_answer":
                continue
            if doc.valid_until is None:
                out.append(
                    warning("K9", doc.path, "", "an approved answer without validUntil does not ingest")
                )
            elif doc.valid_until <= horizon:
                out.append(
                    warning(
                        "K9",
                        doc.path,
                        "",
                        f"the approved answer is valid until {doc.valid_until}, within 30 days or past",
                    )
                )
    return out


def rule_K10(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A pack with several intents tests splitting a request, and not splitting one that only looks double."""
    if len(_routable_intents(env)) < 2:
        return []
    compound = look_alike = 0
    for _, c in _cases(bundle, env, "routing"):
        if c.get("expected_parts"):
            compound += 1
        elif _text(c) and compound_hint(fold(_text(c))):
            look_alike += 1
    out = []
    if compound < 5:
        out.append(
            warning(
                "K10", env.ix.pack_file, "", f"{compound} compound routing cases; at least 5 are expected"
            )
        )
    if look_alike < 5:
        out.append(
            warning(
                "K10",
                env.ix.pack_file,
                "",
                f"{look_alike} single-request cases that trip the compound hint; at least 5 are expected",
            )
        )
    return out


def rule_K11(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A plan intent has an example, enough planner cases, and no agent that proposes."""
    ix, out = env.ix, []
    plan_intents = [i for i in ix.intents.values() if i.spec.strategy == "plan"]
    planner = [c for _, c in _cases(bundle, env, "planner")]
    for it in plan_intents:
        f = it.file
        if not it.spec.plan_examples:
            out.append(warning("K11", f, "/spec/planExamples", f"{it.id} has no plan example"))
        caps = set(it.spec.capabilities)
        mine = []
        for c in planner:
            expected = c.get("expected")
            used = set(expected.get("capabilities", [])) if isinstance(expected, dict) else None
            if used is not None and used <= caps and used:
                mine.append(c)
            elif used is None and len(plan_intents) == 1:
                mine.append(c)
        if len(mine) < 10:
            out.append(
                warning("K11", f, "/spec", f"{len(mine)} planner cases for {it.id}; at least 10 are expected")
            )
        if sum(1 for c in mine if c.get("expected_outcome") == "not_possible") < 2:
            out.append(
                warning("K11", f, "/spec", f"fewer than 2 planner cases expecting not_possible for {it.id}")
            )
        for cid in it.spec.capabilities:
            cap = ix.caps.get(cid)
            ref = cap.spec.implementation.agent_ref if cap else None
            agent = ix.agents.get(ref.split("@")[0]) if ref else None
            if agent is not None and agent.spec.may_propose:
                out.append(
                    warning(
                        "K11",
                        f,
                        "/spec/capabilities",
                        f"{cid} is an agent that proposes actions; proposals are dropped inside a plan",
                    )
                )
    return out


def rule_K12(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """What a person confirms or approves is shown to them, and an unanswered write can be settled."""
    ix, out = env.ix, []
    uses = ix.workflow_cap_uses()
    for cap in ix.caps.values():
        r, f = cap.spec.risk, cap.file
        if r.side_effect and not cap.spec.approval.summary_template:
            out.append(
                warning(
                    "K12",
                    f,
                    "/spec/approval/summaryTemplate",
                    "clause 1: a write without approval.summaryTemplate shows the approver only its title",
                )
            )
        if r.tier == "R3" and uses.get(cap.id):
            if not cap.spec.approval.acknowledgements:
                out.append(
                    warning(
                        "K12",
                        f,
                        "/spec/approval/acknowledgements",
                        "clause 2: a tier R3 capability used by a workflow has no acknowledgements",
                    )
                )
            for wf, i in uses.get(cap.id, []):
                if not wf.spec.steps[i].approval_evidence:
                    out.append(
                        warning(
                            "K12",
                            wf.file,
                            f"/spec/steps/{i}/approvalEvidence",
                            f"clause 2: a tier R3 step ({cap.id}) declares no approvalEvidence",
                        )
                    )
        if r.side_effect and r.tier == "R2" and not r.idempotent and cap.spec.reconcile is None:
            out.append(
                warning(
                    "K12",
                    f,
                    "/spec/risk",
                    "clause 3: a tier R2 write that is neither idempotent nor reconcilable needs a person",
                )
            )
        tool = ix.tool_of(cap)
        retry = cap.spec.limits.retry_policy == "none" or (
            tool is not None and tool.spec.retry_policy == "none"
        )
        if r.side_effect and r.idempotent and retry:
            out.append(
                warning(
                    "K12",
                    f,
                    "/spec/limits/retryPolicy",
                    "clause 4: an idempotent write with retryPolicy none cannot be settled by replay",
                )
            )
    return out


def _untrusted_reader(env: RuleEnv, spec: CapabilitySpec) -> bool:
    """A capability that can return untrusted content: a retrieval over a source that is not trusted or not
    loaded from the pack's own files, a tool with `outputTrust: untrusted`, any MCP tool — its sources and
    tool this pack's or a dependency's as registered."""
    ix = env.ix
    if spec.execution_type == "retrieval":
        for sid in spec.implementation.knowledge_sources or []:
            src = ix.source_spec(sid)
            if src is None or not (src.trusted and src.loader.type == "local_files"):
                return True
        return False
    if spec.execution_type != "tool":
        return False
    tool = ix.tool_spec(spec.implementation.tool_ref)
    return tool is not None and (tool.output_trust == "untrusted" or tool.implementation.type == "mcp")


def rule_K13(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """An agent that can read untrusted content and call outside does only the first, then is refused."""
    ix, out = env.ix, []
    for agent in ix.agents.values():
        ids = [*agent.spec.allowed_capabilities, *(c.capability for c in agent.spec.context)]
        specs = [found[0] for c in dict.fromkeys(ids) if (found := ix.callee(c)) is not None]
        if any(_untrusted_reader(env, s) for s in specs) and any(
            s.risk.external_communication for s in specs
        ):
            out.append(
                warning(
                    "K13",
                    agent.file,
                    "/spec/allowedCapabilities",
                    "reads untrusted content and calls outside; the outside calls are refused after a read",
                )
            )
    return out


def rule_K14(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A write that acts on a bounded step's output is allowed, and is read by a reviewer."""
    ix, out = env.ix, []
    for wf in ix.workflows.values():
        by_id = {s.id: s for s in wf.spec.steps}
        for n, step in enumerate(wf.spec.steps):
            cap = ix.caps.get(step.capability)
            if cap is None or not cap.spec.risk.side_effect:
                continue
            for ref in _strings(step.input):
                m = _STEP_REF.match(ref)
                src = by_id.get(m.group(1)) if m else None
                src_cap = ix.caps.get(src.capability) if src else None
                if src is not None and src_cap is not None and src_cap.spec.risk.bounded_output:
                    out.append(
                        warning(
                            "K14",
                            wf.file,
                            f"/spec/steps/{n}/input",
                            f"step {step.id!r} writes using the bounded output of step {src.id!r}",
                        )
                    )
    return out


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _percent(lo: float, hi: float) -> str:
    return f"{round(lo * 100)} % \N{EN DASH} {round(hi * 100)} %"


def rule_K15(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A share gate over fewer than 30 cases cannot carry what its threshold claims."""
    out = []
    for suite in env.ix.suites.values():
        n = len(bundle.datasets.get(suite.spec.dataset, []))
        for i, gate in enumerate(suite.spec.gates):
            if (
                gate.op not in (">=", "<=")
                or not 0 < gate.threshold < 1
                or n >= 30
                or gate.min_cases is not None
            ):
                continue
            if n == 0:
                lo, hi = wilson(0, 0)
            else:
                k = (
                    math.ceil(gate.threshold * n - 1e-9)
                    if gate.op == ">="
                    else math.floor(gate.threshold * n + 1e-9)
                )
                lo, hi = wilson(k, n)
            out.append(
                warning(
                    "K15",
                    suite.file,
                    f"/spec/gates/{i}",
                    f"{gate.metric} {gate.op} {gate.threshold} over {n} cases: the weakest passing result is "
                    f"{_percent(lo, hi)} (95 % interval); add cases or minCases",
                )
            )
    return out


def _can_execute_a_tool(env: RuleEnv, cap: Entry[Any]) -> bool:
    t = cap.spec.execution_type
    if t in ("tool", "workflow"):
        return True
    if t != "agent":
        return False
    ref = cap.spec.implementation.agent_ref
    agent = env.ix.agents.get(ref.split("@")[0]) if ref else None
    return agent is not None and any(
        c in env.ix.caps and env.ix.caps[c].spec.execution_type == "tool"
        for c in agent.spec.allowed_capabilities
    )


def rule_K16(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Someone has said what good is for each model-composed answer, who answers for it, who reviews."""
    ix, out = env.ix, []
    composed = [c for c in ix.routable_caps() if c.spec.execution_type in ("agent", "retrieval")]
    spec = ix.pack_spec
    quality = spec.quality if spec else None
    objectives = {o.capability for o in quality.objectives} if quality else set()
    for cap in composed:
        if cap.id not in objectives:
            out.append(
                warning(
                    "K16",
                    cap.file,
                    "/spec",
                    f"clause 1: {cap.id} composes answers with a model and has no quality.objectives entry",
                )
            )
    if composed and not (quality and quality.owner):
        out.append(
            warning(
                "K16",
                ix.pack_file,
                "/spec/quality/owner",
                "clause 2: the pack has capabilities that compose answers and no quality.owner",
            )
        )
    if not (quality and quality.review_permission):
        for obj in quality.objectives if quality else []:
            target = ix.caps.get(obj.capability)
            if target is not None and _can_execute_a_tool(env, target):
                out.append(
                    warning(
                        "K16",
                        ix.pack_file,
                        "/spec/quality/reviewPermission",
                        f"clause 3: {target.id} executes a tool and the pack has no reviewPermission",
                    )
                )
    return out


def rule_K17(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A judge has enough labelled test lines, and the knowledge judge has been compared with a person."""
    ix, out = env.ix, []
    for ev in ix.evaluators.values():
        lines = bundle.evaluator_datasets.get(ev.id)
        if lines is None:
            continue
        for label in ("pass", "fail"):
            n = sum(1 for c in lines if c.get("split") == "test" and c.get("label") == label)
            if n < 30:
                out.append(
                    warning(
                        "K17",
                        ev.file,
                        "/spec/validation/dataset",
                        f"{n} test lines labelled {label}; at least 30 of each are expected",
                    )
                )
                break
    judged = {e.spec.target.capability for e in ix.evaluators.values() if e.spec.prompt == KNOWLEDGE_JUDGE}
    for cap in ix.caps.values():
        if (
            cap.spec.execution_type == "retrieval"
            and cap.spec.implementation.verify == "quotes_and_judge"
            and cap.id not in judged
        ):
            out.append(
                warning(
                    "K17",
                    cap.file,
                    "/spec/implementation/verify",
                    f"{cap.id} uses the judge and no evaluator measures it on this pack's documents",
                )
            )
    return out


def rule_K18(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """`response.numericGrounding: true` with nothing to check: the capability is not an agent's, or it
    answers by `passthrough` and its output has no top-level string `answer` (08 §4.2) — the setting is then
    silently without effect."""
    ix, out = env.ix, list[Issue]()
    for cap in ix.caps.values():
        response = cap.spec.response
        if not response.numeric_grounding:
            continue
        if cap.spec.execution_type != "agent":
            reason = f"it checks an agent's answer, and {cap.id} is a {cap.spec.execution_type}"
        elif response.mode == "passthrough" and not _has_answer(ix.cap_schemas(cap)[1]):
            reason = (
                "a passthrough answer is checked in its top-level string `answer`, which the output lacks"
            )
        else:
            continue
        out.append(
            warning(
                "K18",
                cap.file,
                "/spec/response/numericGrounding",
                f"numericGrounding has no effect: {reason}",
            )
        )
    return out


def _has_answer(schema: Any) -> bool:
    properties = schema.get("properties") if isinstance(schema, dict) else None
    answer = properties.get("answer") if isinstance(properties, dict) else None
    return isinstance(answer, dict) and answer.get("type") == "string"


RULES: list[Rule] = [(f"K{i}", globals()[f"rule_K{i}"]) for i in range(1, 19)]
