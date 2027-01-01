"""Failing mutations for the safety rules SF1-SF33."""

from typing import Any

from aep.common.hosts import DeploymentHosts
from tests.unit.rules_support import (
    DELETE,
    DEP_CAPABILITY,
    KNOW_POL,
    KNOW_PUSH,
    MIN_CAP,
    MIN_ENTITY,
    MIN_INTENT,
    MIN_TOOL,
    Case,
    call,
    case,
    dependency,
    edit,
    registered,
    unreadable,
    write,
    write_yaml,
)

WF = "workflows/promise-flow.yaml"
CREATE = "capabilities/promise-create.yaml"
CANCEL = "capabilities/promise-cancel.yaml"
NOTE = "capabilities/note-add.yaml"
NOTE_TOOL = "tools/note-add.yaml"
RECORD = "capabilities/promise-record.yaml"
ADVISOR = "agents/case-advisor.yaml"
SEM = "semantic/collections-metrics.yaml"
VERIFIED = "semantic/collections-verified.yaml"
Q_TOOL = "tools/metrics-query.yaml"
D_TOOL = "tools/metrics-describe.yaml"
ASK_AGENT = "agents/metrics-analyst.yaml"
MIN_OUT = "schemas/weather-current-output.json"
MIN_TOOL_OUT = "schemas/weather-provider-output.json"

PUSH = KNOW_PUSH
OTHER_HOSTS = DeploymentHosts(first_party_hosts=["api", "cube"], internal_hosts=["localhost", "10.0.0.5"])


MIN_CAP_IN = "schemas/weather-current-input.json"


def _policy_reads(*names: str, **props: Any):  # type: ignore[no-untyped-def]
    """valid_minimal's capability with `policyArguments` set to `names`, and `props` added to its input."""

    def apply(b: Any) -> None:
        edit(MIN_CAP, **{"spec.authorization.policyArguments": list(names)})(b)
        if props:
            call(MIN_CAP_IN, lambda d: d["properties"].update(props))(b)

    return apply


def _tool_in(**props: Any):  # type: ignore[no-untyped-def]
    return call("schemas/weather-provider-input.json", lambda d: d["properties"].update(props))


def _lookup_pack(**over: Any):  # type: ignore[no-untyped-def]
    """Adds, to valid_minimal, a lookup entity type over a search capability, with `over` changed in it."""

    def apply(b: Any) -> None:
        in_s = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "additionalProperties": False,
            "required": ["q"],
            "properties": {"q": {"type": "string"}},
        }
        item = {
            "type": "object",
            "additionalProperties": False,
            "required": ["station_id", "name"],
            "properties": {"station_id": {"type": "string"}, "name": {"type": "string"}},
        }
        out_s = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "additionalProperties": False,
            "required": ["items"],
            "properties": {"items": {"type": "array", "items": item}},
        }
        b.write_json("schemas/stations-in.json", in_s).write_json("schemas/stations-out.json", out_s)
        tool = {
            "apiVersion": "aep.platform/v1",
            "kind": "Tool",
            "metadata": {
                "id": "weather_provider.stations",
                "version": "1.0.0",
                "owner": "o",
                "title": "Stations",
                "description": "d",
            },
            "spec": {
                "implementation": {
                    "type": "http",
                    "method": "GET",
                    "urlTemplate": "http://api:8000/stations",
                    "query": {"q": "{q}"},
                },
                "inputSchema": "schemas/stations-in.json",
                "outputSchema": "schemas/stations-out.json",
                "permission": "weather.read",
                "sideEffect": over.get("side_effect", False),
                "idempotent": True,
                "riskTier": over.get("tier", "R0"),
                "connector": {
                    "identity": "connector.weather",
                    "auth": {"mode": "none"},
                    "egress": {"allowedHosts": ["api:8000"]},
                },
            },
        }
        cap = {
            "apiVersion": "aep.platform/v1",
            "kind": "Capability",
            "metadata": {
                "id": "weather.stations.search",
                "version": "1.0.0",
                "owner": "o",
                "title": "Stations",
                "description": "d",
            },
            "spec": {
                "domain": "weather",
                "executionType": "tool",
                "routable": False,
                "implementation": {"toolRef": "weather_provider.stations@1"},
                "inputSchema": "schemas/stations-in.json",
                "outputSchema": "schemas/stations-out.json",
                "authorization": {"permission": "weather.read"},
                "risk": {
                    "tier": over.get("tier", "R0"),
                    "sideEffect": over.get("side_effect", False),
                    "idempotent": True,
                },
                "approval": {"mode": "none"},
                "response": {"mode": "passthrough"},
            },
        }
        entity = {
            "apiVersion": "aep.platform/v1",
            "kind": "EntityType",
            "metadata": {
                "id": "weather.station",
                "version": "1.0.0",
                "owner": "o",
                "title": "Station",
                "description": "d",
            },
            "spec": {
                "extractor": "lookup",
                "lookup": {
                    "capability": "weather.stations.search",
                    "queryArgument": over.get("arg", "q"),
                    "resultsPath": over.get("path", "/items"),
                    "valueField": "station_id",
                    "labelField": "name",
                    "maxOptions": over.get("max", 5),
                },
                "mentionPatterns": ["\\bstation\\s+(?P<value>[\\w\\s]{2,30}?)(?:[?.!]|$)"],
            },
        }
        b.write_yaml("tools/stations.yaml", tool).write_yaml("capabilities/stations.yaml", cap).write_yaml(
            "entities/station.yaml", entity
        )
        if over.get("side_effect"):
            b.mutate(
                "tools/stations.yaml",
                lambda d: (
                    d["spec"]["idempotency"].update(natural=True)
                    if "idempotency" in d["spec"]
                    else d["spec"].update(idempotency={"natural": True})
                ),
            )

    return apply


def _bounded(properties: dict[str, Any], *, required: list[str] | None = None, **root: Any):  # type: ignore[no-untyped-def]
    """Turns valid_minimal's capability into a bounded one over a tool whose output is the given schema."""
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": required if required is not None else list(properties),
        "properties": properties,
    }
    schema.update(root)

    def apply(b: Any) -> None:
        b.write_json(MIN_OUT, schema).write_json(MIN_TOOL_OUT, schema)

        def to_passthrough(d: Any) -> None:
            d["spec"]["response"] = {"mode": "passthrough"}
            d["spec"]["risk"]["boundedOutput"] = True

        b.mutate(MIN_CAP, to_passthrough)

    return apply


def _bounded_case(name: str, properties: dict[str, Any], *, also: tuple[str, ...] = (), **kw: Any) -> Case:
    return case(name, "SF29", "valid_minimal", _bounded(properties, **kw), also=also)


def _mcp_pack(url: str):  # type: ignore[no-untyped-def]
    def apply(b: Any) -> None:
        server = {
            "apiVersion": "aep.platform/v1",
            "kind": "McpServer",
            "metadata": {
                "id": "weather.docs_server",
                "version": "1.0.0",
                "owner": "o",
                "title": "Docs",
                "description": "d",
            },
            "spec": {
                "transport": "streamable_http",
                "url": url,
                "protocolVersion": "2026-07-28",
                "auth": {"mode": "none"},
                "tools": [{"name": "search", "descriptorHash": "sha256:00"}],
            },
        }
        tool = {
            "apiVersion": "aep.platform/v1",
            "kind": "Tool",
            "metadata": {
                "id": "weather_provider.docs",
                "version": "1.0.0",
                "owner": "o",
                "title": "Docs",
                "description": "d",
            },
            "spec": {
                "implementation": {
                    "type": "mcp",
                    "serverRef": "weather.docs_server@1",
                    "toolName": "search",
                    "descriptorHash": "sha256:00",
                },
                "inputSchema": "schemas/weather-provider-input.json",
                "outputSchema": "schemas/weather-provider-output.json",
                "permission": "weather.read",
                "sideEffect": False,
                "idempotent": True,
                "riskTier": "R0",
                "outputTrust": "untrusted",
                "connector": {
                    "identity": "connector.weather",
                    "auth": {"mode": "none"},
                    "egress": {"allowedHosts": []},
                },
            },
        }
        cap = {
            "apiVersion": "aep.platform/v1",
            "kind": "Capability",
            "metadata": {
                "id": "weather.docs.search",
                "version": "1.0.0",
                "owner": "o",
                "title": "Docs",
                "description": "d",
            },
            "spec": {
                "domain": "weather",
                "executionType": "tool",
                "routable": False,
                "implementation": {"toolRef": "weather_provider.docs@1"},
                "inputSchema": "schemas/weather-current-input.json",
                "outputSchema": "schemas/weather-current-output.json",
                "authorization": {"permission": "weather.read"},
                "risk": {"tier": "R0", "idempotent": True},
                "approval": {"mode": "none"},
                "response": {"mode": "passthrough"},
            },
        }
        b.write_yaml("mcp/docs.yaml", server).write_yaml("tools/docs.yaml", tool).write_yaml(
            "capabilities/docs.yaml", cap
        )

    return apply


def _sem_member_flood(n: int):  # type: ignore[no-untyped-def]
    return call(SEM, lambda d: d["spec"]["measures"].extend({"name": f"extra_{i}"} for i in range(n)))


def _identifiers(*idents: dict[str, Any]):  # type: ignore[no-untyped-def]
    return edit("pack.yaml", **{"spec.dataProtection": {"identifiers": list(idents)}})


def _ident(pattern: str, examples: list[str], i: str = "po_number") -> dict[str, Any]:
    return {
        "id": i,
        "label": "purchase order number",
        "pattern": pattern,
        "examples": examples,
        "owner": "procurement-data-owner",
    }


def _api_key(basis: str | None, mode: str = "api_key"):  # type: ignore[no-untyped-def]
    auth: dict[str, Any] = {"mode": mode, "header": "X-Api-Key", "secret": "api_key"}
    if basis is not None:
        auth["sharedAccessBasis"] = basis
    return edit("tools/promise-find.yaml", **{"spec.connector.auth": auth})


GOOD_BASIS = "Read-only key for public observations; nothing in it is restricted to anyone."

CASES: list[Case] = [
    # SF1 -----------------------------------------------------------------------------------------
    case(
        "write-at-tier-r1",
        "SF1",
        "valid_minimal",
        edit(
            MIN_CAP, **{"spec.risk.sideEffect": True, "spec.risk.idempotent": False, "spec.risk.tier": "R1"}
        ),
    ),
    case(
        "write-neither-idempotent-reconcilable-nor-compensated",
        "SF1",
        "valid_action",
        edit(NOTE, **{"spec.risk.idempotent": False}),
    ),
    case(
        "uncompensated-and-no-reconcile-fails-with-sf20-too",
        "SF1",
        "valid_action",
        call(WF, lambda d: d["spec"]["steps"][1].pop("compensation")),
        edit(CREATE, **{"spec.reconcile": DELETE}),
        also=("SF20",),
    ),
    # SF2 -----------------------------------------------------------------------------------------
    case(
        "r3-without-a-summary-template",
        "SF2",
        "valid_action",
        edit(CREATE, **{"spec.approval.summaryTemplate": DELETE}),
    ),
    # SF3 -----------------------------------------------------------------------------------------
    case(
        "capability-below-its-tool",
        "SF3",
        "valid_action",
        edit("tools/case-read.yaml", **{"spec.riskTier": "R1"}),
    ),
    case("workflow-below-its-steps", "SF3", "valid_action", edit(RECORD, **{"spec.risk.tier": "R2"})),
    # SF4 -----------------------------------------------------------------------------------------
    case(
        "agent-allows-a-write",
        "SF4",
        "valid_action",
        edit(ADVISOR, **{"spec.allowedCapabilities": ["collections.case.read", "collections.note.add"]}),
    ),
    case(
        "agent-allows-an-agent",
        "SF4",
        "valid_semantic",
        edit(ASK_AGENT, **{"spec.allowedCapabilities.2": "collections.metrics.ask"}),
    ),
    case(
        "agent-allows-a-dependencys-agent",
        "SF4",
        "valid_semantic",
        dependency(),
        call(ASK_AGENT, lambda d: d["spec"]["allowedCapabilities"].append(DEP_CAPABILITY)),
        existing=registered("agent"),
    ),
    case(
        "agent-allows-a-dependencys-write",
        "SF4",
        "valid_semantic",
        dependency(),
        call(ASK_AGENT, lambda d: d["spec"]["allowedCapabilities"].append(DEP_CAPABILITY)),
        existing=registered("tool", sideEffect=True, tier="R2"),
    ),
    case(
        "agent-allows-a-dependencys-capability-that-cannot-be-read",
        "SF4",
        "valid_semantic",
        dependency(),
        call(ASK_AGENT, lambda d: d["spec"]["allowedCapabilities"].append(DEP_CAPABILITY)),
        existing=unreadable(),
    ),
    # SF5 -----------------------------------------------------------------------------------------
    case("max-steps-500", "SF5", "valid_semantic", edit(ASK_AGENT, **{"spec.limits.maxSteps": 500})),
    case("max-steps-0", "SF5", "valid_semantic", edit(ASK_AGENT, **{"spec.limits.maxSteps": 0})),
    case("max-tool-calls-0", "SF5", "valid_semantic", edit(ASK_AGENT, **{"spec.limits.maxToolCalls": 0})),
    case(
        "max-runtime-below-one",
        "SF5",
        "valid_semantic",
        edit(ASK_AGENT, **{"spec.limits.maxRuntimeSeconds": -5}),
    ),
    case("tool-timeout-zero", "SF5", "valid_minimal", edit(MIN_TOOL, **{"spec.timeoutSeconds": 0})),
    case(
        "long-term-memory", "SF5", "valid_semantic", edit(ASK_AGENT, **{"spec.memory.longTermMemory": True})
    ),
    case(
        "thirteen-allowed-capabilities",
        "SF5",
        "valid_semantic",
        edit(ASK_AGENT, **{"spec.allowedCapabilities": ["collections.metrics.describe"] * 13}),
    ),
    case(
        "tool-timeout-above-maximum", "SF5", "valid_minimal", edit(MIN_TOOL, **{"spec.timeoutSeconds": 500})
    ),
    case(
        "capability-timeout-above-maximum",
        "SF5",
        "valid_minimal",
        edit(MIN_CAP, **{"spec.limits.timeoutSeconds": 500}),
    ),
    case(
        "approval-expiry-above-seven-days",
        "SF5",
        "valid_action",
        edit(CREATE, **{"spec.approval.expirySeconds": 700000}),
        also=("SF22",),
    ),
    # SF6 -----------------------------------------------------------------------------------------
    case("property-named-sql", "SF6", "valid_minimal", _tool_in(sql={"type": "string"})),
    case(
        "description-says-arbitrary",
        "SF6",
        "valid_minimal",
        _tool_in(filter={"type": "string", "description": "An arbitrary filter"}),
    ),
    case(
        "uri-without-enum-or-pattern",
        "SF6",
        "valid_minimal",
        _tool_in(site={"type": "string", "format": "uri"}),
    ),
    # SF7 -----------------------------------------------------------------------------------------
    case(
        "placeholder-in-the-host",
        "SF7",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.implementation.urlTemplate": "http://{host}/x"}),
    ),
    case(
        "placeholder-in-the-scheme",
        "SF7",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.implementation.urlTemplate": "{scheme}://api/x"}),
    ),
    # SF8 -----------------------------------------------------------------------------------------
    case(
        "wildcard-only-host",
        "SF8",
        "valid_minimal",
        # The URL's host stays listed, so the case breaks SF8 and not SF7 as well.
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "*"]}),
        also=("SF27",),
    ),
    case(
        "private-address",
        "SF8",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "10.0.0.5"]}),
        internal_hosts=OTHER_HOSTS,
    ),
    case(
        "transaction-token-to-a-host-that-is-not-first-party",
        "SF8",
        "valid_action",
        edit(
            "tools/case-read.yaml", **{"spec.connector.egress.allowedHosts": ["api:8000", "billing.example"]}
        ),
        also=("SF27",),
    ),
    case(
        "host-entry-with-a-scheme",
        "SF8",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "https://api.example.com"]}),
        also=("SF27",),
    ),
    case(
        "host-entry-with-a-port-out-of-range",
        "SF8",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "api.example.com:99999"]}),
        also=("SF27",),
    ),
    case(
        "host-entry-with-an-empty-port",
        "SF8",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "api.example.com:"]}),
        also=("SF27",),
    ),
    case(
        "ipv6-entry-with-a-port-but-no-brackets-is-an-address",
        "SF8",
        "valid_minimal",
        # `fe80::1:8080` reads as one IPv6 address: a link-local one, which only a trusted pack may list.
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "fe80::1:8080"]}),
        also=("SF27",),
    ),
    case(
        "url-port-not-admitted-by-an-entry-without-one",
        "SF7",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api"]}),
    ),
    case(
        "url-port-other-than-the-entrys",
        "SF7",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8001"]}),
    ),
    case(
        "host-entry-with-a-path",
        "SF8",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "api.example.com/v1"]}),
        also=("SF27",),
    ),
    case(
        "wildcard-as-broad-as-a-public-suffix",
        "SF8",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "*.com"]}),
        also=("SF27",),
    ),
    case(
        "wildcard-inside-the-name",
        "SF8",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "a.*.example.org"]}),
        also=("SF27",),
    ),
    case(
        "wildcard-without-a-dot",
        "SF8",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "*example.org"]}),
        also=("SF27",),
    ),
    case(
        "url-host-not-listed",
        "SF7",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["cube"]}),
    ),
    case(
        "url-host-is-the-suffix-of-a-listed-pattern",
        "SF7",
        "valid_minimal",
        edit(
            MIN_TOOL,
            **{
                "spec.implementation.urlTemplate": "https://example.org/weather/{location}",
                "spec.connector.egress.allowedHosts": ["*.example.org"],
            },
        ),
        also=("SF27",),
    ),
    # SF10 ----------------------------------------------------------------------------------------
    case("empty-default-acl", "SF10", "valid_knowledge", edit(KNOW_POL, **{"spec.defaultAcl": []})),
    case(
        "local-source-with-acl-sync",
        "SF10",
        "valid_knowledge",
        edit(KNOW_POL, **{"spec.aclSync": {"maxAgeHours": 24}}),
    ),
    case(
        "local-source-with-docling", "SF10", "valid_knowledge", edit(KNOW_POL, **{"spec.parser": "docling"})
    ),
    case(
        "local-source-without-classification",
        "SF10",
        "valid_knowledge",
        edit(KNOW_POL, **{"spec.classification": DELETE}),
    ),
    # SF11 ----------------------------------------------------------------------------------------
    case(
        "lookbehind-is-refused",
        "SF11",
        "valid_minimal",
        edit(MIN_INTENT, **{"spec.patterns.0": "(?<=in )hanoi"}),
    ),
    case(
        "lookahead-is-refused",
        "SF11",
        "valid_minimal",
        edit(MIN_INTENT, **{"spec.patterns.0": "weather(?= in)"}),
    ),
    case(
        "backreference-is-refused",
        "SF11",
        "valid_minimal",
        edit(MIN_INTENT, **{"spec.patterns.0": "(\\w)\\1"}),
    ),
    case(
        "regex-extractor-pattern-is-refused-too",
        "SF11",
        "valid_plan",
        edit("entities/fiscal-quarter.yaml", **{"spec.pattern": "(?<=x)q(?P<value>[1-4])"}),
    ),
    case(
        "pattern-does-not-compile",
        "SF11",
        "valid_minimal",
        edit(MIN_INTENT, **{"spec.patterns.0": "(weather"}),
    ),
    case("pattern-too-long", "SF11", "valid_minimal", edit(MIN_INTENT, **{"spec.patterns.0": "a" * 501})),
    case(
        "twenty-one-patterns",
        "SF11",
        "valid_minimal",
        edit(MIN_INTENT, **{"spec.patterns": [f"word{n}" for n in range(21)]}),
    ),
    case(
        "mention-pattern-without-value-group",
        "SF11",
        "valid_minimal",
        edit(MIN_ENTITY, **{"spec.mentionPatterns.0": "\\bin\\s+[\\w]+"}),
    ),
    case(
        "six-mention-patterns",
        "SF11",
        "valid_minimal",
        edit(MIN_ENTITY, **{"spec.mentionPatterns": [f"\\bw{n}\\s+(?P<value>\\w+)" for n in range(6)]}),
    ),
    case(
        "intent-with-neither-patterns-nor-examples",
        "SF11",
        "valid_minimal",
        edit(MIN_INTENT, **{"spec.patterns": [], "spec.examples": []}),
        also=(),
    ),
    # SF12 ----------------------------------------------------------------------------------------
    case(
        "aws-key-in-a-prompt",
        "SF12",
        "valid_semantic",
        write(
            "prompts/analyst.md",
            "<!-- prompt: collections.metrics_analyst@1.0.0 -->\nUse key AKIAIOSFODNN7EXAMPLE to read.\n",
        ),
    ),
    case(
        "private-key-in-a-template",
        "SF12",
        "valid_minimal",
        write("templates/weather-current.md.j2", "{{ location }} -----BEGIN RSA PRIVATE KEY-----\n"),
    ),
    case(
        "credential-assignment-in-a-manifest",
        "SF12",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.secrets": {"password": "k3J9sd8fh2Lq0pZx7Vb1Nm4Rt6"}}),
        also=("SF32",),  # a value where a reference belongs is not a reference either
    ),
    # SF14 ----------------------------------------------------------------------------------------
    case(
        "retrieval-suite-without-forbidden-documents",
        "SF14",
        "valid_knowledge",
        call(
            "evaluations/datasets/retrieval-policies.jsonl",
            lambda rows: [r.update(forbidden_documents=[]) for r in rows],
        ),
    ),
    case(
        "routable-capability-without-a-routing-suite",
        "SF14",
        "valid_knowledge",
        lambda b: b.delete("evaluations/routing.yaml"),
    ),
    # SF15 ----------------------------------------------------------------------------------------
    case(
        "lookup-over-a-side-effecting-capability",
        "SF15",
        "valid_minimal",
        _lookup_pack(side_effect=True, tier="R2"),
        also=("SF1", "K12"),
    ),
    case("query-argument-missing", "SF15", "valid_minimal", _lookup_pack(arg="search")),
    case("results-path-is-not-an-array", "SF15", "valid_minimal", _lookup_pack(path="/total")),
    case("max-options-above-ten", "SF15", "valid_minimal", _lookup_pack(max=11)),
    # SF16 ----------------------------------------------------------------------------------------
    case(
        "semantic-tool-with-an-api-key",
        "SF16",
        "valid_semantic",
        edit(
            Q_TOOL,
            **{
                "spec.connector.auth": {
                    "mode": "api_key",
                    "header": "X-Api-Key",
                    "secret": "k",
                    "sharedAccessBasis": GOOD_BASIS,
                }
            },
        ),
    ),
    case(
        "semantic-tool-with-an-extra-host",
        "SF16",
        "valid_semantic",
        edit(Q_TOOL, **{"spec.connector.egress.allowedHosts": ["cube:4000", "api:8000"]}),
    ),
    case(
        "semantic-tool-without-the-models-port",
        "SF16",
        "valid_semantic",
        edit(Q_TOOL, **{"spec.connector.egress.allowedHosts": ["cube"]}),
    ),
    case(
        "semantic-tool-with-a-side-effect",
        "SF16",
        "valid_semantic",
        edit(Q_TOOL, **{"spec.sideEffect": True}),
    ),
    case(
        "semantic-tool-classification-below-the-model",
        "SF16",
        "valid_semantic",
        edit(Q_TOOL, **{"spec.dataClassification": "internal"}),
    ),
    case(
        "semantic-tool-declaring-a-schema",
        "SF16",
        "valid_semantic",
        edit(Q_TOOL, **{"spec.inputSchema": "schemas/ask-input.json"}),
    ),
    case(
        "groups-on-an-api-key-tool",
        "SF16",
        "valid_action",
        edit(
            "tools/case-read.yaml",
            **{
                "spec.connector.auth": {
                    "mode": "api_key",
                    "header": "X",
                    "secret": "k",
                    "sharedAccessBasis": GOOD_BASIS,
                    "groups": {
                        "match": "first",
                        "from": [{"group": "g", "permission": "collections.case.read"}],
                    },
                }
            },
        ),
    ),
    case(
        "describe-without-the-map-query-has",
        "SF16",
        "valid_semantic",
        edit(D_TOOL, **{"spec.connector.auth.groups": DELETE}),
    ),
    case(
        "visible-to-a-name-that-is-no-group",
        "SF16",
        "valid_semantic",
        edit(SEM, **{"spec.segments.0.visibleTo": ["nobody"]}),
    ),
    # SF17 ----------------------------------------------------------------------------------------
    case(
        "verified-query-names-an-undeclared-member",
        "SF17",
        "valid_semantic",
        edit(VERIFIED, **{"0.query.measures.0": "collections.nothing"}),
    ),
    case(
        "verified-query-without-verified-by",
        "SF17",
        "valid_semantic",
        edit(VERIFIED, **{"0.verifiedBy": DELETE}),
    ),
    case(
        "two-queries-share-a-folded-question",
        "SF17",
        "valid_semantic",
        edit(VERIFIED, **{"1.questions.0": "WHICH team has the  highest cure rate?"}),
    ),
    case(
        "aliases-on-a-search-dimension",
        "SF17",
        "valid_semantic",
        edit(SEM, **{"spec.dimensions.0.values": "search", "spec.dimensions.0.valueAliases": {"x": ["y"]}}),
    ),
    case(
        "untrusted-and-enumerated",
        "SF17",
        "valid_semantic",
        edit(SEM, **{"spec.dimensions.0.untrusted": True}),
        edit(Q_TOOL, **{"spec.outputTrust": "untrusted"}),
        edit("tools/metrics-values.yaml", **{"spec.outputTrust": "untrusted"}),
    ),
    case(
        "untrusted-dimension-with-a-trusted-query-tool",
        "SF17",
        "valid_semantic",
        call(
            SEM,
            lambda d: d["spec"]["dimensions"].append(
                {"name": "customer_name", "values": "search", "untrusted": True}
            ),
        ),
    ),
    case("sixty-one-members", "SF17", "valid_semantic", _sem_member_flood(55)),
    case(
        "parameter-that-is-not-a-dimension",
        "SF17",
        "valid_semantic",
        edit(VERIFIED, **{"0.parameters": ["limit"]}),
    ),
    case("query-fails-the-fixed-schema", "SF17", "valid_semantic", edit(VERIFIED, **{"0.query.bogus": 1})),
    case(
        "limit-above-the-platform-maximum",
        "SF17",
        "valid_semantic",
        edit(SEM, **{"spec.limits.maxRows": 500}),
    ),
    case(
        "default-time-dimension-undeclared",
        "SF17",
        "valid_semantic",
        edit(SEM, **{"spec.defaults.timeDimension": "nothing"}),
    ),
    case("unknown-provider", "SF17", "valid_semantic", edit(SEM, **{"spec.provider": "snowflake"})),
    case(
        "base-url-host-not-first-party",
        "SF17",
        "valid_semantic",
        edit(SEM, **{"spec.connection.baseUrl": "http://evil.example:4000"}),
        also=("SF16",),
    ),
    case(
        "hundred-and-one-verified-queries",
        "SF17",
        "valid_semantic",
        call(
            VERIFIED,
            lambda q: q.extend(
                {**q[1], "id": f"x{i}", "questions": [f"extra question {i}"]} for i in range(96)
            ),
        ),
    ),
    # SF18 ----------------------------------------------------------------------------------------
    case("push-source-without-acl-sync", "SF18", "valid_knowledge", edit(PUSH, **{"spec.aclSync": DELETE})),
    case(
        "push-source-max-age-zero", "SF18", "valid_knowledge", edit(PUSH, **{"spec.aclSync.maxAgeHours": 0})
    ),
    case(
        "push-source-with-a-default-acl",
        "SF18",
        "valid_knowledge",
        edit(PUSH, **{"spec.defaultAcl": ["role:employee"]}),
    ),
    case(
        "principal-map-to-a-user",
        "SF18",
        "valid_knowledge",
        edit(PUSH, **{"spec.aclSync.principalMap.0.to": "user:someone"}),
    ),
    case(
        "principal-map-repeats-a-from",
        "SF18",
        "valid_knowledge",
        edit(PUSH, **{"spec.aclSync.principalMap.1.from": "SP-Collections-All"}),
    ),
    case(
        "confidential-source-with-a-tenant-principal",
        "SF18",
        "valid_knowledge",
        edit(KNOW_POL, **{"spec.classification": "confidential", "spec.defaultAcl": ["tenant:acme"]}),
    ),
    case(
        "contact-over-120-characters",
        "SF18",
        "valid_knowledge",
        edit(KNOW_POL, **{"spec.contact": "x" * 121}),
    ),
    case(
        "push-source-without-classification",
        "SF18",
        "valid_knowledge",
        edit(PUSH, **{"spec.classification": DELETE}),
    ),
    # SF19 ----------------------------------------------------------------------------------------
    case(
        "plan-intent-with-one-capability",
        "SF19",
        "valid_plan",
        edit("intents/compare-periods.yaml", **{"spec.capabilities": ["sales.revenue.read"]}),
        also=("C10",),
    ),
    case(
        "plan-intent-with-thirteen",
        "SF19",
        "valid_plan",
        edit("intents/compare-periods.yaml", **{"spec.capabilities": ["sales.revenue.read"] * 13}),
        also=("C10",),
    ),
    case(
        "plan-intent-lists-a-tier-r2-read",
        "SF19",
        "valid_plan",
        edit("capabilities/revenue-read.yaml", **{"spec.risk.tier": "R2"}),
        edit("tools/revenue.yaml", **{"spec.riskTier": "R2"}),
    ),
    case(
        "plan-intent-lists-a-workflow",
        "SF19",
        "valid_action",
        write_yaml(
            "intents/plan.yaml",
            {
                "apiVersion": "aep.platform/v1",
                "kind": "Intent",
                "metadata": {
                    "id": "collections.plan_it",
                    "version": "1.0.0",
                    "owner": "o",
                    "title": "t",
                    "description": "d",
                },
                "spec": {
                    "strategy": "plan",
                    "capabilities": ["collections.case.read", "collections.promise.record"],
                    "examples": ["plan it"],
                    "patterns": [],
                },
            },
        ),
        also=("K1",),
        severity="error",
    ),
    case(
        "plan-examples-on-a-single-intent",
        "SF19",
        "valid_minimal",
        edit(MIN_INTENT, **{"spec.planExamples": ["plans/x.yaml"]}),
        write("plans/x.yaml", "request: hi\ntasks: []\n"),
    ),
    # SF20 ----------------------------------------------------------------------------------------
    case(
        "r3-write-neither-idempotent-nor-reconcilable",
        "SF20",
        "valid_action",
        edit(CREATE, **{"spec.reconcile": DELETE}),
    ),
    # SF21 ----------------------------------------------------------------------------------------
    case("never-on-tier-r3", "SF21", "valid_action", edit(CREATE, **{"spec.confirmation.mode": "never"})),
    case(
        "never-on-an-irreversible-tier-r2",
        "SF21",
        "valid_action",
        edit(NOTE, **{"spec.confirmation": {"mode": "never"}}),
    ),
    # SF22 ----------------------------------------------------------------------------------------
    case(
        "route-argument-not-in-the-schema",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.routes.0.when.0.argument": "missing"}),
    ),
    case(
        "route-with-an-unknown-op",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.routes.0.when.0.op": "approx"}),
    ),
    case(
        "last-route-with-a-when",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.routes.2.when": [{"argument": "amount", "op": "gt", "value": 1}]}),
    ),
    case(
        "unconditional-route-not-last",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.routes.0.when": []}),
    ),
    case(
        "min-approvals-zero",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.routes.0.minApprovals": 0}),
    ),
    case(
        "min-approvals-four",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.routes.0.minApprovals": 4}),
    ),
    case(
        "principal-without-a-prefix",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.routes.0.approverPrincipals": ["manager"]}),
    ),
    case(
        "escalation-after-60-seconds",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.routes.2.escalation.afterSeconds": 60}),
    ),
    case(
        "escalation-after-the-expiry",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.routes.2.escalation.afterSeconds": 40000}),
    ),
    case(
        "six-acknowledgements",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.acknowledgements": [f"I confirm {n}" for n in range(6)]}),
    ),
    case(
        "acknowledgement-over-200-characters",
        "SF22",
        "valid_action",
        edit(CREATE, **{"spec.approval.acknowledgements.0": "x" * 201}),
    ),
    case(
        "nine-routes",
        "SF22",
        "valid_action",
        call(
            CREATE,
            lambda d: [
                d["spec"]["approval"]["routes"].insert(
                    2,
                    {
                        "when": [{"argument": "amount", "op": "gt", "value": 1}],
                        "approverPrincipals": ["role:a"],
                    },
                )
                for _ in range(7)
            ],
        ),
    ),
    # SF23 ----------------------------------------------------------------------------------------
    case(
        "reconcile-names-a-write",
        "SF23",
        "valid_action",
        edit(CREATE, **{"spec.reconcile.capability": "collections.promise.cancel"}),
    ),
    case(
        "reconcile-names-an-agent",
        "SF23",
        "valid_action",
        edit(CREATE, **{"spec.reconcile.capability": "collections.case.advise"}),
    ),
    case(
        "lookup-output-lacks-found",
        "SF23",
        "valid_action",
        edit(
            CREATE,
            **{
                "spec.reconcile": {
                    "capability": "collections.case.read",
                    "input": {"case_id": "$args.case_id"},
                }
            },
        ),
    ),
    case(
        "reconcile-input-names-no-argument",
        "SF23",
        "valid_action",
        edit(CREATE, **{"spec.reconcile.input.case_id": "$args.missing"}),
    ),
    case(
        "reconcile-leaves-a-required-input-uncovered",
        "SF23",
        "valid_action",
        edit(CREATE, **{"spec.reconcile.input": {"case_id": "$args.case_id"}}),
    ),
    # SF24 ----------------------------------------------------------------------------------------
    case(
        "compensation-of-a-higher-tier",
        "SF24",
        "valid_action",
        call(
            WF,
            lambda d: d["spec"]["steps"].append(
                {
                    "id": "note",
                    "capability": "collections.note.add",
                    "dependsOn": ["read"],
                    "input": {"case_id": "${input.case_id}", "note": "recorded"},
                    "compensation": {
                        "capability": "collections.promise.create",
                        "input": {"case_id": "${input.case_id}"},
                    },
                }
            ),
        ),
        edit(CREATE, **{"spec.risk.undoes": ["collections.note.add"]}),
    ),
    case(
        "compensation-does-not-list-the-step",
        "SF24",
        "valid_action",
        edit(CANCEL, **{"spec.risk.undoes": []}),
    ),
    case(
        "compensation-bound-to-another-steps-output",
        "SF24",
        "valid_action",
        edit(WF, **{"spec.steps.1.compensation.input.promise_id": "${steps.read.output.case_id}"}),
    ),
    # SF25 ----------------------------------------------------------------------------------------
    case(
        "six-proposals",
        "SF25",
        "valid_action",
        edit(ADVISOR, **{"spec.mayPropose": ["collections.promise.record"] * 6}),
    ),
    case(
        "proposes-an-agent-capability",
        "SF25",
        "valid_action",
        edit(ADVISOR, **{"spec.mayPropose": ["collections.case.advise"]}),
        edit("capabilities/case-advise.yaml", **{"spec.proposal": {"summaryTemplate": "Advise"}}),
    ),
    case(
        "proposes-a-capability-that-is-not-routable",
        "SF25",
        "valid_action",
        edit(RECORD, **{"spec.routable": False}),
    ),
    case(
        "proposal-without-a-summary-template",
        "SF25",
        "valid_action",
        edit(RECORD, **{"spec.proposal": DELETE}),
    ),
    case(
        "proposed-and-allowed",
        "SF25",
        "valid_action",
        edit(
            ADVISOR, **{"spec.allowedCapabilities": ["collections.case.read", "collections.promise.record"]}
        ),
        also=("SF4",),
    ),
    # SF26 ----------------------------------------------------------------------------------------
    case(
        "idempotent-write-says-neither-how",
        "SF26",
        "valid_action",
        edit(NOTE_TOOL, **{"spec.idempotency": {"supported": False, "natural": False}}),
    ),
    case(
        "idempotent-write-says-both",
        "SF26",
        "valid_action",
        edit(NOTE_TOOL, **{"spec.idempotency": {"supported": True, "natural": True}}),
    ),
    case(
        "idempotent-write-over-a-tool-that-is-not",
        "SF26",
        "valid_action",
        edit(NOTE_TOOL, **{"spec.idempotent": False}),
    ),
    # SF27 ----------------------------------------------------------------------------------------
    case(
        "external-host-without-the-flag",
        "SF27",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "api.example.com"]}),
    ),
    case(
        "mcp-tool-on-an-outside-server-without-the-flag",
        "SF27",
        "valid_minimal",
        _mcp_pack("https://mcp.example.com/mcp"),
    ),
    # SF28 ----------------------------------------------------------------------------------------
    case("trusted-without-a-basis", "SF28", "valid_knowledge", edit(KNOW_POL, **{"spec.trusted": True})),
    case(
        "trusted-with-a-five-character-basis",
        "SF28",
        "valid_knowledge",
        edit(KNOW_POL, **{"spec.trusted": True, "spec.trustBasis": "HR ok"}),
    ),
    # SF29 ----------------------------------------------------------------------------------------
    _bounded_case("free-string", {"note": {"type": "string"}}),
    _bounded_case("date-format", {"day": {"type": "string", "format": "date", "enum": ["2026-01-01"]}}),
    _bounded_case("number", {"score": {"type": "number"}}),
    _bounded_case("integer-range-0-1000", {"n": {"type": "integer", "minimum": 0, "maximum": 1000}}),
    _bounded_case("integer-without-a-maximum", {"n": {"type": "integer", "minimum": 0}}),
    _bounded_case("enum-of-51", {"v": {"enum": list(range(51))}}),
    _bounded_case(
        "nested-object-without-closed-additional-properties",
        {"o": {"type": "object", "properties": {"a": {"type": "boolean"}}}},
        also=("V4",),
    ),
    _bounded_case("array-without-unique-items", {"a": {"type": "array", "items": {"enum": ["x", "y"]}}}),
    _bounded_case("ref", {"r": {"$ref": "#/$defs/x"}}, **{"$defs": {"x": {"type": "boolean"}}}),
    _bounded_case("one-of", {"o": {"oneOf": [{"type": "boolean"}]}}),
    _bounded_case("list-of-types", {"t": {"type": ["string", "null"]}}),
    _bounded_case("empty-property-schema", {"e": {}}),
    case(
        "on-a-side-effecting-capability",
        "SF29",
        "valid_minimal",
        _bounded({"ok": {"type": "boolean"}}),
        edit(MIN_CAP, **{"spec.risk.sideEffect": True, "spec.risk.tier": "R2"}),
        edit(MIN_TOOL, **{"spec.idempotency": {"natural": True}}),
        also=("K12",),
    ),
    case(
        "on-a-retrieval-capability",
        "SF29",
        "valid_knowledge",
        edit("capabilities/kb-policies-search.yaml", **{"spec.risk.boundedOutput": True}),
    ),
    # SF30 ----------------------------------------------------------------------------------------
    case(
        "twenty-one-identifiers",
        "SF30",
        "valid_minimal",
        _identifiers(*[_ident("\\bPO-\\d{6}\\b", ["PO-104522"], f"id_{chr(97 + n)}") for n in range(21)]),
    ),
    case(
        "pattern-matches-the-empty-string",
        "SF30",
        "valid_minimal",
        _identifiers(_ident("(?:PO-\\d{6})?", ["PO-104522"])),
    ),
    case("pattern-minimum-width-5", "SF30", "valid_minimal", _identifiers(_ident("PO-\\d{2}", ["PO-12"]))),
    case(
        "example-matched-only-in-part",
        "SF30",
        "valid_minimal",
        _identifiers(_ident("PO-\\d{6}", ["PO-1045221"])),
    ),
    case(
        "two-identifiers-share-an-id",
        "SF30",
        "valid_minimal",
        _identifiers(_ident("PO-\\d{6}", ["PO-104522"]), _ident("INV-\\d{6}", ["INV-104522"])),
    ),
    case(
        "identifier-without-an-owner",
        "SF30",
        "valid_minimal",
        _identifiers({"id": "po_number", "label": "x", "pattern": "PO-\\d{6}", "examples": ["PO-104522"]}),
    ),
    # SF32 ----------------------------------------------------------------------------------------
    *[
        case(
            f"secret-of-{name}",
            "SF32",
            "valid_minimal",
            edit(MIN_TOOL, **{"spec.secrets": {"api_key": ref}}),
        )
        for name, ref in (
            ("another-pack", "secret://pack.other_pack/api_key"),
            ("a-tenant", "secret://tenant.acme/api_key"),
            ("the-platform", "secret://platform/api_key"),
            ("a-bare-scope", "secret://testing/api_key"),
            ("a-malformed-reference", "secret:/valid_minimal/api_key"),
        )
    ],
    case(
        "auth-secret-written-as-another-packs-reference",
        "SF32",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.auth.secret": "secret://pack.other_pack/api_key"}),
    ),
    # SF33 ----------------------------------------------------------------------------------------
    case("policy-reads-a-name-the-input-does-not-have", "SF33", "valid_minimal", _policy_reads("nope")),
    case("policy-reads-unbounded-text", "SF33", "valid_minimal", _policy_reads("location")),
    case(
        "policy-reads-text-of-257-characters",
        "SF33",
        "valid_minimal",
        _policy_reads("note", note={"type": "string", "maxLength": 257}),
    ),
    case(
        "policy-reads-an-object",
        "SF33",
        "valid_minimal",
        _policy_reads(
            "filters",
            filters={
                "type": "object",
                "additionalProperties": False,
                "properties": {"a": {"type": "string"}},
            },
        ),
    ),
    case(
        "policy-reads-an-array",
        "SF33",
        "valid_minimal",
        _policy_reads("codes", codes={"type": "array", "items": {"type": "integer"}}),
    ),
    case(
        "policy-reads-a-branch",
        "SF33",
        "valid_minimal",
        _policy_reads("either", either={"anyOf": [{"type": "integer"}, {"type": "string"}]}),
    ),
    case(
        "policy-reads-an-enum-of-objects",
        "SF33",
        "valid_minimal",
        _policy_reads("shape", shape={"enum": [{"a": 1}]}),
    ),
    # SF31 ----------------------------------------------------------------------------------------
    case("api-key-without-a-basis", "SF31", "valid_action", _api_key(None)),
    case("api-key-with-a-basis-of-10", "SF31", "valid_action", _api_key("x" * 10)),
    case(
        "transaction-token-with-a-basis",
        "SF31",
        "valid_action",
        edit("tools/promise-find.yaml", **{"spec.connector.auth.sharedAccessBasis": GOOD_BASIS}),
    ),
]

PASSING: list[Case] = [
    # SF33: what policy may read
    case("policy-reads-an-enum", "SF33", "valid_minimal", _policy_reads("units")),
    case(
        "policy-reads-scalars-and-bounded-strings",
        "SF33",
        "valid_minimal",
        _policy_reads(
            "urgent",
            "count",
            "amount",
            "due",
            "ref",
            "code",
            "kind",
            "short",
            urgent={"type": "boolean"},
            count={"type": ["integer", "null"]},
            amount={"type": "number"},
            due={"type": "string", "format": "date"},
            ref={"type": "string", "format": "uuid"},
            code={"type": "string", "maxLength": 256},
            kind={"type": "string", "const": "x"},
            short={"type": "string", "maxLength": 8},
        ),
    ),
    case(
        "nested-quantifier-is-harmless-in-a-linear-time-engine",
        "SF11",
        "valid_minimal",
        edit(MIN_INTENT, **{"spec.patterns.0": "(a+)+$"}),
    ),
    case(
        "overlapping-alternatives-are-accepted",
        "SF11",
        "valid_minimal",
        edit(MIN_INTENT, **{"spec.patterns.0": "(a|aa)+$", "spec.excludePatterns": ["(x*)*y"]}),
    ),
    case(
        "identifier-with-a-nested-quantifier",
        "SF30",
        "valid_minimal",
        _identifiers(_ident("(\\d+)+PO-\\d{6}", ["12PO-104522"])),
    ),
    case(
        "write-with-reconcile-needs-no-compensation",
        "SF1",
        "valid_action",
        call(WF, lambda d: d["spec"]["steps"][1].pop("compensation")),
    ),
    case(
        "private-address-for-a-trusted-pack",
        "SF8",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "10.0.0.5"]}),
        internal_hosts=OTHER_HOSTS,
        granted_tier="trusted_in_process",
    ),
    case(
        "secret-of-the-packs-own-scope",
        "SF32",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.secrets": {"api_key": "secret://pack.valid_minimal/weather-api-key"}}),
    ),
    case(
        "url-host-admitted-by-a-wildcard-entry",
        "SF7",
        "valid_minimal",
        edit(
            MIN_TOOL,
            **{
                "spec.implementation.urlTemplate": "https://weather.api.example.org/weather/{location}",
                "spec.connector.egress.allowedHosts": ["*.example.org"],
            },
        ),
        internal_hosts=DeploymentHosts(first_party_hosts=["api", "cube"], internal_hosts=["*.example.org"]),
    ),
    case(
        "host-listed-as-internal-is-not-external",
        "SF27",
        "valid_minimal",
        edit(MIN_TOOL, **{"spec.connector.egress.allowedHosts": ["api:8000", "api.example.com"]}),
        internal_hosts=DeploymentHosts(
            first_party_hosts=["api", "cube"], internal_hosts=["localhost", "api.example.com"]
        ),
    ),
    case(
        "mcp-tool-on-an-internal-server",
        "SF27",
        "valid_minimal",
        _mcp_pack("https://mcp.example.com/mcp"),
        internal_hosts=DeploymentHosts(
            first_party_hosts=["api", "cube"], internal_hosts=["localhost", "mcp.example.com"]
        ),
        also=("K13",),
    ),
    case(
        "trusted-source-with-a-basis",
        "SF28",
        "valid_knowledge",
        edit(
            KNOW_POL,
            **{
                "spec.trusted": True,
                "spec.trustBasis": "Published only by the HR policy team after legal review.",
            },
        ),
    ),
    case(
        "closed-schema-of-booleans-enum-integer-and-array",
        "SF29",
        "valid_minimal",
        _bounded(
            {
                "ok": {"type": "boolean"},
                "level": {"enum": list(range(10))},
                "n": {"type": "integer", "minimum": 0, "maximum": 100},
                "tags": {"type": "array", "uniqueItems": True, "items": {"enum": ["a", "b"]}},
            }
        ),
    ),
    case(
        "closed-schema-with-cited-calls",
        "SF29",
        "valid_minimal",
        _bounded(
            {"ok": {"type": "boolean"}, "cited_calls": {"type": "array", "items": {"type": "string"}}},
            required=["ok"],
        ),
    ),
    case(
        "oauth-tool-with-a-valid-basis",
        "SF31",
        "valid_action",
        _api_key(GOOD_BASIS, "oauth_client_credentials"),
    ),
    case("lookup-entity-over-a-search-capability", "SF15", "valid_minimal", _lookup_pack()),
    case("sensitive-r3-binding-to-a-narrow-role", "R3", "valid_action"),
]
