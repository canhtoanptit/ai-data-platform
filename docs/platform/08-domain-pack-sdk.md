# 08 — Domain Packs and the Tool SDK

A **domain pack** is how a business use case reaches the platform. It is a directory of declarative manifests
plus, optionally, Python tools written against a very small SDK. Installing a pack never changes platform code.

Runtime shapes are in [02-contracts.md](./02-contracts.md); security rules in
[04-security-governance.md](./04-security-governance.md). Worked examples:
[`usecases/01-sample-pack.md`](../usecases/01-sample-pack.md), [`usecases/02-collections-pack.md`](../usecases/02-collections-pack.md).

---

## 1. What a pack may and may not do

| A pack may | A pack may not |
|---|---|
| Declare intents, entity types, capabilities, tools, agents, workflows, knowledge sources, semantic models, evaluation suites | Import any platform module other than `aep.sdk` |
| Ship Python tools (trusted tier) or point at HTTP and MCP tools (any tier) | Register a tool that takes free-form SQL, shell, code or an arbitrary URL |
| Introduce permissions and seed role bindings | Grant itself permissions on another pack's capabilities |
| Add policy rules that **deny** or **require approval** | Add a policy rule that allows, or weaken any platform rule |
| Declare risk tiers, classifications and redaction rules for its own items | Lower a tier, disable audit, raise a budget, or exceed platform limits |
| Provide prompts, templates and fixtures | Supply the text an approver sees through a model — only through deterministic templates |

Everything in the right-hand column is rejected by the validator (§12) before a release can leave `draft`.

---

## 2. Layout

```
domain_packs/
  sample_pack/
    __init__.py               # makes the pack an importable Python package (only if it ships Python tools)
    pack.yaml                 # kind: DomainPack
    intents/*.yaml            # kind: Intent
    entities/*.yaml           # kind: EntityType  (+ gazetteer data files)
    capabilities/*.yaml       # kind: Capability
    tools/*.yaml              # kind: Tool
    tools/*.py                # Python tool implementations
    agents/*.yaml             # kind: Agent
    workflows/*.yaml          # kind: Workflow
    knowledge/*.yaml          # kind: KnowledgeSource
    knowledge/<source>/…      # documents and approved answers for local_files sources
    semantic/*.yaml           # kind: SemanticModel  (+ its verified-queries file)
    mcp/*.yaml                # kind: McpServer
    policies/policy.rego      # package aep.packs.<pack_id>
    policies/policy_test.rego
    prompts/*.md              # agent and capability prompts
    templates/*.j2            # response and approval templates
    schemas/*.json            # JSON Schemas referenced by manifests
    evaluations/*.yaml        # kind: EvaluationSuite
    evaluations/datasets/*.jsonl
    evaluations/fixtures/llm/*.yaml    # mock-LLM fixtures (05 §12.4)
    ui/contributions.yaml     # optional portal contributions
    tests/                    # the pack's own unit tests
    README.md
```

One manifest per file. The file name is free; identity comes from `metadata.id`.

Every manifest has the same envelope:

```yaml
apiVersion: aep.platform/v1
kind: <Kind>
metadata:
  id: <dotted id>            # grammar in 02 §2
  version: 1.0.0             # semantic version
  owner: <team>
  title: <short human title>
  description: <one or two sentences>
  tags: []
spec: { … }
```

Paths inside a manifest (`schemas/…`, `templates/…`, `prompts/…`) are relative to the pack root and may not
contain `..` or be absolute.

---

## 3. `pack.yaml`

```yaml
apiVersion: aep.platform/v1
kind: DomainPack
metadata:
  id: sample_pack
  version: 1.0.0
  owner: platform-samples
  title: Platform sample pack
  description: Mock capabilities that exercise every platform execution path.
spec:
  platformCompat: ">=1.0,<2.0"       # semver range of the platform API this pack was built for
  trustTier: trusted_in_process      # requested tier; an administrator grants it (§10)
  pythonPackage: sample_pack         # omit for a manifest-only pack
  dependsOn: []                      # [{ id: other_pack, version: ">=1.2,<2.0" }]
  permissions:                       # every permission the pack introduces
    - { id: weather.read,           description: Read weather observations }
    - { id: kb.general.read,        description: Search general company knowledge }
    - { id: sales.revenue.read,     description: Read revenue aggregates }
    - { id: analytics.compare,      description: Compare two metric sets }
    - { id: sample.briefing.read,   description: Ask the sample briefing agent }
    - { id: procurement.po.request, description: Request a purchase order }
  roleBindings:                      # copied into control.role_bindings when a tenant enables the pack
    - principal: "role:employee"
      permissions: [weather.read, kb.general.read, sales.revenue.read, analytics.compare, sample.briefing.read]
    - principal: "role:procurement_requester"
      permissions: [procurement.po.request]
  tenantConfigSchema: schemas/tenant-config.json     # optional: shape of control.tenant_packs.config
```

Rules: `metadata.id` equals the directory name and, when set, `pythonPackage`. Every permission used by any
manifest in the pack must be declared here and must start with one of the pack's own domains (the first segment
of its capability ids) — a pack cannot mint `platform.*` or another pack's permissions.

---

## 4. Capability

The routed, policy-governed unit. It names *what can be done*; a tool, knowledge source, agent or workflow is
*how*.

```yaml
apiVersion: aep.platform/v1
kind: Capability
metadata:
  id: weather.current.read
  version: 1.0.0
  owner: platform-samples
  title: Current weather
  description: Retrieve current weather for a supported location.
  tags: [weather]
spec:
  domain: weather
  executionType: tool                 # tool | retrieval | agent | workflow
  routable: true                      # false = internal building block, never routed from a user request
  implementation:
    toolRef: weather_provider.current@1
  inputSchema: schemas/weather-current-input.json
  outputSchema: schemas/weather-current-output.json
  inputDefaults:                      # filled from trusted context when the user gave no value
    units: metric
    date: $ctx.today
  authorization:
    permission: weather.read
    policyArguments: []               # argument names exposed to policy as context.arguments_summary
  risk:
    tier: R0                          # R0 | R1 | R2 | R3 | R4
    sideEffect: false
    reversible: true
    idempotent: true
    externalCommunication: false
  approval:
    mode: policy                      # none | policy | always
  data:
    classification: public            # public | internal | confidential | restricted
    residency: any
    maxInputClassification: restricted
    redactInputFields: []
    redactOutputFields: []
  availability:
    channels: ["*"]
  limits:
    timeoutSeconds: 10
    retryPolicy: transient-only       # none | transient-only
  response:
    mode: template                    # template | passthrough | llm_summary
    template: templates/weather-current.md.j2
  planning:                           # optional; only matters when a plan intent lists this capability (§8.1)
    freeTextInputs: []                # inputs a planner may write itself, e.g. [question]
```

### 4.1 `implementation` by execution type

| `executionType` | `implementation` | Notes |
|---|---|---|
| `tool` | `toolRef: <tool id>@<major>` | The tool's schemas must be compatible with the capability's (§12, rule C4). For a `semantic` tool (§5) the capability omits `inputSchema` and `outputSchema`: both are fixed by the operation (02 §11.6). |
| `retrieval` | `knowledgeSources: [<id>…]` and the optional settings below | Input schema is fixed: `{ "question": string }`. Output schema is `RagAnswer` (02 §14.3). |
| `agent` | `agentRef: <agent id>@<major>` | Schemas must equal the agent's |
| `workflow` | `workflowRef: <workflow id>@<major>` | Schemas must equal the workflow's |

Retrieval settings (the steps they control are 05 §10.4):

| Field | Default | Range | Meaning |
|---|---|---|---|
| `queryPlanning` | `followups` | `off` · `followups` · `always` | When a small model rewrites the message into a standalone question and search texts |
| `candidates` | 50 | 10–150 | Chunks fetched per search text before any are discarded |
| `rerank` | `false` | | Score every candidate with the `reranker-default` profile. Needs that profile deployed; worth it wherever answers matter (deep dive 03 §3.7). |
| `topK` | 8 | 1–20 | Passages given to the answering model |
| `maxPerDocument` | 3 | 1–`topK` | Most passages from one document |
| `contextNeighbours` | 1 | 0–3 | Neighbouring chunks joined to each selected one |
| `contextMaxTokens` | 6000 | 1000–24000 | Budget for all passages together |
| `verify` | `quotes` | `quotes` · `quotes_and_judge` | Whether a second model checks that each statement follows from its quotes (02 §14.4) |

There is deliberately no threshold here. The relevance gate's thresholds belong to the embedding and reranker
models a deployment runs and are produced there by `aep knowledge calibrate` (02 §14.7).

### 4.2 Field rules

| Field | Rule |
|---|---|
| `risk.sideEffect: true` | Requires `tier` ≥ R2 and either `idempotent: true` or a compensation on every workflow step that uses it |
| `risk.tier: R3` | Requires `approval.summaryTemplate` |
| `risk.tier: R4` | Allowed in a manifest so the capability is *visible as prohibited*; it can never execute |
| `approval.mode: always` | Approval on every call regardless of tier |
| `approval.approverPrincipals` | Defaults to `["role:approver"]` |
| `approval.summaryTemplate`, `approval.consequences` | Jinja2 template file and a list of template strings rendered with the resolved arguments; shown verbatim to the approver |
| `approval.expirySeconds` | Default from tenant settings; maximum 7 days |
| `executionType: workflow` | The capability's tier must be ≥ the highest tier among its steps. Approval is demanded at the side-effecting **step**, not at the workflow capability itself, because that is where the concrete payload exists. |
| `response.mode: template` | A template file must exist for locale `en`; other locales are `<name>.<lang>.md.j2` |
| `inputDefaults` values | A literal, or one of `$ctx.locale`, `$ctx.timezone`, `$ctx.today`, `$ctx.now` |
| `planning.freeTextInputs` | Names of string inputs a model-written plan may fill with its own words — a question for a document capability or an agent. Every other literal in such a plan must be traceable to the request (02 §9.3 check 15). Each named input must be a top-level string property with `maxLength` ≤ 500 (rule C11). A `retrieval` capability's `question` is free text without being listed. Leave it empty for identifiers, dates, names and amounts. |
| `data.redact*Fields` | Dotted paths into the input or output; applied before anything is stored or logged |

---

## 5. Tool

A bounded executable integration. One operation per tool.

```yaml
apiVersion: aep.platform/v1
kind: Tool
metadata:
  id: weather_provider.current
  version: 1.0.0
  owner: platform-samples
  title: Weather provider — current conditions
  description: Returns the latest observation for a location code.
spec:
  implementation:
    type: python                      # python | http | mcp | semantic
    entrypoint: sample_pack.tools.weather:current_weather
  inputSchema: schemas/weather-current-input.json
  outputSchema: schemas/weather-current-output.json
  permission: weather.read
  sideEffect: false
  idempotent: true
  riskTier: R0
  dataClassification: public
  outputTrust: trusted                # trusted | untrusted (untrusted output taints the run)
  timeoutSeconds: 10
  retryPolicy: transient-only
  rateLimit: { perTenantPerMinute: 120 }
  idempotency: { supported: false }   # when true: keyHeader (default Idempotency-Key)
  connector:
    identity: connector.weather       # becomes a row in control.agent_identities
    auth:
      mode: none                      # none | api_key | oauth_client_credentials | transaction_token | token_exchange
    egress:
      allowedHosts: []                # hosts this tool may reach; empty = no network
  secrets: {}                         # name -> secret reference, e.g. api_key: secret://sample/weather-api-key
  redaction:
    inputFields: []
    outputFields: []
```

`implementation` variants:

```yaml
# HTTP — fully declarative, no code.
implementation:
  type: http
  method: GET
  urlTemplate: "http://api:8000/api/cases/{case_id}"     # the host is fixed here; only path and query take arguments
  query: { status: "{status}" }
  headers: { Accept: application/json }
  responseMapping:                    # output field <- JSON pointer into the response body
    case_id: /case_id
    status: /case_status

# MCP — a tool on a registered server, pinned by descriptor hash (04 §8.1).
implementation:
  type: mcp
  serverRef: sample.docs_server@1
  toolName: search_documents
  descriptorHash: "sha256:3b1f…"

# Semantic — one operation on a semantic model (§8.6). Declarative, no code, and no schemas:
# the platform fixes the input and output of each operation (02 §11.6).
implementation:
  type: semantic
  modelRef: collections.metrics@1
  operation: query                    # describe | values | query
```

A `semantic` tool omits `inputSchema` and `outputSchema`, must use `connector.auth.mode: transaction_token`
with the model's audience, and lists exactly the model's host under `egress.allowedHosts` (rule S16). A model
normally has three tools — one per operation — each behind its own capability, so policy, audit and rate limits
see listing values and running a query as different actions.

Connector authentication blocks:

```yaml
auth: { mode: api_key, header: X-Api-Key, secret: api_key }
auth: { mode: oauth_client_credentials, tokenUrl: "https://idp.example/token", clientId: tool-x, secret: client_secret, scope: "read" }
auth: { mode: transaction_token, audiences: [cube] }      # first-party services only (02 §18)
```

---

## 6. Agent

A bounded reasoning component that may call an allow-listed set of **read-only** capabilities.

```yaml
apiVersion: aep.platform/v1
kind: Agent
metadata:
  id: sample.research_agent
  version: 1.0.0
  owner: platform-samples
  title: Research agent
  description: Answers a question using approved search capabilities.
spec:
  purpose: Perform bounded research using approved search and document capabilities
  modelProfile: general-reasoning
  prompt: prompts/research-agent.md
  allowedCapabilities:
    - kb.policies.search
    - sales.revenue.read
  context:                            # optional: capabilities called before the first model step
    - capability: kb.policies.search
      arguments: { question: $input.question }
  inputSchema: schemas/research-request.json
  outputSchema: schemas/research-result.json
  limits:
    maxSteps: 8
    maxToolCalls: 10
    maxRuntimeSeconds: 90
  memory:
    sessionMemory: false
    longTermMemory: false             # true is rejected in this platform version
```

Rules: every entry in `allowedCapabilities` must exist, must not be `executionType: agent` or `workflow`
(no agent-to-agent calls, no agent-started workflows), and must have `risk.sideEffect: false` and tier ≤ R1.
At most 12 entries: an agent's accuracy falls as tools are added to its prompt, and `context` (below) gives
it facts without giving it tools. Limits may not exceed the platform maxima (`maxSteps` 20, `maxToolCalls` 30,
`maxRuntimeSeconds` 300).

Two things the runtime does for every agent, which a prompt need not repeat (05 §8): a call identical to one
that already succeeded is not executed again, and on its last permitted step the agent is offered only its
final answer and told so. Give the output schema a way to say "I could not" — a `cannot_answer` flag with a
reason, as the analyst pattern has — so that last step has something honest to return.

`context` is how an agent starts with what it needs instead of spending a model turn asking for it. Each entry
names a capability from `allowedCapabilities`; its arguments are literals or `$input.<property>` references to
the agent's own input. The runtime calls them, in order, through the same invoker as any other call — policy,
audit and limits apply, and each counts as a tool call — and puts the results in the first message the model
sees (05 §8). At most two entries (rule C9). A context call that fails ends the run with that error; a
context result can never be cited as evidence. The analyst pattern uses it to load the semantic model's
description, the values the question mentions and the nearest verified queries before the model writes
anything (§8.6).

---

## 7. Workflow

A deterministic, human-authored plan. It compiles to the same `Plan` the orchestrator runs for model-authored
plans (05 §5.3), so everything said about validation, policy, approval and retry applies unchanged.

```yaml
apiVersion: aep.platform/v1
kind: Workflow
metadata:
  id: procurement.po_create
  version: 1.0.0
  owner: platform-samples
  title: Create purchase order
  description: Validate a purchase request, obtain approval, create the order, notify the requester.
spec:
  inputSchema: schemas/po-create-input.json
  outputSchema: schemas/po-create-output.json
  deadlineSeconds: 259200             # 3 days end to end
  steps:
    - id: validate
      capability: procurement.po.validate
      input:
        sku: "${input.sku}"
        quantity: "${input.quantity}"
    - id: create_po
      capability: procurement.po.create
      dependsOn: [validate]
      when: { ref: "${steps.validate.output.valid}", op: equals, value: true }
      input:
        sku: "${input.sku}"
        quantity: "${input.quantity}"
        unit_price: "${steps.validate.output.unit_price}"
        supplier_id: "${steps.validate.output.supplier_id}"
      compensation:
        capability: procurement.po.cancel
        input: { po_id: "${steps.create_po.output.po_id}" }
    - id: notify
      capability: procurement.po.notify
      dependsOn: [create_po]
      optional: true
      input: { po_id: "${steps.create_po.output.po_id}" }
  output:
    po_id: "${steps.create_po.output.po_id}"
    status: "${steps.create_po.output.status}"
```

Reference grammar: a value is a reference only if the **whole string** is `${input.<path>}` or
`${steps.<step id>.output.<path>}`. There is no interpolation inside a longer string — that keeps values typed
and removes a string-building injection surface. Always quote references in YAML.

`when.op` is one of `equals`, `not_equals`, `in`, `exists`, `gt`, `lt`. There are no loops and no arbitrary
expressions; a process that needs them is modelled as several workflows or as a tool.

**Waiting on an external job.** A step may carry `poll`, which re-runs a read-only capability until its own
output satisfies a condition:

```yaml
    - id: await_run
      capability: collections.ingest.status
      dependsOn: [load]
      input: { run_id: "${steps.load.output.run_id}" }
      poll:
        until: { ref: "${steps.await_run.output.terminal}", op: equals, value: true }
        intervalSeconds: 10
        timeoutSeconds: 900
```

The orchestrator owns the waiting (a durable timer between runs), so no tool ever sleeps or holds a connection
open. A polling step's capability must be side-effect free.

The approval for `create_po` is not written in the workflow: it comes from the `procurement.po.create`
capability's tier (R3) through policy. Authors declare *what* a step does; policy decides *whether a human must
agree*.

---

## 8. Other manifest kinds

### 8.1 Intent

```yaml
apiVersion: aep.platform/v1
kind: Intent
metadata: { id: weather.current_conditions, version: 1.0.0, owner: platform-samples,
            title: Current weather, description: The user asks for present weather at a place. }
spec:
  strategy: single                    # single | plan
  capabilities: [weather.current.read]        # ordered; the first is primary
  notFor: Climate statistics, historical averages or seasonal advice.   # optional
  examples:                           # how users really ask
    - "What is the weather in Hanoi today?"
    - "What's it like outside in Hanoi?"
    - "Is it raining in Da Nang right now?"
    - "How hot is it in Saigon?"
    - "Is Da Nang hot today?"
    - "current temperature hanoi"
    - "Will it rain in Saigon this afternoon?"
    - "Do I need an umbrella in Hanoi today?"
  negativeExamples:                   # optional: look similar, belong elsewhere or nowhere
    - "What is the average rainfall in Hanoi in July?"
  patterns:                           # optional fast path; applied to folded text (05 §3.1)
    - "\\b(weather|forecast|temperature)\\b"
  excludePatterns: []
  entities:
    - name: location
      type: sample.location
      required: true
      mapsTo: location
      prompt: { en: "Which location?" }
    - name: date_expression
      type: platform.date_expression
      required: false
      mapsTo: date
```

An entity may set `many: true`: every match is kept, in order of appearance and without repeats (at most 5),
and the entity's value is a list — "Q2 and Q3", "the early and late buckets". For a `single` intent it must
map to an array input (rule C7). Without it an entity takes one value, and a message that names two
different ones ("in Hanoi and Da Nang") is answered with a question — which one? — never with the first
(05 §3.3). If users really ask about several at once, make the entity `many` and the tool accept a list.

**Choosing the shape.** Most requests are one capability. For the rest, take the first row that fits
([deep dive 04 §3.1](../deep-dives/04-planning-and-execution.md)):

| Shape | Use it when | What the pack declares |
|---|---|---|
| A follow-up conversation | The next step depends on what the user sees first | Nothing. Tools return an `interpretation`, which is what lets a follow-up resolve (02 §5.2) |
| Several parts in one message | The parts are independent requests ("…, and what counts as a cure?") | Nothing. The platform splits the message and routes each part to its own intent (05 §4.6). Add compound cases to the routing suite (rule K10) |
| A **workflow** (§7) | The steps are a process: known in advance, repeatable, possibly changing state or needing approval | A `Workflow` manifest written with the process owner, and an intent or a button that starts it |
| An **agent** (§6) | The steps depend on what the data says, within one small domain, and only read | An `Agent` manifest: at most 12 read-only capabilities, limits, a way to decline |
| A **plan intent** | A combination of typed reads nobody authored in advance, whose outputs feed each other's inputs | `strategy: plan`, as below |

What a model sequences only reads; a sequence that changes state is always a workflow.

**`strategy: plan`** sends the request to the planner with `capabilities` as its whole catalogue (05 §5.1):

```yaml
spec:
  strategy: plan
  capabilities: [sales.revenue.read, analytics.compare_periods]    # 2–12, read-only, tier ≤ R1, no workflows
  planExamples: [plans/compare-two-periods.yaml]                    # 1–3 recommended
  entities:
    - name: periods
      type: sample.fiscal_quarter
      required: true                  # asked for before the planner runs
      many: true
```

```yaml
# plans/compare-two-periods.yaml — a request, the values found in it, and the plan an expert expects
request: "Compare sales for Q2 and Q3"
entities: { periods: ["2026-Q2", "2026-Q3"] }
tasks:
  - { task_id: first,   capability_id: sales.revenue.read, input: { period: "2026-Q2" } }
  - { task_id: second,  capability_id: sales.revenue.read, input: { period: "2026-Q3" } }
  - task_id: compare
    capability_id: analytics.compare_periods
    input_bindings: { previous: { task_id: first }, current: { task_id: second } }
```

A plan example is shown to the planner and is validated with the pack (rule C10), so it cannot drift from the
capabilities it uses. The planner may only arrange the values the platform found in the request; mark every
value the plan needs as a `required` entity, and declare on each capability which inputs, if any, are free
text (`planning.freeTextInputs`, §4.2). If a plan shape turns out to be the same every time, it is a workflow
— `aep plans report` shows which are (06 §6.5).

How the fields are used (05 §3):

| Field | Written by | Used for |
|---|---|---|
| `metadata.title`, `description` | Domain expert | Shown to the classifier model. Say *when* this intent applies, in one or two sentences, in the users' vocabulary. |
| `notFor` | Domain expert | Shown to the model. Name the nearest confusion and where it goes instead. |
| `examples` | Domain expert, from real questions | Similarity search, few-shot examples for the model, exact-match fast path, suggestion chips in a channel |
| `negativeExamples` | Domain expert, from review of misroutes | Shown to the model as "not this intent"; block a similarity fast accept |
| `patterns`, `excludePatterns` | Developer | Optional fast path for unmistakable wording and identifiers. An intent may have none. |
| `entities[].prompt` | Domain expert | The clarifying question when a required value is missing |

An intent with no patterns is normal. An intent with only patterns works but is brittle; rule K1 (§12) warns
about it.

### 8.2 EntityType

```yaml
apiVersion: aep.platform/v1
kind: EntityType
metadata: { id: sample.location, version: 1.0.0, owner: platform-samples,
            title: Location, description: A supported city. }
spec:
  extractor: gazetteer                # gazetteer | regex | enum | number | quantity | date_expression | lookup
  gazetteer: entities/locations.yaml  # canonical value -> list of aliases
  mentionPatterns:                    # optional: where a value was named, valid or not (folded text, group `value`)
    - "\\b(?:in|at)\\s+(?P<value>[\\w\\s]{2,40}?)(?:\\s+(?:today|now)|[?.!]|$)"
  label: { en: location }
```

```yaml
# entities/locations.yaml
hanoi:   ["Hanoi", "Ha Noi", "HN"]
danang:  ["Da Nang", "Danang"]
hcmc:    ["Ho Chi Minh City", "Saigon", "HCMC"]
```

Built-in types need no manifest: `platform.date_expression`, `platform.number`, `platform.quantity`,
`platform.email`.

**Values from a system of record.** A customer, a supplier, an employee or a product cannot be listed in a pack
file. Declare a `lookup` type and a read-only search capability; the platform searches as the caller and asks
the user to choose when several records match (05 §4.5).

```yaml
apiVersion: aep.platform/v1
kind: EntityType
metadata: { id: crm.customer, version: 1.0.0, owner: sales-platform,
            title: Customer, description: A customer account in the CRM. }
spec:
  extractor: lookup
  lookup:
    capability: crm.customers.search  # read-only, tier R0 or R1; usually `routable: false`
    queryArgument: q                  # the capability input that receives the user's words
    resultsPath: /items               # JSON Pointer to an array in the capability output
    valueField: customer_id           # becomes the entity value
    labelField: name                  # shown to the user and matched against the mention
    maxOptions: 5                     # more matches than this is treated as "not found — be more specific"
  mentionPatterns:
    - "\\b(?:for|of|customer)\\s+(?P<value>[\\w\\s&.-]{2,60}?)(?:[?.!,]|$)"
  label: { en: customer }
```

| Extractor | Use for | Who maintains the values |
|---|---|---|
| `enum`, `gazetteer` | Small closed lists: statuses, regions, product families | The pack (a file, versioned with it) |
| `regex` | Identifiers with a fixed shape | Nobody — the shape is the rule |
| `number`, `quantity`, `date_expression` | Amounts and dates | The platform |
| `lookup` | Anything that lives in another system and changes | That system; the pack ships only the search capability |

`mentionPatterns` are optional for every type. Without them the classifier model finds the span, at the cost of
one model call on requests a pattern would otherwise have settled.

### 8.3 KnowledgeSource

```yaml
apiVersion: aep.platform/v1
kind: KnowledgeSource
metadata: { id: sample.company_policies, version: 1.0.0, owner: platform-samples,
            title: Company policies, description: HR and workplace policy documents. }
spec:
  loader: { type: local_files, path: knowledge/company_policies, glob: "**/*.md" }   # local_files | push
  parser: markdown                    # markdown | docling
  chunking: { strategy: markdown_headings, maxTokens: 400, overlapTokens: 40, contextualize: false }
  embeddingProfile: embedding-default
  classification: internal
  trusted: false                      # true only for curated, reviewed sources; affects injection screening
  contact: "the HR service desk"      # named in the nothing-found reply; optional
  defaultAcl: ["role:employee"]
  documentAcl:
    - { match: "restricted/**", acl: ["role:hr_staff"], classification: confidential }
  permission: kb.general.read         # checked as knowledge.read
```

A document's front matter overrides the manifest for that document, and carries what only a document can know:

```markdown
---
title: How many days of annual leave do I get?
kind: approved_answer                 # default: document
questions:
  - How many days of annual leave do I get?
  - What is my holiday entitlement?
verifiedBy: hr-policy-owner
verifiedAt: 2026-11-20
validUntil: 2027-11-20                # any document may set this; an approved answer must
acl: ["role:employee"]
---
Full-time employees receive 15 days of paid annual leave per calendar year. …
```

| Field | Rule |
|---|---|
| `loader.type` | `local_files`: Markdown and plain-text files inside the pack; permissions come from `defaultAcl`, `documentAcl` and front matter. `push`: documents arrive through the ingestion API (02 §14.6), each with its own ACL. |
| `parser` | `markdown` reads `text/markdown` and `text/plain`. `docling` also reads PDF, DOCX, PPTX and HTML; it needs the platform's `docling` extra and is allowed only with `loader.type: push`. |
| `chunking.contextualize` | `true` generates a short context per chunk with a model at ingestion (05 §10.2). Costs one small call per chunk; turn it on when the retrieval suite shows chunks being missed, not by default. |
| `contact` | Whom to ask when the assistant finds nothing — a team or a channel, never a secret or a personal phone number |
| `defaultAcl`, `documentAcl` | `local_files` only. An ACL that resolves to empty fails ingestion for that document. |
| `aclSync` | `push` only, and required there — below |
| `kind: approved_answer` | An answer a named person has verified, for a question the documents answer badly or in too many places. One chunk, matched on its `questions` as well as its text, cited like any passage and shown as approved. It expires: without `validUntil` it does not ingest, and after it, it is not retrieved. |

A `push` source declares how the source system's permissions become platform principals:

```yaml
spec:
  loader: { type: push }
  parser: docling
  classification: internal
  permission: collections.policy.read
  aclSync:
    maxAgeHours: 24                   # 1–168; older than this since the last complete sync → not searched
    principalMap:
      - { from: "SP-Collections-All",      to: "role:collections_analyst" }
      - { from: "SP-Collections-Managers", to: "role:collections_manager" }
    broadPrincipals: ["Everyone", "All Staff"]   # source names that mean "more or less the whole company"
```

An incoming ACL entry that is already a platform principal (`user:`, `email:`, `role:`, `group:`) is kept; one
that equals a `from` is replaced; anything else is dropped. The full rules — including what happens to a
document left with no readers, or to confidential content readable by a broad principal — are 02 §14.5. The
`principalMap` is reviewed by whoever owns the source system's groups: it is the one place where a wrong line
gives a role documents it should not see.

**Before a source serves users**, run `aep knowledge check` (05 §10.5) and `aep knowledge calibrate --apply`
(02 §14.7) in the tenant. The first is the data owner's view of who can read what; the second sets the
relevance gate from the pack's own test questions. The procedure, the roles and the go-live criteria are in
[deep dive 03 §6](../deep-dives/03-knowledge-answers.md).

### 8.4 EvaluationSuite

```yaml
apiVersion: aep.platform/v1
kind: EvaluationSuite
metadata: { id: sample.routing, version: 1.0.0, owner: platform-samples,
            title: Routing, description: Capability and execution-mode selection for the sample pack. }
spec:
  type: routing                       # see 06 §6.2
  dataset: evaluations/datasets/routing.jsonl
  modes: [mock, live]
  profiles: [fast-classifier]
  requires: []                        # external services the suite needs, e.g. [cube, warehouse]; a run without
                                      # them reports the suite as skipped — never as passed
  repeat: 1                           # 1–8; live runs only. Above 1 the report adds `pass_k` (06 §6.2)
  gates:
    - { metric: capability_accuracy, op: ">=", threshold: 0.95 }
    - { metric: planner_avoidance,   op: "==", threshold: 1.0 }
```

A `semantic_query` suite also names what it measures —
`target: { capability: collections.metrics.query, semanticModel: collections.metrics }` — the routable agent
capability the runner invokes and the model whose coverage rules (K5–K7) count its cases. `retrieval` and
`grounding` suites name `target: { capability: <retrieval capability> }`; rule K8 counts their cases for that
capability, and calibration reads the `grounding` cases (02 §14.7).

### 8.5 McpServer

```yaml
apiVersion: aep.platform/v1
kind: McpServer
metadata: { id: sample.docs_server, version: 1.0.0, owner: platform-samples,
            title: Docs MCP server, description: Example remote MCP server. }
spec:
  transport: streamable_http
  url: "https://mcp.example.com/mcp"
  protocolVersion: "2026-07-28"
  auth: { mode: oauth_client_credentials, tokenUrl: "https://idp.example/token", clientId: aep, secret: client_secret,
          resource: "https://mcp.example.com/mcp" }
  tools:
    - { name: search_documents, descriptorHash: "sha256:3b1f…" }
```

`aep mcp inspect <url>` prints a server's tools with computed hashes so a reviewer can paste them into a
manifest after reading the descriptors.

### 8.6 SemanticModel

What an assistant may ask of a semantic layer, and the curation that makes its answers right: which measures
and dimensions are exposed, what users call them, how a dimension's values are found, and which questions have
an answer a named person has verified. It is this platform's counterpart of a Databricks Genie space or a
Snowflake semantic view with its verified queries. Runtime behaviour is in 02 §11.6 and 05 §9.1; the reasoning
in [deep dive 02](../deep-dives/02-analytical-questions.md) and [ADR-019](../decisions/ADR-019-semantic-query-service.md).

```yaml
apiVersion: aep.platform/v1
kind: SemanticModel
metadata:
  id: collections.metrics
  version: 1.0.0
  owner: collections-analytics
  title: Collections performance
  description: Case volumes, delinquent amounts, cure, promise-to-pay and contact rates by team, bucket, product and month.
spec:
  provider: cube                      # the only provider in this platform version
  connection:
    baseUrl: "http://cube:4000"       # literal; the host must be first-party (02 §19)
    view: collections                 # exactly one view — the governed facade, never a raw cube
    audience: cube                    # audience of the caller's transaction token
  classification: confidential        # the most sensitive data this model can return
  measures:
    - { name: case_count, additive: true, synonyms: [number of cases, volume] }
    - { name: total_delinquent_amount, additive: true, synonyms: [overdue amount, arrears] }
    - { name: cure_rate, synonyms: [cured share, recovery rate] }
  dimensions:
    - { name: team, values: enumerate, synonyms: [squad] }
    - name: delinquency_bucket
      values: enumerate
      synonyms: [DPD bucket, ageing bucket]
      valueAliases:
        "90+ dpd": [over 90 days, 90 plus, more than 90 days]
        "current": [not overdue, up to date]
    - { name: customer_name, values: search, untrusted: true, visibleTo: [collections_team_lead, collections_manager] }
    - { name: opened_date }
  segments:
    - { name: open_cases }
  defaults:
    timeDimension: opened_date        # used when a question gives a period without saying which date
    dateRange: null                   # e.g. "last 12 months": applied when a query names no period
    limit: 50
  limits:
    maxRows: 100                      # platform maximum 100
    enumerateMaxValues: 50            # platform maximum 200
  verifiedQueries: semantic/collections-verified.yaml
```

| Field | Rule |
|---|---|
| `measures`, `dimensions`, `segments` | An **allow-list**: a member not named here does not exist for the assistant, whatever the view contains. Names are the view's short member names. At most 60 members in total — expose what users ask about, not what the table has. |
| Titles and descriptions | Deliberately **not** in this manifest. They are written once in the semantic layer's own model, where every other client reads them too. `aep semantic check` fails a member with no description. |
| `synonyms` | The words users use that differ from the title. At most 8 per member. Add them for real vocabulary, not for variations a model already understands. |
| `additive` | `true` for a measure that may be summed across rows (counts, amounts). Required for `share_of_total`. Rates and averages are not additive. |
| `values` | How a string dimension's values are found. `enumerate`: few and stable (a status, a team, a bucket) — the platform lists them and checks every filter against the list. `search`: many or changing (a customer, a product) — found by a search, as the caller. `none`: never listed and never checked (free text). Default `search`. |
| `valueAliases` | For an `enumerate` dimension: wording that should resolve to a stored value. The key is the stored value exactly. |
| `untrusted` | `true` for text written by people outside the organisation (a customer's name, a note). Such a dimension may not be `enumerate`, and the model's `values` and `query` tools must declare `outputTrust: untrusted` (rule S17). |
| `visibleTo` | Roles for which the member is described to the model. Presentation only — it stops the assistant proposing members a caller's data policy would refuse. The semantic layer still enforces. |
| `defaults.dateRange` | Applied only when a query has no period, and always shown to the user as "(default period)". |
| `classification` | Every `semantic` tool on the model declares a `dataClassification` at least this high. |

**Verified queries** — `semantic/collections-verified.yaml`, a list:

```yaml
- id: cure_rate_by_team
  questions:                          # how people really ask it
    - Which team has the highest cure rate?
    - Cure rate by team
    - Rank the teams by cure rate
  query:                              # exactly the input of the query operation (02 §11.6)
    measures: [collections.cure_rate]
    dimensions: [collections.team]
    order: [{ member: collections.cure_rate, direction: desc }]
  parameters: [date_range, collections.delinquency_bucket]   # a period, or a filter on this dimension, may be
                                                             # added or changed and the answer is still verified
  verifiedBy: lan.nguyen              # a person who checked the result against a trusted report
  verifiedAt: 2026-12-01
  note: Use the governed cure_rate measure. Never average per-bucket rates.
```

A verified query does three jobs. It is an **example** — the nearest three are shown to the agent with every
question, which is how the agent learns the model's idioms without a page of instructions. It is a **mark of
trust** — an answer whose query matches one carries `verified` (who, when), and channels show it. And it is a
**regression test** — `aep semantic check` runs each one. At most 100 per model; five to twenty well-chosen
ones cover most of what a team asks.

There is no free-text instruction field. In order of preference, a rule about the data belongs in: the
semantic layer itself (a measure, a segment, a description); a verified query and its `note`; and only then the
agent's prompt. Instructions are the weakest of the three and the hardest to test.

**The pattern a pack follows.** Three `semantic` tools on the model (`describe`, `values`, `query`), each behind
a non-routable capability; one agent whose `allowedCapabilities` are those three and whose `context` calls
`describe` with the question (§6); one routable agent capability with `response.numericGrounding: true`. The
collections pack is the worked example ([usecases/02 §4–§5](../usecases/02-collections-pack.md)), including the
reference prompt and output schema to copy.

**Checking a model against the live semantic layer.** Validation (§12) is static. `aep semantic check --model
<id> --as <user>` is the live half, run before a release is submitted and listed in the review checklist (§10):

| Check | Fails when |
|---|---|
| Members | A declared member is missing from the view for a user expected to see it; a visible member has no description |
| Values | An `enumerate` dimension has more values than `limits.enumerateMaxValues`; a `valueAliases` key is not a stored value; two values of one dimension share a value key |
| Verified queries | One does not validate or execute for a user who can see all its members |

---

## 9. Lifecycle

`draft → validated → security_review → approved → active → deprecated → retired`, with `rejected` and
`suspended` as side exits. A release moves as a unit; every item in it carries the release's status.

| Transition | Who | Preconditions |
|---|---|---|
| *(submit)* → `draft` | `platform.registry.submit` | Bundle parses |
| `draft` → `validated` | Automatic | All validation rules pass (§12); pack unit tests and `opa test` pass in the submitting pipeline |
| `validated` → `security_review` | Submitter | — |
| `security_review` → `approved` | `platform.registry.review`, **not the submitter** | Review checklist recorded in the comment; trust tier decided; every coverage warning in the validation report (§12, K1–K11) is either fixed or accepted by rule id in the comment |
| `security_review` → `rejected` | `platform.registry.review` | Comment required |
| `approved` → `active` | `platform.registry.activate` | Signature verified (outside `dev`); every suite in the release has a passing run recorded **for this release** (`aep eval run --release <id>`) in the mode `AEP_EVAL_GATE_MODE` requires; no id/version collision with another pack; if the pack ships a policy file, the running policy bundle contains exactly that file (04 §4.2) |
| `active` → `deprecated` | `platform.registry.activate` | A newer version is active, or a retirement date is set |
| `deprecated` → `retired` | `platform.registry.activate` | No in-flight workflow pins the version (or `force` with a comment) |
| `active`/`deprecated` → `suspended` | `platform.killswitch` | Reason required |
| `suspended` → `active` | `platform.registry.activate`, **not the person who suspended** | Comment required |

Activating a release sets the previous active version of each of its items to `deprecated` in the same
transaction and bumps `control.registry_revision`. Every transition writes `control.registry_transitions` and
an audit event under tenant `_platform`.

In `dev` and `test` only, `AEP_REGISTRY_AUTO_APPROVE=true` walks autoloaded packs straight to `active` so a
developer can iterate. The switch is refused elsewhere.

Activation makes a pack *available*. A tenant sees nothing until an administrator **enables** it for that
tenant (`PUT /v1/admin/tenants/{id}/packs/{pack_id}`), which also seeds the pack's role bindings.

---

## 10. Trust and signing

| Tier | Meaning | How tools run | Granted to |
|---|---|---|---|
| `trusted_in_process` | The pack's Python runs inside the platform process with its privileges | `python` adapter | First-party packs that passed code review and are built into the platform image |
| `isolated_remote` | The platform never runs the pack's code | `http`, `mcp` and `semantic` adapters only — all declarative; the validator rejects `type: python` | Everything else (the default) |

**Bundle.** `aep pack build <dir>` produces a deterministic archive (sorted entries, zeroed timestamps and
ownership, no `tests/`, `scripts/` or caches) and prints its SHA-256 — the release's `content_hash`.

**Signature.** `cosign sign-blob --bundle pack.sig <archive>` in the pack's pipeline. On submission outside
`dev`, the registry verifies the signature and requires the signer identity to be listed in
`AEP_PACK_TRUSTED_SIGNERS`. Unsigned or unknown-signer bundles cannot reach `active`.

**Review checklist** for `security_review`, recorded with the decision: new permissions and who gets them; every
tool's egress hosts and secrets; every side-effecting capability's tier, idempotency and approval text; data
classifications; for each knowledge source, its ACL rules or `principalMap` and the output of `aep knowledge
check` (who can read how much, what is quarantined, what expires); policy file reviewed; evaluation results; for each semantic model, the output
of `aep semantic check` as two different users, which dimensions are `enumerate` (their values reach a model)
and which are marked `untrusted`; for `trusted_in_process`, the Python diff.

---

## 11. Tool SDK

`aep.sdk` is the entire public surface. It is small on purpose: a pack that needs more than this is reaching
into the platform.

| Symbol | Purpose |
|---|---|
| `aep.sdk.tools.tool` | Decorator that registers a coroutine as a tool implementation |
| `aep.sdk.tools.ToolContext` | What a tool is given (02 §11.2) |
| `aep.sdk.tools.ToolError` | Raise for an expected failure, with a `tool.*` code |
| `aep.sdk.testing` | `FakeToolContext`, `assert_tool_contract`, `load_manifest` |

### 11.1 Writing a tool

```python
# domain_packs/sample_pack/tools/weather.py
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from aep.sdk.tools import ToolContext, ToolError, tool

_OBSERVATIONS = {
    "hanoi":  {"temperature_c": 24.0, "condition": "cloudy"},
    "danang": {"temperature_c": 27.5, "condition": "sunny"},
    "hcmc":   {"temperature_c": 31.0, "condition": "rain"},
}


class CurrentWeatherInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    location: str
    units: Literal["metric", "imperial"] = "metric"
    date: str | None = None


class CurrentWeatherOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    location: str
    temperature_c: float
    condition: Literal["sunny", "cloudy", "rain", "storm"]
    observed_at: datetime
    provider: str


@tool(id="weather_provider.current", version="1.0.0")
async def current_weather(args: CurrentWeatherInput, ctx: ToolContext) -> CurrentWeatherOutput:
    observation = _OBSERVATIONS.get(args.location)
    if observation is None:
        # An expected, typed failure. The platform turns it into a clarification
        # or a plain "not found" — never into an invented answer.
        raise ToolError("tool.entity_not_found", f"No observation for location '{args.location}'.",
                        details={"entity": "location", "value": args.location})
    return CurrentWeatherOutput(location=args.location, observed_at=ctx.now(), provider="mock", **observation)
```

Rules for tool authors:

1. **One narrow operation.** Typed inputs, typed outputs, `extra="forbid"`.
2. **Never read identity from anywhere but `ctx`.** No environment variables, no global clients.
3. **Network only through `ctx.http`.** A client built any other way bypasses the egress allow-list; the pack
   linter rejects imports of `httpx`, `requests`, `urllib`, `socket` and `subprocess` in pack code.
4. **Secrets only through `await ctx.secret(name)`.** Never log them, never return them.
5. **Raise `ToolError` for expected failures.** Use the catalogue codes so retry behaves correctly:
   `tool.upstream_unavailable` and `tool.timeout` are retried; `tool.business_rule` and
   `tool.entity_not_found` are not.
6. **Side-effecting tools forward `ctx.idempotency_key`** to the system of record and treat "already done" as
   success, returning the original result.
7. **Report success only from the system of record's response.** If the upstream answer is ambiguous, raise.
8. **Time comes from `ctx.now()`**, so tests are deterministic.

### 11.2 Testing a tool

```python
# domain_packs/sample_pack/tests/test_weather.py
import pytest
from aep.sdk.testing import FakeToolContext, assert_tool_contract
from aep.sdk.tools import ToolError
from sample_pack.tools.weather import CurrentWeatherInput, current_weather


def test_contract_matches_manifest() -> None:
    # Fails if the Pydantic models and the JSON Schemas in the manifest have drifted apart.
    assert_tool_contract(current_weather, "tools/weather-current.yaml")


async def test_known_location() -> None:
    out = await current_weather(CurrentWeatherInput(location="hanoi"), FakeToolContext(tenant_id="acme"))
    assert out.temperature_c == 24.0


async def test_unknown_location_is_a_typed_error() -> None:
    with pytest.raises(ToolError) as err:
        await current_weather(CurrentWeatherInput(location="atlantis"), FakeToolContext(tenant_id="acme"))
    assert err.value.code == "tool.entity_not_found"
```

---

## 12. Validation rules

`aep registry validate <pack dir>` (and `POST /v1/registry/validate`) runs all of these and reports every
failure, each with a rule id, a file and a JSON path.

**Structure**

| Id | Rule |
|---|---|
| V1 | Every manifest parses, has a known `kind`, and validates against that kind's JSON Schema (`aep/schemas/manifests/<kind>.json`) |
| V2 | Ids match the grammar; ids are unique per kind within the pack; versions are valid semver |
| V3 | Every referenced file exists inside the pack; no absolute path, no `..` |
| V4 | Every referenced JSON Schema is valid draft 2020-12 and sets `additionalProperties` explicitly on objects |
| V5 | `platformCompat` includes the running platform version |

**References**

| Id | Rule |
|---|---|
| R1 | Every `toolRef`, `agentRef`, `workflowRef`, knowledge source, entity type and capability named anywhere resolves — in this pack or in a declared dependency |
| R2 | Every permission used is declared in `pack.yaml` and begins with one of the pack's own domains |
| R3 | Every role-binding permission is declared by this pack |
| R4 | No id collides with an active item owned by another pack |

**Contracts**

| Id | Rule |
|---|---|
| C1 | Tool: for `type: python`, the entry point imports, is decorated with `@tool`, and its id and version equal the manifest's |
| C2 | Tool: the Pydantic input and output models generate schemas equivalent to the manifest's |
| C3 | Tool: `type: python` only in a pack whose granted tier is `trusted_in_process` |
| C4 | Capability → tool: every required tool input is satisfiable from the capability input schema; the tool output satisfies the capability output schema |
| C5 | Capability → agent / workflow: schemas are equal |
| C6 | Workflow: step ids unique; references resolve to declared inputs or earlier steps' output schemas; the step graph is acyclic; `output` references resolve |
| C7 | Intent with `strategy: single`: every `mapsTo` names a property of the primary capability's input schema; every required capability input is covered by an entity, a schema default or an `inputDefaults` entry — or is marked askable by an entity `prompt`; an entity with `many: true` maps to a property of type `array`. With `strategy: plan`, `mapsTo` is not used |
| C8 | Templates: each response and approval template renders against an example generated from the schema, in a sandboxed environment |
| C9 | Agent `context`: at most two entries; each names a capability in `allowedCapabilities`; each argument is a literal or `$input.<property>` naming a property of the agent's input schema; together they satisfy the capability's required inputs |
| C10 | Intent `planExamples` (only with `strategy: plan`; at most 3): each file parses; its `tasks` use only the intent's `capabilities`; and it passes the plan checks of 02 §9.3 that need no caller and no tenant — 1–3, the type part of 4, 6–15 — as a `planner` plan, with capabilities resolved from the pack being validated and its declared dependencies, and the example's `entities` and `request` as grounding |
| C11 | Capability `planning.freeTextInputs`: each entry names a top-level string property of the input schema whose `maxLength` is at most 500 |

**Safety**

| Id | Rule |
|---|---|
| S1 | `sideEffect: true` ⇒ tier ≥ R2 and (`idempotent: true` or compensated wherever used) |
| S2 | Tier R3 ⇒ `approval.summaryTemplate` present |
| S3 | A capability's tier ≥ its tool's `riskTier`; a workflow capability's tier ≥ the maximum of its steps |
| S4 | Agent `allowedCapabilities`: no side effects, tier ≤ R1, not `agent` or `workflow` type |
| S5 | Agent and capability limits within platform maxima; an agent's `allowedCapabilities` has at most 12 entries; `longTermMemory` false |
| S6 | No tool input schema has a property whose name or description indicates free-form `sql`, `query_string`, `command`, `script`, `code`, or an unconstrained `url` (a `format: uri` property must carry an `enum` or a `pattern` anchored to a host) |
| S7 | HTTP tools: the URL host is literal; no argument placeholder appears in the scheme, host or port |
| S8 | `egress.allowedHosts` contains no wildcard-only entry and no IP literal in a private range unless the pack is `trusted_in_process`; a tool using `auth.mode: transaction_token` lists only first-party hosts (`AEP_FIRST_PARTY_HOSTS`) |
| S9 | Policy file: package is `aep.packs.<pack id>`; defines only `deny` and `require_approval`; uses no network, runtime or crypto built-ins; `opa test` passes |
| S10 | Knowledge source with `loader.type: local_files`: `defaultAcl` non-empty; `classification` set; no `aclSync`; `parser` is `markdown` |
| S11 | Intent patterns and entity `mentionPatterns` compile and pass the backtracking check (no nested quantifiers over overlapping classes); at most 20 patterns per intent and 5 per entity type; every `mentionPatterns` entry has a named group `value`; an intent has at least one pattern or one example |
| S12 | No manifest, prompt, template or fixture contains a string matching a secret pattern |
| S13 | Pack Python imports nothing from `aep` except `aep.sdk`, and none of `httpx`, `requests`, `urllib`, `socket`, `subprocess`, `os.system`, `eval`, `exec` |
| S14 | An `EvaluationSuite` of type `retrieval` has at least one case with `forbidden_documents`; a pack with any routable capability has at least one `routing` suite |
| S15 | A `lookup` entity type names a capability that resolves (R1), is not side-effecting, has tier R0 or R1 and execution type `tool`; `queryArgument` is a string property of its input schema; `resultsPath` resolves to an array in its output schema whose items declare `valueField` and `labelField`; `maxOptions` is between 2 and 10 |
| S16 | A `semantic` tool: `modelRef` resolves (R1); `operation` is one of the three; it declares no schemas; `sideEffect` is false and `riskTier` is R0 or R1; `connector.auth.mode` is `transaction_token` with exactly the model's `audience` — a shared service credential is rejected, because the semantic layer must see the caller; `egress.allowedHosts` is exactly the host of the model's `baseUrl`; `dataClassification` is at least the model's `classification` |
| S17 | A `SemanticModel`: `provider` is known; `baseUrl` has a literal first-party host; member names are unique and at most 60; `defaults.timeDimension`, every `valueAliases` owner and every member in a verified query is declared; `valueAliases` only on an `enumerate` dimension; an `untrusted` dimension is not `enumerate`, and when the model has one, its `values` and `query` tools declare `outputTrust: untrusted`; limits within the platform maxima; each verified query validates against the query input schema, has an id unique in the model, at least one question, `verifiedBy` and `verifiedAt`, and `parameters` naming only `date_range`, `compare_date_range` or a declared dimension; no two verified queries share a folded question; at most 100 verified queries |
| S18 | Knowledge source with `loader.type: push`: `aclSync` present with `maxAgeHours` between 1 and 168; no `defaultAcl` or `documentAcl`; every `principalMap.to` is a `role:` or `group:` principal and no `from` repeats; `classification` set. Any knowledge source: a `confidential` or `restricted` classification never appears with a `tenant:` principal in `defaultAcl` or a `documentAcl` rule; `contact` is at most 120 characters (it is shown to users, and S12 applies to it as to any manifest string); `parser: docling` only with `loader.type: push` |

| S19 | Intent with `strategy: plan`: `capabilities` has 2 to 12 entries; each is `sideEffect: false`, tier R0 or R1, and not of type `workflow`. `planExamples` only with `strategy: plan` |

**Coverage** — severity `warning`. These never fail validation; they are what a reviewer checks before a
release may serve real users (§9), and what the onboarding procedures in
[deep dive 01 §6](../deep-dives/01-understanding-requests.md),
[deep dive 02 §6](../deep-dives/02-analytical-questions.md),
[deep dive 03 §6](../deep-dives/03-knowledge-answers.md) and
[deep dive 04 §6](../deep-dives/04-planning-and-execution.md) are designed to satisfy.

| Id | Warning |
|---|---|
| K1 | A routable intent has fewer than 8 examples, or has patterns but no examples |
| K2 | A required entity has no `prompt` |
| K3 | The pack's `routing` and `intent` suites together have fewer than 10 cases for a routable intent, or fewer than 10 cases expecting no intent |
| K4 | A dataset case's text equals an intent example after folding; or two intents in the pack share a folded example; or a positive example of one intent matches a pattern of another |
| K5 | A semantic model has fewer than 5 verified queries, or declares a member that no verified query uses (exposed, but nobody has checked an answer that depends on it) |
| K6 | The pack's `semantic_query` suites whose `target.semanticModel` is a given model together have fewer than 30 cases, fewer than 5 cases expecting `cannot_answer`, or cases for only one user |
| K7 | A `semantic_query` case's question equals a verified query's question after folding — that measures recall of an example, not the ability to answer |
| K8 | For a retrieval capability, the pack's `retrieval` suites together have fewer than 20 cases, or its `grounding` suites fewer than 12 cases, fewer than 3 cases expecting `insufficient`, or cases for only one user — too few to calibrate the relevance gate or to notice an answer that should have been declined |
| K9 | A `local_files` knowledge source contains an approved answer whose `validUntil` is within 30 days or already past |
| K10 | A pack with two or more routable intents whose `routing` suites together have fewer than 5 compound cases (`expected_parts`), or fewer than 5 single-request cases whose text trips the compound hint (05 §3.5) — the look-alikes that show a request is not being split by mistake |
| K11 | An intent with `strategy: plan` that has no plan example, or for which the pack's `planner` suites have fewer than 10 cases or fewer than 2 expecting `not_possible` |

---

## 13. Adding a pack — the walkthrough

For a new use case, in order:

0. **Collect real questions with a domain expert** — 150 to 300, from logs, tickets and interviews — and group
   them into jobs. This inventory drives everything below; the procedure and the go-live criteria are in
   [deep dive 01 §5–§6](../deep-dives/01-understanding-requests.md). A pack built without it passes its own
   tests and fails its users.
1. **List the capabilities** the use case needs, each as verb-on-noun with its risk tier. Decide for each
   whether it is a tool, a retrieval, an agent or a workflow — choose the simplest that works. Sort the
   requests that take more than one step into shapes with the **process owner** (§8.1, "Choosing the shape"):
   most need nothing built; a process becomes a workflow; the procedure and go-live criteria are in
   [deep dive 04 §6](../deep-dives/04-planning-and-execution.md).
2. `aep pack new <pack_id>` scaffolds the directory.
3. Write the **JSON Schemas** first. They are the contract everything else is checked against.
4. Write the **tools** (or HTTP/MCP manifests) and their unit tests.
5. Write the **capability manifests**: permission, tier, classification, response mode.
6. Write **intents and entity types**: description, `notFor`, at least eight examples per intent,
   a clarifying `prompt` for each required entity, and a `lookup` type with its search
   capability for every value that lives in another system. Patterns are optional.
7. Write **workflows** for anything that changes state, from the steps the process owner stated; write
   **agents** only where a read needs judgement; declare a **plan intent** only for a combination of reads
   nobody could author, with its plan examples.
8. Add **knowledge sources** (§8.3): decide with the data owner which documents belong and who reads them —
   ACL rules for files in the pack, a `principalMap` for a source that is pushed; with the domain expert, mark
   what expires and write approved answers for the questions the documents answer badly. The procedure and
   go-live criteria are in [deep dive 03 §6](../deep-dives/03-knowledge-answers.md).
   For questions about numbers, add a **semantic model** (§8.6):
   with the analytics engineer and the domain expert, map the inventory's metric questions to measures and
   dimensions, expose only those, decide how each dimension's values are found, and verify the ten to twenty
   most-asked questions. The procedure and go-live criteria are in
   [deep dive 02 §6](../deep-dives/02-analytical-questions.md). No Python is needed: the three tools are declarative.
9. Add **policies** only for rules the baseline does not already express.
10. Write **evaluation suites** — routing first, then one per capability type — and the mock-LLM fixtures they
    need. Routing and intent cases are held-out questions from step 0, never copies of the examples, and include
    at least ten that the pack should decline, five that ask two things at once and five that only look as if
    they do.
11. `aep registry validate domain_packs/<pack_id>` until there are no errors and the coverage warnings are
    understood; `pytest domain_packs/<pack_id>/tests`; for each semantic model, `aep semantic check` as at
    least two users with different data access; for each knowledge source, `aep knowledge check --strict` and
    `aep knowledge calibrate` in the tenant that will use it.
12. In `dev`: add the pack to `AEP_PACKS_AUTOLOAD`, restart, enable it for a tenant, try it with `make aep-ask`.
13. Build, sign and submit the release; take it through review and activation (§9).

At no step is a file under `aep/` edited. If one seems necessary, the platform is missing an extension point —
raise it as a platform change, do not work around it in the pack.

---

## 14. Versioning and compatibility

| Change | Version bump |
|---|---|
| Description, examples, prompt wording, template text | Patch |
| New optional input property; new output property; new capability, intent or tool in the pack | Minor |
| Removed or renamed property; newly required input; changed type; narrowed enum; changed permission; raised tier | Major |

The validator computes a `contract_hash` over each item's spec and schemas and compares the new version against
the active one: a breaking difference without a major bump fails rule V2. Two major versions of a capability may
be active through the deprecation window; plans pin the exact version they were validated against.

The platform's own compatibility promise to packs: within a platform major version, `aep.sdk`, the manifest
schemas under `apiVersion: aep.platform/v1`, and the error catalogue's existing codes do not change
incompatibly. A breaking change is a new `apiVersion`, supported alongside the old one for at least two
platform minor releases.
