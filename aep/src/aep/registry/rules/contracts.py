"""Contract rules C1-C15 (08 §12): the manifests agree with each other and with their schemas."""

import re
from collections.abc import Iterator
from typing import Any

from jinja2 import TemplateError

from aep.registry.issues import Issue, error
from aep.registry.loader import PackBundle, normalise
from aep.registry.manifests import PLATFORM_FAILURE_MODES, PythonImpl, ToolSpec, WorkflowStep
from aep.registry.rules.context import Entry, Rule, RuleEnv
from aep.registry.rules.pycode import (
    ModuleSource,
    ToolSite,
    Unreadable,
    locate_tool,
    model_schema,
    parse_modules,
    signature_problem,
    split_entrypoint,
)
from aep.registry.rules.schemautil import (
    at_path,
    canonical,
    is_scalar_or_scalar_array,
    props,
    required,
    types_of,
)
from aep.registry.rules.templates import sandbox, template_sources
from aep.sdk.contract import compare_schemas

STEP_REF = re.compile(r"^\$\{steps\.([A-Za-z0-9_]+)\.output(?:\.(.+))?\}$")
_INPUT_REF = re.compile(r"^\$\{input(?:\.(.+))?\}$")
CHAT_PROFILES = frozenset({"fast-classifier", "general-reasoning", "high-accuracy-planner", "judge-default"})
PLATFORM_PROMPT_RE = re.compile(r"^platform\.[a-z][a-z0-9_.]*@\d+(\.\d+)*$")
KNOWLEDGE_JUDGE = "platform.knowledge.judge@1"


def _python_tools(env: RuleEnv) -> list[Entry[ToolSpec]]:
    return [t for t in env.ix.tools.values() if t.spec.implementation.type == "python"]


def _modules(bundle: PackBundle, env: RuleEnv) -> dict[str, ModuleSource]:
    """The pack's Python as syntax trees (parsed once per validation). Nothing is imported or run."""
    if "modules" not in env.cache:
        spec = env.ix.pack_spec
        env.cache["modules"] = parse_modules(bundle, spec.python_package if spec else None)[0]
    modules: dict[str, ModuleSource] = env.cache["modules"]
    return modules


def _site(bundle: PackBundle, env: RuleEnv, tool: Entry[ToolSpec]) -> tuple[ToolSite | None, list[Issue]]:
    """Where a python tool's entry point points, read from the source, and what is wrong with it (C1)."""
    path = "spec.implementation.entrypoint"
    impl = tool.spec.implementation
    assert isinstance(impl, PythonImpl)

    def fail(message: str) -> tuple[None, list[Issue]]:
        return None, [error("C1", tool.file, path, message)]

    pack = env.ix.pack_spec
    if pack is None or not pack.python_package:
        return fail("the tool is implemented in Python but the pack declares no pythonPackage")
    parts = split_entrypoint(impl.entrypoint)
    if parts is None:
        return fail(f"the entry point {impl.entrypoint!r} is not of the form module:function")
    module, function = parts
    if module.split(".")[0] != pack.python_package:
        return fail(
            f"the entry point's module {module!r} is not inside the pack's package {pack.python_package!r}"
        )
    site, problem = locate_tool(_modules(bundle, env), module, function)
    if problem is not None:
        return fail(problem)
    assert site is not None
    problem = signature_problem(site.function)
    if problem is not None:
        return fail(problem)
    for what, found, wanted in (("id", site.tool_id, tool.id), ("version", site.version, tool.version)):
        if found is None:
            return fail(f"@tool's {what} must be a string literal (it is read, not run)")
        if found != wanted:
            return fail(f"@tool says {what} {found!r} and the manifest says {wanted!r}")
    return site, []


def rule_C1(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Tool, `type: python`: the entry point is a function of the pack's own package, decorated with the SDK's
    `@tool`, whose id and version are the manifest's. Read from the source: validation never imports a pack's
    code (it takes files from a caller, before anyone has decided to trust them)."""
    return [i for tool in _python_tools(env) for i in _site(bundle, env, tool)[1]]


def rule_C2(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Tool, `type: python`: the input and output models say what the manifest's schemas say — the same
    properties, the same JSON types, the same required set. The models are read as source for the subset of
    Pydantic a tool uses (08 §11); a construct outside it is reported, never imported to find out."""
    out: list[Issue] = []
    modules = _modules(bundle, env)
    for tool in _python_tools(env):
        site, problems = _site(bundle, env, tool)
        if site is None or problems:
            continue  # C1 has said what is wrong; a second error about the same line would only confuse
        for which, key, declared in (
            ("input", "inputSchema", tool.spec.input_schema),
            ("output", "outputSchema", tool.spec.output_schema),
        ):
            if declared is None:
                out.append(error("C2", tool.file, f"spec.{key}", "a Python tool must declare its schema"))
                continue
            schema = env.ix.schema(declared)
            if schema is None:
                continue  # missing or invalid: V3 and V4 report it
            try:
                model = model_schema(modules, site, which)
            except Unreadable as exc:
                out.append(error("C2", tool.file, f"spec.{key}", f"the {which} model cannot be read: {exc}"))
                continue
            out += [
                error("C2", tool.file, f"spec.{key}", f"the {which} model and {declared} differ: {line}")
                for line in compare_schemas(model, schema)
            ]
    return out


def rule_C3(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Tool: `type: python` only in a pack whose granted tier is `trusted_in_process` (08 §10)."""
    if env.granted_tier == "trusted_in_process":
        return []
    return [
        error(
            "C3",
            tool.file,
            "spec.implementation.type",
            f"a Python tool runs inside the platform, so the pack must be granted trusted_in_process, "
            f"not {env.granted_tier}",
        )
        for tool in _python_tools(env)
    ]


def rule_C4(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Capability -> tool: every required tool input is satisfiable from the capability's input, and the
    tool's output provides what the capability's output requires."""
    ix, out = env.ix, []
    for cap in ix.caps.values():
        tool = ix.tool_of(cap)
        # The platform fixes these schemas; one the author writes would be believed and never enforced.
        fixed = cap.spec.execution_type == "retrieval" or (
            tool is not None and tool.spec.implementation.type == "semantic"
        )
        for key, value in (("inputSchema", cap.spec.input_schema), ("outputSchema", cap.spec.output_schema)):
            if fixed and value:
                kind = "a retrieval" if cap.spec.execution_type == "retrieval" else "a semantic-tool"
                out.append(
                    error(
                        "C4",
                        cap.file,
                        f"/spec/{key}",
                        f"{kind} capability declares no {key}: the platform fixes it",
                    )
                )
        if tool is None:
            continue
        t_in, t_out = ix.tool_schemas(tool)
        c_in, c_out = ix.cap_schemas(cap)
        if t_in is not None and c_in is not None:
            c_props = props(c_in)
            for name in required(t_in):
                if name not in c_props:
                    out.append(
                        error(
                            "C4",
                            cap.file,
                            "/spec/inputSchema",
                            f"tool requires input {name!r}, which the capability's input lacks",
                        )
                    )
                    continue
                if _types_clash(props(t_in)[name], c_props[name], t_in, c_in):
                    out.append(
                        error(
                            "C4",
                            cap.file,
                            "/spec/inputSchema",
                            f"input {name!r} has a different type in the tool",
                        )
                    )
        if t_out is not None and c_out is not None:
            t_props, t_req = props(t_out), set(required(t_out))
            for name in required(c_out):
                if name not in t_props or name not in t_req:
                    out.append(
                        error(
                            "C4",
                            cap.file,
                            "/spec/outputSchema",
                            f"capability output requires {name!r}, which the tool does not always return",
                        )
                    )
                elif _types_clash(t_props[name], props(c_out)[name], t_out, c_out):
                    out.append(
                        error(
                            "C4",
                            cap.file,
                            "/spec/outputSchema",
                            f"output {name!r} has a different type in the tool",
                        )
                    )
    return out


def _types_clash(a: Any, b: Any, root_a: Any, root_b: Any) -> bool:
    ta, tb = types_of(a, root_a), types_of(b, root_b)
    return bool(ta) and bool(tb) and ta != tb


def rule_C5(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Capability -> agent / workflow: the schemas are equal."""
    ix, out = env.ix, []
    for cap in ix.caps.values():
        impl = cap.spec.implementation
        target: Entry[Any] | None = None
        if impl.agent_ref:
            target = ix.agents.get(impl.agent_ref.split("@")[0])
        elif impl.workflow_ref:
            target = ix.workflows.get(impl.workflow_ref.split("@")[0])
        if target is None:
            continue
        for side, mine, theirs in (
            ("inputSchema", ix.schema(cap.spec.input_schema), ix.schema(target.spec.input_schema)),
            ("outputSchema", ix.schema(cap.spec.output_schema), ix.schema(target.spec.output_schema)),
        ):
            if canonical(mine) != canonical(theirs):
                out.append(error("C5", cap.file, f"/spec/{side}", f"{side} must equal that of {target.id}"))
    return out


# ----------------------------------------------------------------------------- C6


def _refs_in(value: Any, path: str) -> Iterator[tuple[str, str]]:
    """(json path, string) for every string in a JSON value that is, or tries to be, a reference."""
    if isinstance(value, str):
        if "${" in value:
            yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _refs_in(v, f"{path}/{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _refs_in(v, f"{path}/{i}")


def _ancestors(steps: list[WorkflowStep]) -> dict[str, set[str]]:
    direct = {s.id: set(s.depends_on) for s in steps}
    closure: dict[str, set[str]] = {}

    def visit(sid: str, seen: frozenset[str]) -> set[str]:
        if sid in closure:
            return closure[sid]
        acc: set[str] = set()
        for d in direct.get(sid, ()):
            if d in seen:
                continue
            acc.add(d)
            acc |= visit(d, seen | {sid})
        closure[sid] = acc
        return acc

    for sid in direct:
        visit(sid, frozenset())
    return closure


def _has_cycle(steps: list[WorkflowStep]) -> bool:
    direct = {s.id: [d for d in s.depends_on if d != s.id] for s in steps}
    selfdep = any(s.id in s.depends_on for s in steps)
    state: dict[str, int] = {}

    def dfs(n: str) -> bool:
        state[n] = 1
        for d in direct.get(n, ()):
            if state.get(d) == 1 or (d in direct and state.get(d) is None and dfs(d)):
                return True
        state[n] = 2
        return False

    return selfdep or any(state.get(n) is None and dfs(n) for n in direct)


def _check_ref(
    env: RuleEnv,
    wf: Entry[Any],
    ref: str,
    *,
    ancestors: set[str] | None,
    self_id: str | None,
    allow_any_step: bool = False,
) -> str | None:
    """Why a reference does not resolve, or None. `ancestors` is the set of steps the reference may name."""
    ix = env.ix
    m_in, m_step = _INPUT_REF.match(ref), STEP_REF.match(ref)
    if m_in:
        schema = ix.schema(wf.spec.input_schema)
        path = m_in.group(1)
        if schema is not None and path and at_path(schema, path) is None:
            return f"{ref}: the workflow's input schema has no {path!r}"
        return None
    if not m_step:
        return (
            f"{ref}: a reference is the whole string `${{input.<path>}}` or `${{steps.<id>.output.<path>}}`"
        )
    sid, path = m_step.group(1), m_step.group(2)
    step = next((s for s in wf.spec.steps if s.id == sid), None)
    if step is None:
        return f"{ref}: there is no step {sid!r}"
    if not allow_any_step and sid != self_id and sid not in (ancestors or set()):
        return f"{ref}: step {sid!r} is not one this step depends on"
    cap = ix.caps.get(step.capability)
    if cap is not None and path:
        _, out_schema = ix.cap_schemas(cap)
        if out_schema is not None and at_path(out_schema, path) is None:
            return f"{ref}: the output of {step.capability} has no {path!r}"
    return None


def rule_C6(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Workflow: unique step ids, none starting `undo_`; references resolve; the graph has no cycle."""
    out: list[Issue] = []
    for wf in env.ix.workflows.values():
        steps = wf.spec.steps
        ids = [s.id for s in steps]
        for n, sid in enumerate(ids):
            if ids.count(sid) > 1 and ids.index(sid) != n:
                out.append(error("C6", wf.file, f"/spec/steps/{n}/id", f"step id {sid!r} is used twice"))
            if sid.startswith("undo_"):
                out.append(
                    error(
                        "C6",
                        wf.file,
                        f"/spec/steps/{n}/id",
                        "step ids beginning undo_ are reserved for compensations",
                    )
                )
        for n, s in enumerate(steps):
            for d in s.depends_on:
                if d not in ids:
                    out.append(
                        error(
                            "C6",
                            wf.file,
                            f"/spec/steps/{n}/dependsOn",
                            f"depends on {d!r}, which is not a step",
                        )
                    )
        if _has_cycle(steps):
            out.append(error("C6", wf.file, "/spec/steps", "the step graph has a cycle"))
            continue
        anc = _ancestors(steps)
        for n, s in enumerate(steps):
            base = f"/spec/steps/{n}"
            jobs: list[tuple[str, str, set[str] | None, bool]] = []
            for p, ref in _refs_in(s.input, f"{base}/input"):
                jobs.append((p, ref, anc.get(s.id, set()), False))
            if s.when:
                jobs.append((f"{base}/when/ref", s.when.ref, anc.get(s.id, set()), False))
            if s.poll:
                jobs.append(
                    (f"{base}/poll/until/ref", s.poll.until.ref, anc.get(s.id, set()) | {s.id}, False)
                )
            if s.compensation:
                for p, ref in _refs_in(s.compensation.input, f"{base}/compensation/input"):
                    jobs.append((p, ref, anc.get(s.id, set()) | {s.id}, False))
            for p, ref, allowed, any_step in jobs:
                why = _check_ref(env, wf, ref, ancestors=allowed, self_id=None, allow_any_step=any_step)
                if why:
                    out.append(error("C6", wf.file, p, why))
        for p, ref in _refs_in(wf.spec.output, "/spec/output"):
            why = _check_ref(env, wf, ref, ancestors=None, self_id=None, allow_any_step=True)
            if why:
                out.append(error("C6", wf.file, p, why))
    return out


# ----------------------------------------------------------------------------- C7


def rule_C7(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Intent -> capability input: every entity maps to an input; every required input is covered; a `many`
    entity maps to an array. A plan intent maps nothing."""
    ix, out = env.ix, []
    for intent in ix.intents.values():
        spec = intent.spec
        if spec.strategy == "plan":
            for n, e in enumerate(spec.entities):
                if e.maps_to is not None:
                    out.append(
                        error(
                            "C7",
                            intent.file,
                            f"/spec/entities/{n}/mapsTo",
                            "mapsTo is not used by a plan intent",
                        )
                    )
            continue
        cap = ix.caps.get(spec.capabilities[0]) if spec.capabilities else None
        if cap is None:
            continue
        c_in, _ = ix.cap_schemas(cap)
        if c_in is None:
            continue
        c_props = props(c_in)
        covered = set(cap.spec.input_defaults) | {
            k for k, v in c_props.items() if isinstance(v, dict) and "default" in v
        }
        if cap.spec.execution_type == "retrieval":
            # 08 §4.1: `question` is filled from the user's message without the manifest saying so.
            covered.add("question")
        for n, e in enumerate(spec.entities):
            target = e.maps_to or e.name
            covered.add(target)
            if target not in c_props:
                out.append(
                    error(
                        "C7",
                        intent.file,
                        f"/spec/entities/{n}/mapsTo",
                        f"{target!r} is not an input of {cap.id}",
                    )
                )
            elif e.many and "array" not in types_of(c_props[target], c_in):
                out.append(
                    error(
                        "C7",
                        intent.file,
                        f"/spec/entities/{n}",
                        f"entity {e.name!r} is many but input {target!r} is not an array",
                    )
                )
        for name in required(c_in):
            if name not in covered:
                out.append(
                    error(
                        "C7",
                        intent.file,
                        "/spec/entities",
                        f"required input {name!r} of {cap.id} is covered by nothing",
                    )
                )
    return out


# ----------------------------------------------------------------------------- C8


def rule_C8(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Each template renders in a sandbox against an example generated from its schema."""
    out, jenv = [], sandbox()
    for t in template_sources(env):
        if not isinstance(t.context, dict):
            continue
        try:
            jenv.from_string(t.text).render(**t.context)
        except TemplateError as exc:
            out.append(error("C8", t.file, t.path, f"the template does not render: {exc}"))
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            out.append(error("C8", t.file, t.path, f"the template does not render: {exc}"))
    return out


# ----------------------------------------------------------------------------- C9, C10, C11


def rule_C9(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Agent `context`: at most two entries, from the allow-list, with arguments that exist and suffice."""
    ix, out = env.ix, []
    for agent in ix.agents.values():
        ctx = agent.spec.context
        if len(ctx) > 2:
            out.append(
                error("C9", agent.file, "/spec/context", f"at most two context entries; there are {len(ctx)}")
            )
        a_in = ix.schema(agent.spec.input_schema)
        for n, call in enumerate(ctx):
            base = f"/spec/context/{n}"
            if call.capability not in agent.spec.allowed_capabilities:
                out.append(
                    error(
                        "C9",
                        agent.file,
                        f"{base}/capability",
                        f"{call.capability!r} is not in allowedCapabilities",
                    )
                )
            for k, v in call.arguments.items():
                if isinstance(v, str) and v.startswith("$"):
                    m = re.match(r"^\$input\.(.+)$", v)
                    if m is None:
                        out.append(
                            error(
                                "C9",
                                agent.file,
                                f"{base}/arguments/{k}",
                                f"{v!r} is not a literal or $input.<property>",
                            )
                        )
                    elif a_in is not None and at_path(a_in, m.group(1)) is None:
                        out.append(
                            error(
                                "C9",
                                agent.file,
                                f"{base}/arguments/{k}",
                                f"the agent's input has no {m.group(1)!r}",
                            )
                        )
            # The capability's own inputs, whether it is this pack's or a dependency's as registered.
            found = ix.callee(call.capability)
            if found is not None:
                _, c_in = found
                missing = [r for r in required(c_in) if r not in call.arguments]
                if missing:
                    out.append(
                        error(
                            "C9",
                            agent.file,
                            f"{base}/arguments",
                            f"the call leaves required inputs of {call.capability} unset: {missing}",
                        )
                    )
    return out


def rule_C10(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Plan examples: at most three; each parses, uses only the intent's capabilities and, when the planner's
    validator is supplied, passes its checks."""
    ix, out = env.ix, []
    for intent in ix.intents.values():
        if intent.spec.strategy != "plan":
            continue
        if len(intent.spec.plan_examples) > 3:
            out.append(error("C10", intent.file, "/spec/planExamples", "at most 3 plan examples"))
        for n, ex in enumerate(bundle.plan_examples.get(intent.id, [])):
            path = f"/spec/planExamples/{n}"
            if ex.error is not None:
                out.append(error("C10", intent.file, path, f"{ex.file}: {ex.error}"))
                continue
            ids = [t.get("capability_id") for t in ex.tasks]
            not_ids = [n for n, cid in enumerate(ids) if not isinstance(cid, str)]
            if not_ids:
                shown = ", ".join(str(n) for n in not_ids[:5])
                out.append(
                    error(
                        "C10",
                        intent.file,
                        path,
                        f"{ex.file}: the capability_id of task {shown} is not a string",
                    )
                )
                continue
            used = {cid for cid in ids if isinstance(cid, str)}
            outside = sorted(u for u in used if u not in intent.spec.capabilities)
            if outside:
                out.append(
                    error(
                        "C10",
                        intent.file,
                        path,
                        f"{ex.file} uses {outside}, which are not in the intent's capabilities",
                    )
                )
            elif env.plan_checker is not None:
                found = env.plan_checker.check(
                    ex.tasks, intent.spec, ex.entities, ex.request, bundle, existing=env.existing
                )
                for issue in found:
                    out.append(error("C10", intent.file, path, f"{ex.file}: {issue}"))
    return out


def rule_C11(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """`planning.freeTextInputs` names top-level string properties no longer than 500 characters;
    `planning.boundInputs` names top-level properties of the input schema, none of them also free text
    (08 §4.2): an input a plan may fill only through a binding cannot be one it may write itself."""
    ix, out = env.ix, []
    for cap in ix.caps.values():
        c_in, _ = ix.cap_schemas(cap)
        planning = cap.spec.planning
        for n, name in enumerate(planning.free_text_inputs):
            path = f"/spec/planning/freeTextInputs/{n}"
            prop = props(c_in).get(name) if c_in is not None else None
            if prop is None:
                out.append(error("C11", cap.file, path, f"{name!r} is not a property of the input schema"))
            elif types_of(prop, c_in or {}) != {"string"}:
                out.append(error("C11", cap.file, path, f"{name!r} is not a string"))
            elif not isinstance(prop.get("maxLength"), int) or prop["maxLength"] > 500:
                out.append(error("C11", cap.file, path, f"{name!r} needs a maxLength of at most 500"))
        free = set(planning.free_text_inputs)
        for n, name in enumerate(planning.bound_inputs):
            path = f"/spec/planning/boundInputs/{n}"
            if c_in is None or name not in props(c_in):
                out.append(error("C11", cap.file, path, f"{name!r} is not a property of the input schema"))
            elif name in free:
                out.append(error("C11", cap.file, path, f"{name!r} is also a free-text input"))
    return out


# ----------------------------------------------------------------------------- C12


def rule_C12(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Step `approvalEvidence`: side-effecting steps only, at most 8, short labels, refs to scalars."""
    ix, out = env.ix, []
    for wf in ix.workflows.values():
        if _has_cycle(wf.spec.steps):
            continue  # C6 reports the cycle; "depends on" has no meaning until it is gone
        anc = _ancestors(wf.spec.steps)
        for n, step in enumerate(wf.spec.steps):
            ev = step.approval_evidence
            if not ev:
                continue
            base = f"/spec/steps/{n}/approvalEvidence"
            cap = ix.caps.get(step.capability)
            if cap is None and ("Capability", step.capability) in ix.broken:
                continue
            if cap is None or not cap.spec.risk.side_effect:
                out.append(
                    error(
                        "C12",
                        wf.file,
                        base,
                        "approvalEvidence belongs on a step whose capability has sideEffect: true",
                    )
                )
            if len(ev) > 8:
                out.append(error("C12", wf.file, base, f"at most 8 entries; there are {len(ev)}"))
            for k, item in enumerate(ev):
                if len(item.label) > 60:
                    out.append(error("C12", wf.file, f"{base}/{k}/label", "a label is at most 60 characters"))
                m = STEP_REF.match(item.ref)
                if m is None or not m.group(2):
                    out.append(
                        error("C12", wf.file, f"{base}/{k}/ref", "a ref is ${steps.<id>.output.<path>}")
                    )
                    continue
                if m.group(1) not in anc.get(step.id, set()):
                    out.append(
                        error(
                            "C12",
                            wf.file,
                            f"{base}/{k}/ref",
                            f"step {m.group(1)!r} is not one this step depends on",
                        )
                    )
                    continue
                src = next((s for s in wf.spec.steps if s.id == m.group(1)), None)
                src_cap = ix.caps.get(src.capability) if src else None
                if src_cap is None:
                    continue
                _, o_schema = ix.cap_schemas(src_cap)
                node = at_path(o_schema, m.group(2)) if o_schema is not None else None
                if o_schema is not None and (node is None or not is_scalar_or_scalar_array(node, o_schema)):
                    out.append(
                        error(
                            "C12",
                            wf.file,
                            f"{base}/{k}/ref",
                            "a ref resolves to a scalar or an array of scalars in the step's output",
                        )
                    )
    return out


# ----------------------------------------------------------------------------- C13

_BANNED = (
    (re.compile(r"\|\s*safe\b"), "the safe filter"),
    (re.compile(r"\bMarkup\b"), "Markup"),
    (re.compile(r"\{%-?\s*autoescape\b"), "an autoescape block"),
    (re.compile(r"\{%-?\s*filter\b"), "a filter block"),
)
_INTERPOLATION = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_REF_DEFINITION = re.compile(r"(?m)^[ \t]*\[[^\]\n]*\]:[ \t]*\Z")
_URL_FILTER = re.compile(r"\|\s*url\b")


def rule_C13(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """No template switches escaping off; an interpolation that begins a link destination uses `url`."""
    out: list[Issue] = []
    for t in template_sources(env):
        for pattern, what in _BANNED:
            if pattern.search(t.text):
                out.append(error("C13", t.file, t.path, f"a template may not use {what}"))
        for m in _INTERPOLATION.finditer(t.text):
            before, after = t.text[: m.start()], t.text[m.end() :]
            starts_destination = (
                before.endswith("](")
                or bool(_REF_DEFINITION.search(before))
                or (before.endswith("<") and after.startswith(">"))
            )
            if starts_destination and not _URL_FILTER.search(m.group(1)):
                out.append(
                    error(
                        "C13",
                        t.file,
                        t.path,
                        f"{{{{{m.group(1)}}}}} begins a link destination and needs the url filter",
                    )
                )
    return out


# ----------------------------------------------------------------------------- C14, C15


def _platform_failure_ids(env: RuleEnv) -> set[str]:
    spec = env.ix.pack_spec
    declared = {fm.id for fm in spec.quality.failure_modes} if spec and spec.quality else set()
    return declared or set(PLATFORM_FAILURE_MODES)


def rule_C14(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """`Evaluator`: a judge for one failure of one routable capability, validated on its own labelled data."""
    ix, out = env.ix, []
    for ev in ix.evaluators.values():
        spec, f = ev.spec, ev.file
        cap = ix.caps.get(spec.target.capability)
        if (cap is None and ("Capability", spec.target.capability) not in ix.broken) or (
            cap is not None and not cap.spec.routable
        ):
            out.append(
                error(
                    "C14",
                    f,
                    "/spec/target/capability",
                    f"{spec.target.capability!r} must be a routable capability of the pack",
                )
            )
        if spec.failure_mode == "other" or spec.failure_mode not in _platform_failure_ids(env):
            out.append(
                error(
                    "C14",
                    f,
                    "/spec/failureMode",
                    f"{spec.failure_mode!r} is not one of the pack's failure modes (and is never `other`)",
                )
            )
        own_prompt = not spec.prompt.startswith("platform.")
        if own_prompt:
            text = bundle.texts.get(normalise(spec.prompt)) if ".." not in spec.prompt else None
            header = f"<!-- prompt: {ev.id}@{ev.version} -->"
            if text is None:
                out.append(error("C14", f, "/spec/prompt", f"prompt file {spec.prompt!r} does not exist"))
            elif (text.splitlines() or [""])[0].strip() != header:
                out.append(error("C14", f, "/spec/prompt", f"the prompt's first line must be {header}"))
        elif not PLATFORM_PROMPT_RE.match(spec.prompt):
            out.append(error("C14", f, "/spec/prompt", f"{spec.prompt!r} is not platform.<id>@<version>"))
        if spec.profile not in CHAT_PROFILES:
            out.append(error("C14", f, "/spec/profile", f"{spec.profile!r} is not a chat profile"))
        elif spec.prompt == KNOWLEDGE_JUDGE and spec.profile != "fast-classifier":
            out.append(
                error(
                    "C14", f, "/spec/profile", "the knowledge judge's prompt is measured on fast-classifier"
                )
            )
        if spec.prompt == KNOWLEDGE_JUDGE and spec.online is not None:
            out.append(
                error(
                    "C14",
                    f,
                    "/spec/online",
                    "an evaluator on the knowledge judge's prompt has no online block",
                )
            )
        if not spec.shows or "answer" not in spec.shows:
            out.append(error("C14", f, "/spec/shows", "shows is not empty and includes answer"))
        _judge_dataset(bundle, env, ev, out)
        for key, value in (("minTpr", spec.validation.min_tpr), ("minTnr", spec.validation.min_tnr)):
            if not 0.5 <= value <= 1:
                out.append(error("C14", f, f"/spec/validation/{key}", f"{key} is between 0.5 and 1"))
        if spec.online is not None and not 0 <= spec.online.sample_rate <= 1:
            out.append(error("C14", f, "/spec/online/sampleRate", "sampleRate is between 0 and 1"))
    for suite in ix.suites.values():
        for n, gate in enumerate(suite.spec.gates):
            if not gate.metric.startswith("evaluator:"):
                continue
            path = f"/spec/gates/{n}/metric"
            target = ix.evaluators.get(gate.metric.removeprefix("evaluator:"))
            if suite.spec.type not in ("grounding", "e2e"):
                out.append(
                    error("C14", suite.file, path, "an evaluator gate belongs in a grounding or e2e suite")
                )
            elif target is None:
                out.append(error("C14", suite.file, path, f"{gate.metric!r} names no evaluator of this pack"))
            elif target.spec.prompt.startswith("platform."):
                out.append(
                    error(
                        "C14",
                        suite.file,
                        path,
                        "the judge's gate is faithfulness; name an evaluator with the pack's own prompt",
                    )
                )
    return out


def _judge_dataset(bundle: PackBundle, env: RuleEnv, ev: Entry[Any], out: list[Issue]) -> None:
    lines = bundle.evaluator_datasets.get(ev.id)
    path = "/spec/validation/dataset"
    if lines is None:
        out.append(error("C14", ev.file, path, f"dataset {ev.spec.validation.dataset!r} does not exist"))
        return
    seen: set[str] = set()
    for n, line in enumerate(lines, start=1):
        where = f"{ev.spec.validation.dataset} entry {n}"
        shown = line.get("shown")
        answer = shown.get("answer") if isinstance(shown, dict) else None
        if line.get("split") not in ("dev", "test"):
            out.append(error("C14", ev.file, path, f"{where}: split is dev or test"))
        if not isinstance(answer, str) or not answer.strip():
            out.append(error("C14", ev.file, path, f"{where}: shown.answer is missing"))
        if line.get("label") not in ("pass", "fail"):
            out.append(error("C14", ev.file, path, f"{where}: label is pass or fail"))
        lid = line.get("id")
        if isinstance(lid, str):
            if lid in seen:
                out.append(error("C14", ev.file, path, f"{where}: id {lid!r} repeats"))
            seen.add(lid)


_FAILURE_ID = re.compile(r"^[a-z][a-z0-9_]*$")


def rule_C15(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """`quality`: a vocabulary of failure modes, a permission to review with, and objectives."""
    ix, out = env.ix, list[Issue]()
    spec = ix.pack_spec
    if spec is None or spec.quality is None:
        return out
    q, f = spec.quality, ix.pack_file
    if len(q.failure_modes) > 20:
        out.append(error("C15", f, "/spec/quality/failureModes", "at most 20 failure modes"))
    seen: set[str] = set()
    for n, fm in enumerate(q.failure_modes):
        base = f"/spec/quality/failureModes/{n}"
        if fm.id in seen:
            out.append(error("C15", f, f"{base}/id", f"failure mode id {fm.id!r} is used twice"))
        seen.add(fm.id)
        if not _FAILURE_ID.match(fm.id) or fm.id == "other":
            out.append(
                error(
                    "C15", f, f"{base}/id", f"{fm.id!r} must match ^[a-z][a-z0-9_]*$ and may not be `other`"
                )
            )
        if not 20 <= len(fm.description) <= 300:
            out.append(error("C15", f, f"{base}/description", "a description is 20 to 300 characters"))
    if q.review_permission is not None:
        decl = ix.permission_decl(q.review_permission)
        if decl is None:
            out.append(
                error(
                    "C15",
                    f,
                    "/spec/quality/reviewPermission",
                    f"{q.review_permission!r} is not declared by this pack",
                )
            )
        elif not decl.sensitive:
            out.append(
                error(
                    "C15",
                    f,
                    "/spec/quality/reviewPermission",
                    "the review permission is declared sensitive: true",
                )
            )
    named: set[str] = set()
    for n, obj in enumerate(q.objectives):
        base = f"/spec/quality/objectives/{n}"
        cap = ix.caps.get(obj.capability)
        if (cap is None and ("Capability", obj.capability) not in ix.broken) or (
            cap is not None and not cap.spec.routable
        ):
            out.append(
                error(
                    "C15",
                    f,
                    f"{base}/capability",
                    f"{obj.capability!r} is not a routable capability of the pack",
                )
            )
        if obj.capability in named:
            out.append(error("C15", f, f"{base}/capability", f"two objectives for {obj.capability!r}"))
        named.add(obj.capability)
        if not 0 < obj.min_pass_share <= 1:
            out.append(error("C15", f, f"{base}/minPassShare", "minPassShare is above 0 and at most 1"))
    return out


def rule_C16(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """An agent's output schema is an object with a required top-level `cited_calls`: `type: array` (that one
    type, not a list of types) whose items are `type: string` — the ids of the calls the answer rests on,
    which the runtime checks (05 §8). A `final_answer` cannot be accepted uncited because the schema let a
    string through."""
    ix, out = env.ix, list[Issue]()
    for agent in ix.agents.values():
        schema = ix.schema(agent.spec.output_schema)
        if schema is None:
            continue  # a schema file that is not there is R2's
        properties = schema.get("properties")
        cited = properties.get("cited_calls") if isinstance(properties, dict) else None
        items = cited.get("items") if isinstance(cited, dict) else None
        required = schema.get("required")
        if not (
            schema.get("type") == "object"
            and isinstance(required, list)
            and "cited_calls" in required
            and isinstance(cited, dict)
            and cited.get("type") == "array"
            and isinstance(items, dict)
            and items.get("type") == "string"
        ):
            out.append(
                error(
                    "C16",
                    agent.file,
                    "/spec/outputSchema",
                    "the output schema must be an object with a required top-level `cited_calls` of "
                    "`type: array` whose items are `type: string`",
                )
            )
    return out


RULES: list[Rule] = [
    ("C1", rule_C1),
    ("C2", rule_C2),
    ("C3", rule_C3),
    ("C4", rule_C4),
    ("C5", rule_C5),
    ("C6", rule_C6),
    ("C7", rule_C7),
    ("C8", rule_C8),
    ("C9", rule_C9),
    ("C10", rule_C10),
    ("C11", rule_C11),
    ("C12", rule_C12),
    ("C13", rule_C13),
    ("C14", rule_C14),
    ("C15", rule_C15),
    ("C16", rule_C16),
]
