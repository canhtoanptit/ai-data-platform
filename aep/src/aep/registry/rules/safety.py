"""Safety rules SF1-SF33 (08 §12). Every one is an error: a pack that breaks one does not become routable.

SF9 (the policy file, 04 §4.4) runs the OPA command line through `aep.policies.bundle.check_pack_files`: the
structure of the policy file from `opa parse`, then `opa check --strict` and `opa test` of the policy and its
tests with a capabilities file that holds only the allowed built-in functions. A pack whose policy cannot be
checked — no OPA command line on this host, or a run that does not finish within 30 seconds — does not
validate: an unchecked policy file is not a checked one. SF13 reads the pack's Python as source and never
imports it.
"""

import ipaddress
import re
from collections.abc import Iterator, Mapping
from typing import Any
from urllib.parse import urlsplit

from pydantic.alias_generators import to_camel

from aep.common.hosts import (
    DEFAULT_PORTS,
    DeploymentHosts,
    entry_admits,
    entry_host,
    is_external,
    is_host_entry,
    is_internal,
)
from aep.common.patterns import CompiledPattern, PatternError, compile_pattern, min_width
from aep.common.schemas import PackSchemaValidator
from aep.common.secrets import pack_scope, parse_secret_ref
from aep.common.text import fold
from aep.policies.bundle import POLICY_FILE, OpaUnavailableError, check_pack_files
from aep.registry.issues import Issue, error
from aep.registry.loader import PackBundle
from aep.registry.manifests import Dimension, Measure, Segment
from aep.registry.rules.context import CLASSIFICATIONS, Entry, Rule, RuleEnv, tier_rank
from aep.registry.rules.contracts import STEP_REF
from aep.registry.rules.pycode import forbidden_in, parse_modules
from aep.registry.rules.schemautil import (
    Schema,
    at_path,
    canonical,
    deref,
    is_closed_schema,
    props,
    required,
    types_of,
    walk,
)

_PRINCIPAL_PREFIXES = ("role:", "group:", "user:")
_FIRST_PARTY_PRINCIPALS = ("role:", "group:")


def rule_SF9(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """The policy file (04 §4.4): package `aep.packs.<pack id>`; only `deny contains "<literal>" if …` and
    `require_approval if …` with `default require_approval := false`; no reference to the baseline; only the
    allowed built-in functions, in the policy and its tests alike; and `opa test` passes within 30 seconds.

    Only the Rego files directly under `policies/` are the pack's policy and its tests; the command line sees
    those and nothing else of the pack."""
    texts = {
        rel: text
        for rel, text in bundle.texts.items()
        if rel.startswith("policies/") and rel.endswith(".rego") and rel.count("/") == 1
    }
    if not texts:
        return []
    try:
        return check_pack_files(texts, env.ix.pack_id)
    except OpaUnavailableError as exc:
        return [error("SF9", POLICY_FILE, "", f"the policy file cannot be checked here: {exc}")]


def rule_SF13(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Pack Python imports nothing from `aep` but `aep.sdk` and none of the network, process and foreign-code
    modules of 08 §12; calls no `open_connection`, `create_connection` or `create_subprocess_*`; reads no
    `os.environ`/`os.getenv`; touches no underscore attribute of `ctx.http`. A lint, not a sandbox (04 §8.2):
    the network is `ctx.http`, and the boundary is the trust tier."""
    spec = env.ix.pack_spec
    modules, broken = parse_modules(bundle, spec.python_package if spec else None)
    out = []
    for rel, why in broken.items():
        where, _, kind = why.rpartition(": ")
        out.append(error("SF13", rel, where or "file", f"the file does not parse ({kind})"))
    for rel, source in sorted(modules.items()):
        out += [
            error("SF13", rel, f"line {line}", f"{what} is not allowed in pack code (08 §11.1, rule 3)")
            for line, what in sorted(set(forbidden_in(source)))
        ]
    return out


def rule_SF1(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A side effect needs tier R2 or more, and a way to be settled: idempotent, `reconcile`, or compensated
    at every step that uses it."""
    ix, out = env.ix, []
    uses = ix.workflow_cap_uses()
    for cap in ix.caps.values():
        r = cap.spec.risk
        if not r.side_effect:
            continue
        if tier_rank(r.tier) < tier_rank("R2"):
            out.append(
                error(
                    "SF1",
                    cap.file,
                    "/spec/risk/tier",
                    "a capability with sideEffect: true is tier R2 or higher",
                )
            )
        steps = uses.get(cap.id, [])
        compensated = bool(steps) and all(wf.spec.steps[i].compensation is not None for wf, i in steps)
        if not (r.idempotent or cap.spec.reconcile is not None or compensated):
            out.append(
                error(
                    "SF1",
                    cap.file,
                    "/spec/risk",
                    "a write is idempotent, declares reconcile, or is compensated wherever it is used",
                )
            )
    return out


def rule_SF2(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Tier R3 shows the approver what will happen: `approval.summaryTemplate`."""
    return [
        error(
            "SF2",
            c.file,
            "/spec/approval/summaryTemplate",
            "a tier R3 capability declares approval.summaryTemplate",
        )
        for c in env.ix.caps.values()
        if c.spec.risk.tier == "R3" and not c.spec.approval.summary_template
    ]


def rule_SF3(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A capability is at least as risky as its tool, and a workflow as the riskiest of its steps."""
    ix, out = env.ix, []
    for cap in ix.caps.values():
        tool = ix.tool_of(cap)
        if tool is not None and tier_rank(cap.spec.risk.tier) < tier_rank(tool.spec.risk_tier):
            out.append(
                error(
                    "SF3",
                    cap.file,
                    "/spec/risk/tier",
                    f"tier {cap.spec.risk.tier} is below its tool's {tool.spec.risk_tier}",
                )
            )
        ref = cap.spec.implementation.workflow_ref
        wf = ix.workflows.get(ref.split("@")[0]) if ref else None
        if wf is not None:
            tiers = [ix.caps[s.capability].spec.risk.tier for s in wf.spec.steps if s.capability in ix.caps]
            if tiers and tier_rank(cap.spec.risk.tier) < max(tier_rank(t) for t in tiers):
                out.append(
                    error(
                        "SF3",
                        cap.file,
                        "/spec/risk/tier",
                        f"tier {cap.spec.risk.tier} is below the highest tier of workflow {wf.id}'s steps",
                    )
                )
    return out


def rule_SF4(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """An agent's allow-list holds only reads: no side effect, tier R1 or lower, no agent or workflow. Every
    entry is checked wherever it is defined — this pack's capability by its manifest, a dependency's by the
    item the registry holds; one that resolves to neither is R1's. A dependency's item whose manifest cannot
    be read is refused: what cannot be shown to be a read is not one."""
    ix, out = env.ix, []
    for agent in ix.agents.values():
        for n, cid in enumerate(agent.spec.allowed_capabilities):
            found = ix.callee(cid)
            path = f"/spec/allowedCapabilities/{n}"
            if found is None:
                if ix.external("Capability", cid) is not None:
                    out.append(
                        error(
                            "SF4",
                            agent.file,
                            path,
                            f"{cid} is registered by a dependency but its manifest cannot be read, so it "
                            "cannot be shown to be read-only",
                        )
                    )
                continue
            spec, _ = found
            if spec.risk.side_effect or tier_rank(spec.risk.tier) > tier_rank("R1"):
                out.append(error("SF4", agent.file, path, f"{cid} is not read-only at tier R1 or lower"))
            if spec.execution_type in ("agent", "workflow"):
                out.append(
                    error(
                        "SF4",
                        agent.file,
                        path,
                        f"{cid} is an {spec.execution_type}: an agent calls neither",
                    )
                )
    return out


MAX_AGENT = {"max_steps": 20, "max_tool_calls": 30, "max_runtime_seconds": 300}
MAX_TIMEOUT_SECONDS = 120
MAX_APPROVAL_EXPIRY = 7 * 24 * 3600


def rule_SF5(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Limits are at least 1 and stay within the maxima; an agent has at most 12 capabilities and no
    long-term memory."""
    ix, out = env.ix, []
    for agent in ix.agents.values():
        lim = agent.spec.limits
        for key, cap_value in MAX_AGENT.items():
            written = to_camel(key)
            value = getattr(lim, key)
            if value < 1:
                out.append(error("SF5", agent.file, f"/spec/limits/{written}", f"{written} is at least 1"))
            elif value > cap_value:
                out.append(
                    error("SF5", agent.file, f"/spec/limits/{written}", f"{written} is at most {cap_value}")
                )
        if len(agent.spec.allowed_capabilities) > 12:
            out.append(
                error(
                    "SF5",
                    agent.file,
                    "/spec/allowedCapabilities",
                    "an agent has at most 12 allowedCapabilities",
                )
            )
        if agent.spec.memory.long_term_memory:
            out.append(
                error(
                    "SF5",
                    agent.file,
                    "/spec/memory/longTermMemory",
                    "longTermMemory is rejected in this platform version",
                )
            )
    for cap in ix.caps.values():
        if not 1 <= cap.spec.limits.timeout_seconds <= MAX_TIMEOUT_SECONDS:
            out.append(
                error(
                    "SF5",
                    cap.file,
                    "/spec/limits/timeoutSeconds",
                    f"timeoutSeconds is from 1 to {MAX_TIMEOUT_SECONDS}",
                )
            )
        expiry = cap.spec.approval.expiry_seconds
        if expiry is not None and expiry > MAX_APPROVAL_EXPIRY:
            out.append(
                error(
                    "SF5",
                    cap.file,
                    "/spec/approval/expirySeconds",
                    "an approval expires after at most 7 days",
                )
            )
    for tool in ix.tools.values():
        if not 1 <= tool.spec.timeout_seconds <= MAX_TIMEOUT_SECONDS:
            out.append(
                error(
                    "SF5",
                    tool.file,
                    "/spec/timeoutSeconds",
                    f"timeoutSeconds is from 1 to {MAX_TIMEOUT_SECONDS}",
                )
            )
    return out


_FREE_FORM_NAMES = {"sql", "query_string", "command", "script", "code", "shell", "expression"}
_FREE_FORM_WORDS = re.compile(r"\b(sql|shell|script|arbitrary)\b", re.IGNORECASE)
_HOST_ANCHORED = re.compile(r"^\^https?://[A-Za-z0-9][A-Za-z0-9.-]*")


def rule_SF6(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """No tool takes free-form SQL, shell, code or an arbitrary URL."""
    ix, out = env.ix, []
    for tool in ix.tools.values():
        schema = ix.schema(tool.spec.input_schema)
        if schema is None:
            continue
        for path, node in walk(schema):
            for name, sub in props(node).items():
                where = f"{path}/properties/{name}"
                if name in _FREE_FORM_NAMES:
                    out.append(
                        error("SF6", tool.file, where, f"input property {name!r} invites free-form text")
                    )
                elif isinstance(sub, dict) and _FREE_FORM_WORDS.search(str(sub.get("description", ""))):
                    out.append(
                        error(
                            "SF6", tool.file, where, f"the description of {name!r} suggests free-form input"
                        )
                    )
                if isinstance(sub, dict) and sub.get("format") == "uri":
                    pattern = sub.get("pattern")
                    if "enum" not in sub and not (isinstance(pattern, str) and _HOST_ANCHORED.match(pattern)):
                        out.append(
                            error(
                                "SF6",
                                tool.file,
                                where,
                                f"{name!r} is a uri with neither an enum nor a pattern anchored to a host",
                            )
                        )
    return out


def rule_SF7(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """An HTTP tool's host is fixed in the manifest — only path and query take arguments — and it and the
    URL's port are ones an entry of the tool's own `egress.allowedHosts` admits (the gateway's
    `entry_admits`)."""
    out = []
    for tool in env.ix.tools.values():
        impl = tool.spec.implementation
        if impl.type != "http":
            continue
        m = re.match(r"^([^:/?#]*)://([^/?#]*)", impl.url_template)
        path = "/spec/implementation/urlTemplate"
        if m is None or m.group(1) not in ("http", "https"):
            out.append(
                error("SF7", tool.file, path, "a URL template starts with a literal http:// or https://")
            )
        elif "{" in m.group(2) or "}" in m.group(2):
            out.append(error("SF7", tool.file, path, "no placeholder in the host or port"))
        else:
            parts = urlsplit(impl.url_template)
            host = parts.hostname or ""
            try:
                port = parts.port
            except ValueError:
                out.append(error("SF7", tool.file, path, "the URL's port is not a number from 1 to 65535"))
                continue
            allowed = tool.spec.connector.egress.allowed_hosts
            if not any(entry_admits(entry, host, port, parts.scheme) for entry in allowed):
                shown = f"{host}:{port}" if port else host
                out.append(
                    error(
                        "SF7",
                        tool.file,
                        path,
                        f"the URL's host and port {shown!r} are admitted by no entry of egress.allowedHosts"
                        " (an entry without a port admits only the scheme's own)",
                    )
                )
    return out


def _private_ip(entry: str) -> bool:
    try:
        ip = ipaddress.ip_address(entry_host(entry).strip("[]"))
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def _is_first_party(host: str, env: RuleEnv) -> bool:
    # A wildcard entry is first-party only when a first-party pattern covers all of it (02 §20.8).
    first_party = DeploymentHosts(first_party_hosts=list(env.internal_hosts.first_party_hosts))
    return is_internal(host, first_party)


def rule_SF8(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Each egress entry is a host name, an IP literal or a `*.suffix` pattern with two labels or more — no
    scheme, port, path, other wildcard or public-suffix-wide pattern; no private address unless trusted in
    process; and a transaction token goes only to first-party hosts."""
    out = []
    for tool in env.ix.tools.values():
        hosts = tool.spec.connector.egress.allowed_hosts
        for n, host in enumerate(hosts):
            path = f"/spec/connector/egress/allowedHosts/{n}"
            if not is_host_entry(host):
                out.append(
                    error(
                        "SF8",
                        tool.file,
                        path,
                        f"{host!r} is not a host name, an IP literal or a *.suffix pattern with two labels or"
                        " more, optionally with :<port> (no scheme, path or other wildcard)",
                    )
                )
                continue
            if _private_ip(host) and env.granted_tier != "trusted_in_process":
                out.append(
                    error(
                        "SF8",
                        tool.file,
                        path,
                        f"{host!r} is a private address; only a trusted_in_process pack may reach one",
                    )
                )
            if tool.spec.connector.auth.mode == "transaction_token" and not _is_first_party(host, env):
                out.append(
                    error(
                        "SF8",
                        tool.file,
                        path,
                        f"{host!r} is not first-party; a transaction token goes only to first-party hosts",
                    )
                )
    return out


def rule_SF10(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A source loaded from the pack's own files carries its ACL and classification, and the plain parser."""
    out = []
    for src in env.ix.sources.values():
        s = src.spec
        if s.loader.type != "local_files":
            continue
        if not s.default_acl:
            out.append(
                error("SF10", src.file, "/spec/defaultAcl", "a local_files source has a non-empty defaultAcl")
            )
        if s.classification is None:
            out.append(
                error("SF10", src.file, "/spec/classification", "a local_files source sets classification")
            )
        if s.acl_sync is not None:
            out.append(error("SF10", src.file, "/spec/aclSync", "aclSync belongs to a push source"))
        if s.parser != "markdown":
            out.append(error("SF10", src.file, "/spec/parser", "a local_files source uses parser: markdown"))
    return out


def rule_SF11(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Every pattern a pack supplies compiles in RE2, the engine that runs it, in time linear in the text;
    every intent can be found by a pattern or an example."""
    ix, out = env.ix, list[Issue]()

    def check(file: str, path: str, pattern: str) -> CompiledPattern | None:
        try:
            return compile_pattern(pattern)
        except PatternError as exc:
            out.append(error("SF11", file, path, f"pattern {pattern[:60]!r}: {exc}"))
            return None

    for intent in ix.intents.values():
        s = intent.spec
        if len(s.patterns) > 20:
            out.append(error("SF11", intent.file, "/spec/patterns", "at most 20 patterns per intent"))
        for n, p in enumerate(s.patterns):
            check(intent.file, f"/spec/patterns/{n}", p)
        for n, p in enumerate(s.exclude_patterns):
            check(intent.file, f"/spec/excludePatterns/{n}", p)
        if not s.patterns and not s.examples:
            out.append(
                error("SF11", intent.file, "/spec", "an intent has at least one pattern or one example")
            )
    for et in ix.entities.values():
        if len(et.spec.mention_patterns) > 5:
            out.append(
                error("SF11", et.file, "/spec/mentionPatterns", "at most 5 mention patterns per entity type")
            )
        for n, p in enumerate(et.spec.mention_patterns):
            compiled = check(et.file, f"/spec/mentionPatterns/{n}", p)
            if compiled is not None and "value" not in compiled.group_names:
                out.append(
                    error(
                        "SF11",
                        et.file,
                        f"/spec/mentionPatterns/{n}",
                        "a mention pattern has a named group `value`",
                    )
                )
        if et.spec.pattern is not None:
            check(et.file, "/spec/pattern", et.spec.pattern)
    return out


_SECRETS = (
    ("an AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("a GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("a Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("a live payment key", re.compile(r"\b[sr]k_live_[A-Za-z0-9]{16,}\b")),
    ("a JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    (
        "a credential assignment",
        re.compile(
            r"(?i)\b(?:password|passwd|secret|api[_-]?key|token)\b[\"']?\s*[:=]\s*[\"']?"
            r"(?=[A-Za-z0-9/+=_-]*\d)(?=[A-Za-z0-9/+=_-]*[A-Za-z])[A-Za-z0-9/+=_-]{24,}"
        ),
    ),
)


def rule_SF12(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """No manifest, prompt, template, dataset or fixture holds something that looks like a secret."""
    out = []
    for rel, text in sorted(bundle.texts.items()):
        for what, pattern in _SECRETS:
            for m in pattern.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                out.append(
                    error("SF12", rel, f"line {line}", f"looks like {what}; use a secret:// reference")
                )
    return out


def _cases(bundle: PackBundle, dataset: str) -> list[dict[str, Any]]:
    return bundle.datasets.get(dataset, [])


def rule_SF14(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A retrieval suite tests that forbidden documents stay out; a routable capability is routing-tested."""
    ix, out = env.ix, []
    for suite in ix.suites.values():
        if suite.spec.type == "retrieval" and not any(
            c.get("forbidden_documents") for c in _cases(bundle, suite.spec.dataset)
        ):
            out.append(
                error(
                    "SF14",
                    suite.file,
                    "/spec/dataset",
                    "a retrieval suite has a case with forbidden_documents",
                )
            )
    if ix.routable_caps() and not any(s.spec.type == "routing" for s in ix.suites.values()):
        out.append(error("SF14", ix.pack_file, "", "a pack with a routable capability has a routing suite"))
    return out


def _json_pointer_schema(schema: Any, pointer: str) -> Any | None:
    node: Any = schema
    for part in [p for p in pointer.split("/") if p]:
        node = deref(node, schema)
        if not isinstance(node, dict):
            return None
        if part in props(node, schema):
            node = props(node, schema)[part]
        elif part == "items" and "items" in node:
            node = node["items"]
        else:
            return None
    return deref(node, schema)


def rule_SF15(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A lookup entity type searches through a read-only tool capability whose output lists its options."""
    ix, out = env.ix, []
    for et in ix.entities.values():
        lk = et.spec.lookup
        if lk is None:
            continue
        base = "/spec/lookup"
        if not 2 <= lk.max_options <= 10:
            out.append(error("SF15", et.file, f"{base}/maxOptions", "maxOptions is between 2 and 10"))
        cap = ix.caps.get(lk.capability)
        if cap is None:
            continue
        r = cap.spec.risk
        if r.side_effect or tier_rank(r.tier) > tier_rank("R1") or cap.spec.execution_type != "tool":
            out.append(
                error(
                    "SF15",
                    et.file,
                    f"{base}/capability",
                    f"{cap.id} is a read-only tool capability of tier R0 or R1",
                )
            )
        c_in, c_out = ix.cap_schemas(cap)
        arg = props(c_in).get(lk.query_argument) if c_in is not None else None
        if c_in is not None and (arg is None or types_of(arg, c_in) != {"string"}):
            out.append(
                error(
                    "SF15",
                    et.file,
                    f"{base}/queryArgument",
                    f"{lk.query_argument!r} is not a string input of {cap.id}",
                )
            )
        if c_out is None:
            continue
        results = _json_pointer_schema(c_out, lk.results_path)
        if results is None or "array" not in types_of(results, c_out):
            out.append(
                error(
                    "SF15",
                    et.file,
                    f"{base}/resultsPath",
                    f"{lk.results_path!r} is not an array in the output of {cap.id}",
                )
            )
            continue
        item_props = props(deref(results.get("items", {}), c_out), c_out)
        for key, field in (("valueField", lk.value_field), ("labelField", lk.label_field)):
            if field not in item_props:
                out.append(
                    error(
                        "SF15",
                        et.file,
                        f"{base}/{key}",
                        f"the items of {lk.results_path!r} do not declare {field!r}",
                    )
                )
    return out


def _host_of(url: str) -> str:
    return urlsplit(url).hostname or ""


def _entry_of(url: str) -> str:
    """The egress entry that reaches `url`: its host, with its port when that is not the scheme's own."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    shown = f"[{host}]" if ":" in host else host
    try:
        port = parts.port
    except ValueError:
        return shown
    return shown if port is None or port == DEFAULT_PORTS.get(parts.scheme) else f"{shown}:{port}"


def rule_SF16(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A semantic tool is declarative, read-only, bound to its model's audience and host, as the caller."""
    ix, out = env.ix, []
    by_model: dict[str, list[Entry[Any]]] = {}
    for tool in ix.tools.values():
        a = tool.spec.connector.auth
        if a.groups is not None and a.mode != "transaction_token":
            out.append(
                error(
                    "SF16",
                    tool.file,
                    "/spec/connector/auth/groups",
                    "groups is accepted only with transaction_token",
                )
            )
        impl = tool.spec.implementation
        if impl.type != "semantic":
            continue
        model = ix.semantic_model_of(tool)
        if model is None:
            continue  # R1's
        by_model.setdefault(model.id, []).append(tool)
        s, f = tool.spec, tool.file
        if s.input_schema or s.output_schema:
            out.append(
                error(
                    "SF16",
                    f,
                    "/spec/inputSchema",
                    "a semantic tool declares no schemas: the platform fixes them",
                )
            )
        if s.side_effect or tier_rank(s.risk_tier) > tier_rank("R1"):
            out.append(error("SF16", f, "/spec/sideEffect", "a semantic tool is read-only, tier R0 or R1"))
        m = model.spec
        if a.mode != "transaction_token" or a.audiences != [m.connection.audience]:
            out.append(
                error(
                    "SF16",
                    f,
                    "/spec/connector/auth",
                    f"transaction_token, audiences [{m.connection.audience!r}] exactly: as the caller",
                )
            )
        if s.connector.egress.allowed_hosts != [_entry_of(m.connection.base_url)]:
            out.append(
                error(
                    "SF16",
                    f,
                    "/spec/connector/egress/allowedHosts",
                    f"exactly [{_entry_of(m.connection.base_url)!r}]: the host of the model's baseUrl, with"
                    " its port when that is not the scheme's own",
                )
            )
        if CLASSIFICATIONS.index(s.data_classification) < CLASSIFICATIONS.index(m.classification):
            out.append(
                error("SF16", f, "/spec/dataClassification", f"at least the model's {m.classification}")
            )
    for model_id, tools in by_model.items():
        model = ix.models[model_id]
        maps = {
            canonical(t.spec.connector.auth.groups.model_dump(by_alias=True))
            if t.spec.connector.auth.groups
            else ""
            for t in tools
        }
        if len(maps) > 1:
            for t in tools:
                out.append(
                    error(
                        "SF16",
                        t.file,
                        "/spec/connector/auth/groups",
                        f"the tools of {model_id} declare the same groups, or none does",
                    )
                )
            continue
        groups = tools[0].spec.connector.auth.groups
        if groups is not None:
            names = {g.group for g in groups.from_}
            members: list[Measure | Dimension | Segment] = [
                *model.spec.measures,
                *model.spec.dimensions,
                *model.spec.segments,
            ]
            for member in members:
                for v in member.visible_to:
                    if v not in names:
                        out.append(
                            error(
                                "SF16",
                                model.file,
                                "/spec",
                                f"visibleTo {v!r} of {member.name} is not one of the tools' groups",
                            )
                        )
    return out


QUERY_MAX_ROWS = 100
ENUMERATE_MAX = 200
MAX_MEMBERS = 60
MAX_VERIFIED = 100
_SEM_PROVIDERS = {"cube"}


def query_members(q: Any) -> Iterator[str]:
    if not isinstance(q, dict):
        return
    for key in ("measures", "dimensions", "segments"):
        v = q.get(key)
        if isinstance(v, list):
            yield from (x for x in v if isinstance(x, str))
    td = q.get("time_dimension")
    if isinstance(td, dict) and isinstance(td.get("dimension"), str):
        yield td["dimension"]
    for key in ("filters", "order"):
        v = q.get(key)
        if isinstance(v, list):
            yield from (x["member"] for x in v if isinstance(x, dict) and isinstance(x.get("member"), str))
    if isinstance(q.get("share_of_total"), str):
        yield q["share_of_total"]


def model_members(model: Entry[Any]) -> list[str]:
    s = model.spec
    return [m.name for m in (*s.measures, *s.dimensions, *s.segments)]


def rule_SF17(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A semantic model exposes a bounded, consistent allow-list and every verified query is well formed."""
    ix, out = env.ix, []
    query_schema = bundle.semantic_schemas.get("query-input")
    validator = PackSchemaValidator(query_schema) if query_schema is not None else None
    for model in ix.models.values():
        s, f = model.spec, model.file
        if s.provider not in _SEM_PROVIDERS:
            out.append(error("SF17", f, "/spec/provider", f"provider {s.provider!r} is not known"))
        host = _host_of(s.connection.base_url)
        if "{" in s.connection.base_url or not host or not _is_first_party(host, env):
            out.append(error("SF17", f, "/spec/connection/baseUrl", "baseUrl has a literal first-party host"))
        names = model_members(model)
        if len(set(names)) != len(names):
            out.append(error("SF17", f, "/spec", "member names are unique"))
        if len(names) > MAX_MEMBERS:
            out.append(error("SF17", f, "/spec", f"at most {MAX_MEMBERS} members; there are {len(names)}"))
        dims = {d.name for d in s.dimensions}
        if s.defaults.time_dimension is not None and s.defaults.time_dimension not in dims:
            out.append(
                error(
                    "SF17",
                    f,
                    "/spec/defaults/timeDimension",
                    f"{s.defaults.time_dimension!r} is not a declared dimension",
                )
            )
        for n, d in enumerate(s.dimensions):
            if d.value_aliases and d.values != "enumerate":
                out.append(
                    error(
                        "SF17",
                        f,
                        f"/spec/dimensions/{n}/valueAliases",
                        "valueAliases only on an enumerate dimension",
                    )
                )
            if d.untrusted and d.values == "enumerate":
                out.append(
                    error(
                        "SF17", f, f"/spec/dimensions/{n}/values", "an untrusted dimension is not enumerated"
                    )
                )
        if s.limits.max_rows > QUERY_MAX_ROWS or s.limits.enumerate_max_values > ENUMERATE_MAX:
            out.append(
                error(
                    "SF17",
                    f,
                    "/spec/limits",
                    f"limits stay within maxRows {QUERY_MAX_ROWS} and enumerateMaxValues {ENUMERATE_MAX}",
                )
            )
        if any(d.untrusted for d in s.dimensions):
            for tool in ix.tools.values():
                impl = tool.spec.implementation
                if (
                    impl.type == "semantic"
                    and impl.model_ref.split("@")[0] == model.id
                    and impl.operation in ("values", "query")
                    and tool.spec.output_trust != "untrusted"
                ):
                    out.append(
                        error(
                            "SF17",
                            tool.file,
                            "/spec/outputTrust",
                            "an untrusted dimension makes the values and query tools outputTrust: untrusted",
                        )
                    )
        queries = bundle.verified_queries.get(model.id, [])
        if len(queries) > MAX_VERIFIED:
            out.append(error("SF17", f, "/spec/verifiedQueries", f"at most {MAX_VERIFIED} verified queries"))
        seen_ids: set[str] = set()
        seen_questions: dict[str, str] = {}
        qualified = {f"{s.connection.view}.{n}" for n in names}
        for n, q in enumerate(queries):
            where = s.verified_queries or f
            base = f"/{n}"
            if q.id in seen_ids:
                out.append(error("SF17", where, base, f"verified query id {q.id!r} repeats"))
            seen_ids.add(q.id)
            if not q.questions:
                out.append(error("SF17", where, base, f"{q.id}: at least one question"))
            if not q.verified_by:
                out.append(error("SF17", where, base, f"{q.id}: verifiedBy names the person who checked it"))
            if not q.verified_at:
                out.append(error("SF17", where, base, f"{q.id}: verifiedAt is a date"))
            for question in q.questions:
                key = fold(question)
                if key in seen_questions:
                    out.append(
                        error(
                            "SF17",
                            where,
                            base,
                            f"{q.id}: question {question!r} is already used after folding",
                        )
                    )
                seen_questions[key] = q.id
            if validator is not None:
                for e in validator.iter_errors(q.query):
                    out.append(
                        error(
                            "SF17",
                            where,
                            base,
                            f"{q.id}: query {'/'.join(map(str, e.path))}: {e.message[:120]}",
                        )
                    )
            for member in query_members(q.query):
                if member not in qualified:
                    out.append(
                        error("SF17", where, base, f"{q.id}: member {member!r} is not declared by the model")
                    )
            for p in q.parameters:
                if p not in ("date_range", "compare_date_range") and p not in qualified and p not in dims:
                    out.append(
                        error(
                            "SF17",
                            where,
                            base,
                            f"{q.id}: parameter {p!r} is date_range, compare_date_range or a dimension",
                        )
                    )
    return out


def rule_SF18(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A pushed source says how its permissions map to ours; no tenant principal reads confidential data."""
    out = []
    for src in env.ix.sources.values():
        s, f = src.spec, src.file
        if s.loader.type == "push":
            if s.acl_sync is None:
                out.append(error("SF18", f, "/spec/aclSync", "a push source declares aclSync"))
            else:
                if not 1 <= s.acl_sync.max_age_hours <= 168:
                    out.append(
                        error("SF18", f, "/spec/aclSync/maxAgeHours", "maxAgeHours is between 1 and 168")
                    )
                froms: set[str] = set()
                for n, e in enumerate(s.acl_sync.principal_map):
                    if not e.to.startswith(_FIRST_PARTY_PRINCIPALS):
                        out.append(
                            error(
                                "SF18",
                                f,
                                f"/spec/aclSync/principalMap/{n}/to",
                                "a mapped principal is role: or group:",
                            )
                        )
                    if e.from_ in froms:
                        out.append(
                            error(
                                "SF18",
                                f,
                                f"/spec/aclSync/principalMap/{n}/from",
                                f"{e.from_!r} is mapped twice",
                            )
                        )
                    froms.add(e.from_)
            if s.default_acl is not None or s.document_acl is not None:
                out.append(
                    error(
                        "SF18",
                        f,
                        "/spec/defaultAcl",
                        "a push source has no defaultAcl or documentAcl: each document brings its own",
                    )
                )
            if s.classification is None:
                out.append(error("SF18", f, "/spec/classification", "a push source sets classification"))
        if s.contact is not None and len(s.contact) > 120:
            out.append(error("SF18", f, "/spec/contact", "contact is at most 120 characters"))
        acls = [("/spec/defaultAcl", s.classification, s.default_acl or [])]
        acls += [
            (f"/spec/documentAcl/{n}", r.classification or s.classification, r.acl)
            for n, r in enumerate(s.document_acl or [])
        ]
        for path, cls, acl in acls:
            if cls in ("confidential", "restricted") and any(p.startswith("tenant:") for p in acl):
                out.append(error("SF18", f, path, f"a {cls} source never gives a tenant: principal access"))
    return out


def rule_SF19(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A plan intent offers the planner 2 to 12 read-only capabilities; only it has plan examples."""
    ix, out = env.ix, []
    for intent in ix.intents.values():
        s = intent.spec
        if s.strategy != "plan":
            if s.plan_examples:
                out.append(
                    error("SF19", intent.file, "/spec/planExamples", "planExamples only with strategy: plan")
                )
            continue
        if not 2 <= len(s.capabilities) <= 12:
            out.append(
                error(
                    "SF19",
                    intent.file,
                    "/spec/capabilities",
                    f"a plan intent lists 2 to 12 capabilities; there are {len(s.capabilities)}",
                )
            )
        for n, cid in enumerate(s.capabilities):
            cap = ix.caps.get(cid)
            if cap is None:
                continue
            path = f"/spec/capabilities/{n}"
            r = cap.spec.risk
            if r.side_effect or tier_rank(r.tier) > tier_rank("R1"):
                out.append(error("SF19", intent.file, path, f"{cid} is not read-only at tier R0 or R1"))
            if cap.spec.execution_type == "workflow":
                out.append(
                    error("SF19", intent.file, path, f"{cid} is a workflow: a model sequences only reads")
                )
    return out


def rule_SF20(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A tier R3 write can be repeated safely or looked up."""
    return [
        error("SF20", c.file, "/spec/risk/idempotent", "a tier R3 write is idempotent or declares reconcile")
        for c in env.ix.caps.values()
        if c.spec.risk.side_effect
        and c.spec.risk.tier == "R3"
        and not c.spec.risk.idempotent
        and c.spec.reconcile is None
    ]


def rule_SF21(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """The requester's confirmation is skipped only for a reversible tier R2 capability."""
    return [
        error(
            "SF21",
            c.file,
            "/spec/confirmation/mode",
            "confirmation.mode never is for a reversible tier R2 capability only",
        )
        for c in env.ix.caps.values()
        if c.spec.confirmation.mode == "never" and not (c.spec.risk.tier == "R2" and c.spec.risk.reversible)
    ]


_PRINCIPAL_OK = re.compile(r"^(?:role|group|user):.+")


def _check_escalation(esc: Any, expiry: int, file: str, base: str, out: list[Issue]) -> None:
    if not 300 <= esc.after_seconds <= expiry:
        out.append(
            error(
                "SF22", file, f"{base}/afterSeconds", f"afterSeconds is between 300 and the expiry ({expiry})"
            )
        )
    for p in esc.principals:
        if not _PRINCIPAL_OK.match(p):
            out.append(error("SF22", file, f"{base}/principals", f"{p!r} starts role:, group: or user:"))


def rule_SF22(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Approval routes, escalation and acknowledgements are well formed."""
    ix = env.ix
    # An unknown operator is refused by the route model itself, under this rule's id.
    out = [i for i in bundle.load_issues if i.rule == "SF22"]
    for cap in ix.caps.values():
        ap, f = cap.spec.approval, cap.file
        c_in, _ = ix.cap_schemas(cap)
        expiry = ap.expiry_seconds or MAX_APPROVAL_EXPIRY
        if len(ap.routes) > 8:
            out.append(error("SF22", f, "/spec/approval/routes", "at most 8 routes"))
        for p in ap.approver_principals:
            if not _PRINCIPAL_OK.match(p):
                out.append(
                    error(
                        "SF22", f, "/spec/approval/approverPrincipals", f"{p!r} starts role:, group: or user:"
                    )
                )
        for n, route in enumerate(ap.routes):
            base = f"/spec/approval/routes/{n}"
            last = n == len(ap.routes) - 1
            if last and route.when:
                out.append(
                    error("SF22", f, f"{base}/when", "the last route has no when: a route must always match")
                )
            if not last and not route.when:
                out.append(error("SF22", f, f"{base}/when", "only the last route may be unconditional"))
            if not 1 <= route.min_approvals <= 3:
                out.append(error("SF22", f, f"{base}/minApprovals", "minApprovals is 1 to 3"))
            for p in route.approver_principals:
                if not _PRINCIPAL_OK.match(p):
                    out.append(
                        error("SF22", f, f"{base}/approverPrincipals", f"{p!r} starts role:, group: or user:")
                    )
            for k, cond in enumerate(route.when):
                if c_in is not None and at_path(c_in, cond.argument) is None:
                    out.append(
                        error(
                            "SF22",
                            f,
                            f"{base}/when/{k}/argument",
                            f"{cond.argument!r} is not in the input schema",
                        )
                    )
            if route.escalation is not None:
                _check_escalation(route.escalation, expiry, f, f"{base}/escalation", out)
        if ap.escalation is not None:
            _check_escalation(ap.escalation, expiry, f, "/spec/approval/escalation", out)
        if len(ap.acknowledgements) > 5:
            out.append(error("SF22", f, "/spec/approval/acknowledgements", "at most 5 acknowledgements"))
        for n, a in enumerate(ap.acknowledgements):
            if len(a) > 200:
                out.append(
                    error(
                        "SF22",
                        f,
                        f"/spec/approval/acknowledgements/{n}",
                        "an acknowledgement is at most 200 characters",
                    )
                )
    return out


_ARGS_REF = re.compile(r"^\$args\.(.+)$")


def rule_SF23(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """`reconcile` names a read-only lookup that says whether the write happened."""
    ix, out = env.ix, []
    for cap in ix.caps.values():
        rec = cap.spec.reconcile
        if rec is None:
            continue
        f, base = cap.file, "/spec/reconcile"
        look = ix.caps.get(rec.capability)
        if look is None:
            continue
        r = look.spec.risk
        if look.spec.execution_type != "tool" or r.side_effect or tier_rank(r.tier) > tier_rank("R1"):
            out.append(
                error(
                    "SF23",
                    f,
                    f"{base}/capability",
                    f"{look.id} is a read-only tool capability of tier R0 or R1",
                )
            )
        l_in, l_out = ix.cap_schemas(look)
        _, my_out = ix.cap_schemas(cap)
        if l_out is not None:
            found = props(l_out).get("found")
            output = props(l_out).get("output")
            if found is None or types_of(found, l_out) != {"boolean"}:
                out.append(
                    error("SF23", f, f"{base}/capability", f"the output of {look.id} has a boolean `found`")
                )
            if output is None or not _equals_or_null(output, l_out, my_out):
                out.append(
                    error(
                        "SF23",
                        f,
                        f"{base}/capability",
                        f"the `output` of {look.id} is this capability's output schema or null",
                    )
                )
        my_in, _ = ix.cap_schemas(cap)
        for key, value in rec.input.items():
            if isinstance(value, str) and value.startswith("$"):
                m = _ARGS_REF.match(value)
                if value != "$ctx.idempotency_key" and (
                    m is None or (my_in is not None and at_path(my_in, m.group(1)) is None)
                ):
                    out.append(
                        error(
                            "SF23",
                            f,
                            f"{base}/input/{key}",
                            f"{value!r} is a literal, $ctx.idempotency_key or $args.<path> of the input",
                        )
                    )
        missing = [n for n in required(l_in) if n not in rec.input]
        if missing:
            out.append(
                error("SF23", f, f"{base}/input", f"required inputs of {look.id} are not covered: {missing}")
            )
    return out


def _equals_or_null(node: Any, root: Any, expected: Any) -> bool:
    node = deref(node, root)
    if expected is None:
        return True
    if canonical(_strip_schema_key(node)) == canonical(_strip_schema_key(expected)):
        return True
    alts = node.get("anyOf") if isinstance(node, dict) else None
    if isinstance(alts, list):
        non_null = [a for a in alts if types_of(a, root) != {"null"}]
        return len(non_null) == 1 and canonical(_strip_schema_key(deref(non_null[0], root))) == canonical(
            _strip_schema_key(expected)
        )
    return types_of(node, root) == {"null"}


def _strip_schema_key(schema: Any) -> Any:
    return {k: v for k, v in schema.items() if k != "$schema"} if isinstance(schema, dict) else schema


def rule_SF24(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A compensation runs without a new approval, so it is held to what it may undo and what it may use."""
    ix, out = env.ix, []
    for wf in ix.workflows.values():
        for n, step in enumerate(wf.spec.steps):
            comp = step.compensation
            if comp is None:
                continue
            base = f"/spec/steps/{n}/compensation"
            ccap, scap = ix.caps.get(comp.capability), ix.caps.get(step.capability)
            if ccap is not None and scap is not None:
                if step.capability not in ccap.spec.risk.undoes:
                    out.append(
                        error(
                            "SF24",
                            wf.file,
                            f"{base}/capability",
                            f"{ccap.id} does not list {step.capability} under risk.undoes",
                        )
                    )
                if tier_rank(ccap.spec.risk.tier) > tier_rank(scap.spec.risk.tier):
                    out.append(
                        error(
                            "SF24",
                            wf.file,
                            f"{base}/capability",
                            "a compensation is not of a higher tier than the step it undoes",
                        )
                    )
            for key, value in comp.input.items():
                for ref in _flatten_strings(value):
                    if "${" not in ref:
                        continue
                    m = STEP_REF.match(ref)
                    if m is not None and m.group(1) != step.id:
                        out.append(
                            error(
                                "SF24",
                                wf.file,
                                f"{base}/input/{key}",
                                f"{ref}: a compensation uses only workflow input and its own step's output",
                            )
                        )
    return out


def _flatten_strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _flatten_strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _flatten_strings(v)


def rule_SF25(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """What an agent may propose: few, routable, not agents, described in a sentence, never also callable."""
    ix, out = env.ix, []
    for agent in ix.agents.values():
        mp = agent.spec.may_propose
        if len(mp) > 5:
            out.append(error("SF25", agent.file, "/spec/mayPropose", "at most 5 entries"))
        for n, cid in enumerate(mp):
            path = f"/spec/mayPropose/{n}"
            if cid in agent.spec.allowed_capabilities:
                out.append(
                    error(
                        "SF25",
                        agent.file,
                        path,
                        f"{cid} is also in allowedCapabilities: proposed, never called",
                    )
                )
            cap = ix.caps.get(cid)
            if cap is None:
                continue
            if not cap.spec.routable:
                out.append(error("SF25", agent.file, path, f"{cid} is not routable"))
            if cap.spec.execution_type == "agent":
                out.append(error("SF25", agent.file, path, f"{cid} is an agent capability"))
            if tier_rank(cap.spec.risk.tier) > tier_rank("R3"):
                out.append(error("SF25", agent.file, path, f"{cid} is above tier R3"))
            if not (cap.spec.proposal and cap.spec.proposal.summary_template):
                out.append(error("SF25", agent.file, path, f"{cid} declares proposal.summaryTemplate"))
    return out


def rule_SF26(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """An idempotent write's tool says how a repeat is harmless, in exactly one way."""
    ix, out = env.ix, []
    for cap in ix.caps.values():
        r = cap.spec.risk
        if not (r.side_effect and r.idempotent):
            continue
        tool = ix.tool_of(cap)
        if tool is None:
            continue
        idem = tool.spec.idempotency
        if not tool.spec.idempotent:
            out.append(
                error(
                    "SF26", cap.file, "/spec/risk/idempotent", f"{tool.id} does not declare idempotent: true"
                )
            )
        if idem.supported == idem.natural:
            out.append(
                error(
                    "SF26",
                    tool.file,
                    "/spec/idempotency",
                    "declare exactly one of idempotency.supported and idempotency.natural",
                )
            )
    return out


def _tool_hosts(env: RuleEnv, tool: Entry[Any]) -> list[str]:
    hosts = list(tool.spec.connector.egress.allowed_hosts)
    impl = tool.spec.implementation
    if impl.type == "mcp":
        server = env.ix.servers.get(impl.server_ref.split("@")[0])
        if server is not None:
            hosts.append(_host_of(server.spec.url))
    return hosts


def rule_SF27(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A capability over a tool that can reach outside the enterprise says so."""
    ix, out = env.ix, []
    for cap in ix.caps.values():
        tool = ix.tool_of(cap)
        if tool is None or cap.spec.risk.external_communication:
            continue
        hosts = _tool_hosts(env, tool)
        if hosts and is_external(hosts, env.internal_hosts):
            out.append(
                error(
                    "SF27",
                    cap.file,
                    "/spec/risk/externalCommunication",
                    f"{tool.id} can reach a host outside the enterprise: declare externalCommunication: true",
                )
            )
    return out


def rule_SF28(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A trusted source says why, in a sentence a reviewer can read."""
    out = []
    for src in env.ix.sources.values():
        s = src.spec
        if not s.trusted:
            continue
        if not 20 <= len((s.trust_basis or "").strip()) <= 300:
            out.append(
                error(
                    "SF28",
                    src.file,
                    "/spec/trustBasis",
                    "trusted: true needs a trustBasis of 20 to 300 characters",
                )
            )
        if s.loader.type != "local_files":
            env.info.append(
                f"{src.id}: trusted: true takes effect only where a tenant lists it in guards.trusted_sources"
            )
    return out


def rule_SF29(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """`boundedOutput` is for a read whose whole answer is a choice among listed values."""
    ix, out = env.ix, []
    for cap in ix.caps.values():
        r = cap.spec.risk
        if not r.bounded_output:
            continue
        f, path = cap.file, "/spec/risk/boundedOutput"
        if r.side_effect:
            out.append(error("SF29", f, path, "boundedOutput is only for a capability without a side effect"))
        if cap.spec.execution_type not in ("tool", "agent"):
            out.append(error("SF29", f, path, "boundedOutput is only for a tool or agent capability"))
        _, c_out = ix.cap_schemas(cap)
        if c_out is None or not is_closed_schema(c_out):
            out.append(
                error(
                    "SF29",
                    f,
                    "/spec/outputSchema",
                    "boundedOutput needs a closed output schema: booleans, short enums, small integers",
                )
            )
    return out


def rule_SF30(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """The identifier shapes a pack declares are safe to run over every log line."""
    ix, out = env.ix, list[Issue]()
    spec = ix.pack_spec
    if spec is None or spec.data_protection is None:
        return out
    ids, f = spec.data_protection.identifiers, ix.pack_file
    if len(ids) > 20:
        out.append(error("SF30", f, "/spec/dataProtection/identifiers", "at most 20 identifiers"))
    seen: set[str] = set()
    for n, ident in enumerate(ids):
        base = f"/spec/dataProtection/identifiers/{n}"
        if not re.match(r"^[a-z][a-z0-9_]*$", ident.id) or ident.id in seen:
            out.append(
                error("SF30", f, f"{base}/id", f"{ident.id!r} is unique and matches ^[a-z][a-z0-9_]*$")
            )
        seen.add(ident.id)
        if not (ident.label or "").strip() or not (ident.owner or "").strip():
            out.append(error("SF30", f, base, "an identifier has a label and an owner"))
        if not 1 <= len(ident.examples) <= 5:
            out.append(error("SF30", f, f"{base}/examples", "1 to 5 examples"))
        try:
            compiled = compile_pattern(ident.pattern)
        except PatternError as exc:
            out.append(error("SF30", f, f"{base}/pattern", str(exc)))
            continue
        width = min_width(ident.pattern)
        if width is None or width < 6:
            out.append(
                error("SF30", f, f"{base}/pattern", "the pattern matches something shorter than 6 characters")
            )
        for ex in ident.examples:
            if compiled.fullmatch(ex) is None:
                out.append(
                    error("SF30", f, f"{base}/examples", f"the pattern does not match the whole of {ex!r}")
                )
    return out


def rule_SF31(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """A tool that acts with a credential of its own says what that credential can reach and why anyone
    who may call it may have that reach."""
    ix, out = env.ix, []
    uses: dict[str, list[str]] = {}
    for cap in ix.caps.values():
        tool = ix.tool_of(cap)
        if tool is not None:
            uses.setdefault(tool.id, []).append(cap.id)
    for tool in ix.tools.values():
        a = tool.spec.connector.auth
        path = "/spec/connector/auth/sharedAccessBasis"
        if a.mode in ("api_key", "oauth_client_credentials"):
            basis = (a.shared_access_basis or "").strip()
            if not 20 <= len(basis) <= 300:
                out.append(
                    error(
                        "SF31", tool.file, path, f"{a.mode} needs a sharedAccessBasis of 20 to 300 characters"
                    )
                )
            else:
                env.info.append(
                    f"{tool.id}: {basis} (capabilities: {', '.join(sorted(uses.get(tool.id, []))) or 'none'})"
                )
        elif a.shared_access_basis is not None:
            out.append(
                error(
                    "SF31",
                    tool.file,
                    path,
                    f"sharedAccessBasis is only for api_key and oauth_client_credentials, not {a.mode}",
                )
            )
    return out


def rule_SF32(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """Every secret reference of a pack is `secret://pack.<this pack's id>/<name>` (04 §9.5): a pack reads no
    credential but its own. The references are a tool's `secrets` values, and `auth.secret` where a manifest
    writes a reference there rather than the name of one of its `secrets`."""
    ix, out = env.ix, []
    own = pack_scope(ix.pack_id)

    def check(file: str, path: str, ref: str) -> None:
        try:
            scope = parse_secret_ref(ref).scope
        except ValueError:
            out.append(error("SF32", file, path, "not a secret reference: secret://pack.<pack id>/<name>"))
            return
        if scope != own:
            out.append(
                error(
                    "SF32", file, path, f"the scope {scope!r} is not this pack's; a pack names only {own!r}"
                )
            )

    for tool in ix.tools.values():
        for name, ref in sorted(tool.spec.secrets.items()):
            check(tool.file, f"/spec/secrets/{name}", ref)
        secret = tool.spec.connector.auth.secret
        if secret is not None and secret.startswith("secret:"):
            check(tool.file, "/spec/connector/auth/secret", secret)
    for server in ix.servers.values():
        secret = server.spec.auth.secret
        if secret is not None and secret.startswith("secret:"):
            check(server.file, "/spec/auth/secret", secret)
    return out


_POLICY_SCALARS = frozenset({"boolean", "integer", "number"})
_POLICY_FORMATS = frozenset({"date", "date-time", "uuid"})
MAX_POLICY_STRING = 256


def _policy_argument_problem(node: Any, root: Schema) -> str | None:
    """Why a property may not be read by policy, or None when it may: a boolean, an integer, a number, or a
    string bounded by an `enum`, a `const`, a `format` of date, date-time or uuid, or a `maxLength` of at most
    256. `null` may stand beside any of them."""
    s = deref(node, root)
    if not isinstance(s, Mapping):
        return "its schema is not a mapping"
    types = types_of(s, root) - {"null"}
    if "enum" in s or "const" in s:
        values = s["enum"] if isinstance(s.get("enum"), list) else [s.get("const")]
        if all(v is None or isinstance(v, str | int | float | bool) for v in values) and types <= (
            _POLICY_SCALARS | {"string"}
        ):
            return None
        return "its enum or const holds more than scalars"
    if not types:
        return "it declares no type"
    if types <= _POLICY_SCALARS:
        return None
    if types != {"string"}:
        shown = "/".join(sorted(types))
        return f"it is {shown}; policy reads a boolean, an integer, a number or a bounded string"
    if s.get("format") in _POLICY_FORMATS:
        return None
    limit = s.get("maxLength")
    if isinstance(limit, int) and not isinstance(limit, bool) and limit <= MAX_POLICY_STRING:
        return None
    return (
        "a string needs an enum, a const, a format of date, date-time or uuid, "
        f"or a maxLength of at most {MAX_POLICY_STRING}"
    )


def rule_SF33(bundle: PackBundle, env: RuleEnv) -> list[Issue]:
    """What policy reads of a call (`authorization.policyArguments`) is a handful of facts about it — stored
    with every decision and shown to whoever reviews one (04 §4.4) — never its payload: each name is a
    property of the input schema that is a boolean, an integer, a number, or a bounded string."""
    ix, out = env.ix, []
    for cap in ix.caps.values():
        names = cap.spec.authorization.policy_arguments
        if not names:
            continue
        schema, _ = ix.cap_schemas(cap)
        declared = props(schema) if schema is not None else {}
        for n, name in enumerate(names):
            path = f"/spec/authorization/policyArguments/{n}"
            if name not in declared:
                out.append(error("SF33", cap.file, path, f"{name!r} is not a property of the input schema"))
                continue
            problem = _policy_argument_problem(declared[name], schema or {})
            if problem is not None:
                out.append(error("SF33", cap.file, path, f"{name!r}: {problem}"))
    return out


RULES: list[Rule] = [
    ("SF1", rule_SF1),
    ("SF2", rule_SF2),
    ("SF3", rule_SF3),
    ("SF4", rule_SF4),
    ("SF5", rule_SF5),
    ("SF6", rule_SF6),
    ("SF7", rule_SF7),
    ("SF8", rule_SF8),
    ("SF9", rule_SF9),
    ("SF10", rule_SF10),
    ("SF11", rule_SF11),
    ("SF12", rule_SF12),
    ("SF13", rule_SF13),
    ("SF14", rule_SF14),
    ("SF15", rule_SF15),
    ("SF16", rule_SF16),
    ("SF17", rule_SF17),
    ("SF18", rule_SF18),
    ("SF19", rule_SF19),
    ("SF20", rule_SF20),
    ("SF21", rule_SF21),
    ("SF22", rule_SF22),
    ("SF23", rule_SF23),
    ("SF24", rule_SF24),
    ("SF25", rule_SF25),
    ("SF26", rule_SF26),
    ("SF27", rule_SF27),
    ("SF28", rule_SF28),
    ("SF29", rule_SF29),
    ("SF30", rule_SF30),
    ("SF31", rule_SF31),
    ("SF32", rule_SF32),
    ("SF33", rule_SF33),
]
