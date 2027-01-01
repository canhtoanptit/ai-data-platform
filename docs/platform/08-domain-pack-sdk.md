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
    tools/*.py                # Python tool implementations (with a tools/__init__.py: the import checks of CI see only packages)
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
    evaluations/evaluators/*.yaml      # kind: Evaluator — a judging model for one failure (§8.7)
    evaluations/datasets/*.jsonl
    evaluations/fixtures/llm/*.yaml    # mock-LLM fixtures (05 §12.4)
    tests/                    # the pack's own unit tests
    README.md
```

One manifest per file. The file name is free; identity comes from `metadata.id`.

A pack contributes nothing to the console: its capabilities appear there from their manifests, and a use
case's own application is an entry in the console's links file (04 §9.9), not a part of the pack.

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

**Reading a pack.** The loader reads YAML with a safe loader only, never imports or runs anything the pack
contains, and follows no symlink (a symlink to a file or a directory is rule V3, and so is a path outside the
pack). It bounds what it reads, and a file over a bound is not read: 1 MiB for a manifest, schema, prompt, template or other
text file and 8 MiB for a `.jsonl` dataset (rule V1, naming the file); 5000 files and 64 MiB in all (rule V1). The bounds are the loader's, not
the pack's to raise.

### 2.1 A stored release is self-contained for serving

**A request never opens a pack's files.** When a pack is installed the registry resolves into each stored item
everything the request path will need from the files its manifest names:

| What the manifest names | Where it is stored |
|---|---|
| JSON Schemas (`schemas/…`) | `input_schema`, `output_schema` of the item, resolved |
| A gazetteer file | the entity type's `manifest.spec.values` (canonical value → aliases), beside the path |
| A template (`templates/…`, with its locale siblings `<name>.<lang>.md.j2`) or a prompt (`prompts/…`) | the item's `files` column: `{ "<path as written in the manifest>": "<text>" }`; a sibling under its own path |

`files` holds what the validator's own list of referenced paths finds under `templates/` or `prompts/` (the check
of rule V3 and the installer share it), so a path the validator checks is a path the installer stores. The
platform reads it from the registry snapshot (`CapabilityView.files`, `AgentView.files`, `EvaluatorView.files`),
never from the pack directory; a test fails any module outside a short list of commands and jobs that reads the
packs directory. A file a request needs that the installer does not yet store is added to `build_items` in the
same change as the code that needs it. What is stored is bounded (rule V6).

Not stored, because the request path does not need them: knowledge documents a source loads from the pack,
evaluation datasets and fixtures, the pack's tests, the policy file (it is built into the policy bundle), and
Python code (the image is its only source, §10.1). An operator's command or a job reads those, given the pack
directory or the bundle. The contract hash (ADR-004: the spec and the schemas) does not change when a template,
a prompt or a gazetteer changes; the release's `content_hash` covers every file. So a release that changes
only manifests, templates, prompts or gazetteers needs no new image.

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
    # optional per permission — sensitive: true (a grant two people should decide; see below)
  roleBindings:                      # copied into control.role_bindings when a tenant enables the pack
    - principal: "role:employee"
      permissions: [weather.read, kb.general.read, sales.revenue.read, analytics.compare, sample.briefing.read]
    - principal: "role:procurement_requester"
      permissions: [procurement.po.request]
  tenantConfigSchema: schemas/tenant-config.json     # optional: shape of control.tenant_packs.config
  dataProtection:                    # optional: what counts as an identifier in this domain
    identifiers:
      - id: po_number
        label: purchase order number
        pattern: "\\bPO-\\d{6}\\b"
        examples: ["PO-104522"]
        owner: procurement-data-owner
  quality:                           # optional: how this pack's answers are judged after launch (06 §6.7, §8.4)
    owner: people-operations         # who is accountable for the objectives
    reviewPermission: null           # a permission of this pack whose holders may review answers that used
                                     # a tool; null = nobody can (02 §5.11)
    failureModes:                    # at most 20; replaces the platform's starting list
      - { id: wrong_figure, title: Wrong figure,
          description: The number shown is not the one the system of record gives for what was asked. }
      - { id: should_have_declined, title: Should have declined,
          description: An answer was given where the data or the documents do not support one. }
    objectives:
      - { capability: kb.policies.search, minPassShare: 0.90 }
```

`dataProtection.identifiers` tells the platform what it cannot know by itself: the shapes of this domain's
identifiers — an account number, a case reference, a national identity number. For every tenant that enables
the pack they are redacted from logs, audit details and traces like any other personal data (04 §9.2), and in
a result's text they are kept only when the run actually read them (02 §20.5). At most 20; rule SF30 checks
each. The list is written with the data protection owner, whose name goes in `owner`.

`quality` says how the pack's answers are judged once people use it. `failureModes` is the vocabulary a
reviewer chooses from when failing an answer (02 §5.11): an id, a title, and one sentence on how to
recognise the failure, written by the use case's expert. Without the block the platform's starting list
applies (`aep.quality.DEFAULT_FAILURE_MODES`):

| `id` | Title | Description |
|---|---|---|
| `misunderstood` | Misunderstood the question | The answer is about something other than what was asked. |
| `wrong_figure` | Wrong figure | A number shown is not the one the system of record gives for what was asked. |
| `wrong_explanation` | Right figure, wrong explanation | The numbers are right and the text says something they do not support. |
| `unsupported_statement` | Unsupported statement | The answer states something its quoted passages do not say. |
| `missed_content` | Missed what the documents say | The documents hold the answer, or part of it, and the answer left it out. |
| `should_have_declined` | Should have declined | An answer was given where the data or the documents do not support one. |
| `should_have_answered` | Should have answered | The assistant declined or asked again when it had what it needed. |
| `wrong_action` | Wrong action or arguments | The action proposed, or a value in it, is not what the request called for. |

`other` is always available and is never declared. The list is expected to change as reviews turn up failures nobody named; a verdict records the
pack version its mode came from. `objectives` states, for each capability the expert is to judge, the
smallest share of randomly sampled answers they should pass (06 §8.4) — and by listing a capability it
selects it for the weekly random sample (02 §5.11). List the capabilities whose answers a model composes;
one that looks a figure up and shows it through a template is checked by its tests.

`reviewPermission` names one of the pack's own permissions. An answer drawn from documents alone can be
reviewed by anyone with the platform's review permission who may read those documents. An answer that
used a tool cannot: what the tool returned was decided by another system for that caller, and the platform
does not know what a second person would have been given. Holders of `reviewPermission` may review those
answers — which means reading what colleagues were told, with data the holder might not reach themselves.
Declare the permission `sensitive: true`, give it no default binding, and tell the tenant who it is meant
for: people who already see the whole of this use case's data. Without it, answers that used a tool have
no reviewer and no quality figure. Rule C15 checks the block; rule K16 warns about a capability whose
answers a model composes and which has no objective, and about an objective nobody could review.

Rules: `metadata.id` equals the directory name and, when set, `pythonPackage`. Every permission used by any
manifest in the pack must be declared here and must start with one of the pack's own domains (the first segment
of its capability ids) — a pack cannot mint `platform.*` or another pack's permissions.

`sensitive: true` marks a permission whose grant should be a decision by two people: in a tenant, binding it
waits for a second administrator and cannot name a broad principal (04 §4.7, 02 §21.2). The platform also
computes it — a permission that gates a tier R3 capability or one classified `restricted` is sensitive
whatever the manifest says — so the flag is for what the tiers do not show: a read of personal data, a report
only managers should see.

`roleBindings` are **defaults**, written in the pack's vocabulary of roles. A tenant whose directory uses
other names binds the pack's permissions to its own groups and suppresses these; a suppressed default stays
suppressed when the pack is upgraded. A default cannot name a `service:` principal, a default that grants a
sensitive permission cannot name `role:employee` (rule R3), and the review of a release reads every default
that grants a sensitive permission (§10). When a pack with such a default is enabled for a tenant, the
enabling waits for that tenant's access administrator, or a second operator, to confirm it (04 §4.7): the
pack's author proposes who gets what; someone answerable for the tenant accepts it.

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
    externalCommunication: false      # true when the tool can reach a host outside the enterprise (rule SF27)
    boundedOutput: false              # true: the output can only choose among listed values (§7, rule SF29)
    undoes: []                        # capability ids this one reverses, when it is used as a compensation (§7)
  approval:
    mode: policy                      # none | policy | always
  confirmation:
    mode: auto                        # auto | always | never — the requester confirms the resolved action (§4.3)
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
| `retrieval` | `knowledgeSources: [<id>…]` and the optional settings below | Input schema is fixed: `{ "question": string }` (the manifest declares no `inputSchema` or `outputSchema`; writing one is an error, rule C4), and `question` is filled from the user's message without the manifest saying so (`$ctx.message`, §4.2). Output schema is `RagAnswer` (02 §14.3). |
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
| `risk.sideEffect: true` | Requires `tier` ≥ R2 and one of: `idempotent: true`, a `reconcile` look-up, or a compensation on every workflow step that uses it |
| `risk.idempotent: true` on a write | The tool must say how: `idempotency.supported: true` (the system of record returns the first result for a repeated key) or `idempotency.natural: true` (the operation sets a state; repeating it changes nothing). The platform replays an unanswered call on the strength of this claim (rule SF26) |
| `risk.undoes` | The capabilities this one reverses. A workflow step may name a capability as its `compensation` only if that capability lists the step's capability here (rule SF24) |
| `risk.tier: R3` | Requires `approval.summaryTemplate` |
| `risk.tier: R4` | Allowed in a manifest so the capability is *visible as prohibited*; it can never execute |
| `approval.mode: always` | Approval on every call regardless of tier |
| `approval.approverPrincipals` | Defaults to `["role:approver"]`. Used when the capability declares no `approval.routes` |
| `approval.routes` | Ordered list choosing approvers from the arguments (§4.3). The first entry whose `when` conditions all hold applies; the last has no `when` |
| `approval.acknowledgements` | At most five statements, each at most 200 characters, that an approver must tick to approve. For tier R3; written by the control owner; shown verbatim |
| `approval.escalation` | `{ afterSeconds, principals }` — principals who also become eligible when a request has waited that long. May also be set per route |
| `confirmation.mode` | `auto` (default): the requester confirms when the request came from a sentence or from an agent's proposal. `always`: also from a form. `never`: allowed only for tier R2 with `reversible: true`; it does not apply to a request started from an agent's proposal, which is always confirmed |
| `reconcile` | `{ capability, input }` — a read-only capability that answers whether this write happened, used when a call was sent and not answered (§4.3). Tier R3 requires it unless `risk.idempotent: true` |
| `proposal.summaryTemplate` | One-sentence Jinja2 template, written inline in the manifest (not a file), over the capability's input, shown when an agent proposes this capability (§6). Required for every capability an agent lists under `mayPropose` |
| `approval.summaryTemplate`, `approval.consequences` | Jinja2 template file and a list of template strings rendered with the resolved arguments; shown verbatim to the requester who confirms and to the approver. Without a summary template they see the capability's title only (warning K12) |
| `approval.expirySeconds` | Default from tenant settings; maximum 7 days |
| `executionType: workflow` | The capability's tier must be ≥ the highest tier among its steps. Approval is demanded at the side-effecting **step**, not at the workflow capability itself, because that is where the concrete payload exists. |
| `response.mode: template` | A template file must exist for locale `en`; other locales are `<name>.<lang>.md.j2`. Every value a response template interpolates is escaped for Markdown, so text from a tool cannot become a link, an image or a heading; a value used as a link target goes through the `url` filter, and the link is kept only if its host is on the tenant's allow-list (02 §20.4). Approval, confirmation and proposal templates produce plain text: their values are cleaned, not escaped (05 §13). No filter switches either off (rule C13) |
| `risk.externalCommunication` | Must be `true` when the capability's tool lists an egress host that is not internal to the deployment, or is an MCP tool on an outside server (02 §20.8). Reading from outside is sending to outside: the arguments are a message. Such a capability needs approval in a run that has read untrusted content, and an agent that has read untrusted content cannot call it at all |
| `risk.boundedOutput` | `true` only with `sideEffect: false`, execution type `tool` or `agent`, and a *closed* output schema: an object with `additionalProperties: false` whose properties are booleans, enums of at most 50 values, integers whose range is at most 100, arrays of unique enum values, or such objects — no free string, no date, no other number (rule SF29). Its result does not taint the run even though it read untrusted text (§7; 02 §20.7), and it is the output alone: no interpretation, no artifacts, no citations. A later step that would send the value outside the enterprise, directly or through other steps, is treated as tainted |
| `inputDefaults` values | A literal, or one of `$ctx.locale`, `$ctx.timezone`, `$ctx.today`, `$ctx.now`, `$ctx.message`. `$ctx.message` is the user's own message, cleaned — for a string input only. An agent capability whose input is the user's question declares `question: $ctx.message`; without it the intent has a required input nothing fills, which rule C7 rejects and which at run time would ask the user what their question is. Each `$ctx.…` value is resolved once per task and kept (05 §7), so a write that waits overnight for its approver still runs with the day it was asked on |
| `response.mode: passthrough` | The output is the reply's `data`. If the output schema has a top-level string `answer`, that is the reply's text: it is shown through the output guards like any text a model wrote, and `response.numericGrounding: true` checks its numbers against the cited results (05 §13) |
| `planning.freeTextInputs` | Names of string inputs a model-written plan may fill with its own words — a question for a document capability or an agent. Every other literal in such a plan must be traceable to the request (02 §9.3 check 15). Each named input must be a top-level string property with `maxLength` ≤ 500 (rule C11). A `retrieval` capability's `question` is free text without being listed. Leave it empty for identifiers, dates, names and amounts. |
| `data.redact*Fields` | Dotted paths into the input or output; applied before anything is stored or logged |

### 4.3 A capability that changes something

Everything a write needs beyond a read is declared here, and reviewed by the people named in
[deep dive 05 §5](../deep-dives/05-governed-actions.md): the control owner, the process owner and the owner of
the system of record.

```yaml
apiVersion: aep.platform/v1
kind: Capability
metadata: { id: collections.promise.create, version: 1.0.0, owner: collections,
            title: Record a promise to pay, description: Record a customer's promise to pay on an open case. }
spec:
  domain: collections
  executionType: tool
  routable: false                     # reached through a workflow that first reads the case
  implementation: { toolRef: collections_api.promise_create@1 }
  inputSchema: schemas/promise-create-input.json     # case_id, case_version, amount, due_date
  outputSchema: schemas/promise-create-output.json
  authorization:
    permission: collections.promises.write
    policyArguments: [amount]         # what policy and pack rules may see of the payload
  risk: { tier: R3, sideEffect: true, reversible: true, idempotent: false, externalCommunication: false }
  confirmation: { mode: auto }
  approval:
    mode: policy
    summaryTemplate: templates/promise-summary.md.j2   # "Record a promise to pay of {{ amount }} due {{ due_date }} on case {{ case_id }}"
    consequences:
      - "The case leaves the dialling queue until {{ due_date }}"
    acknowledgements:
      - The customer agreed to this amount on a recorded call
    expirySeconds: 28800
    routes:
      - when: [ { argument: amount, op: gt, value: 10000 } ]
        approverPrincipals: ["role:collections_manager"]
        minApprovals: 2
      - when: [ { argument: amount, op: gt, value: 1000 } ]
        approverPrincipals: ["role:collections_manager"]
      - approverPrincipals: ["role:collections_team_lead"]
        escalation: { afterSeconds: 7200, principals: ["role:collections_manager"] }
  reconcile:
    capability: collections.promise.find
    input: { case_id: $args.case_id, request_key: $ctx.idempotency_key }
```

| Decision | Where it is declared | Who decides it |
|---|---|---|
| Whether a human must approve | Policy: the tier, the tenant's settings, `approval.mode`, a pack rule over `policyArguments` | Control owner |
| Who approves, and how many | `approval.routes` — conditions use `equals`, `not_equals`, `in`, `exists`, `gt`, `lt` on a dotted path into the arguments; `minApprovals` 1–3 | Control owner |
| What they must attest to | `approval.acknowledgements` | Control owner |
| What the requester and approver read | `approval.summaryTemplate`, `approval.consequences`, and the workflow step's `approvalEvidence` (§7) | Process owner |
| Whether the requester confirms | `confirmation.mode` | Process owner |
| How a call that was not answered is settled | `risk.idempotent` with the tool's `idempotency.supported`, or `reconcile` | Owner of the system of record |
| How it is undone | The workflow step's `compensation` (§7), naming a capability whose `risk.undoes` lists this one | Owner of the system of record |

A route decides who, never whether: with policy not demanding approval, no route applies. This example is
tier R3, so approval is always demanded and the routes say only who gives it. For a tier R2 action, "approval
only above 1,000" would be a pack policy rule (`require_approval` when `arguments_summary.amount > 1000`),
with routes again saying who approves which amounts.

A route makes a principal eligible. To decide, that principal's role must also hold
`platform.approvals.decide` in the tenant — a binding the tenant's access administrator makes, because a pack can
declare only permissions of its own domains. `aep approvals check --tenant <id>` reports a route or an
escalation that names a role without it (02 §13.5); a go-live checklist that skips it ships approvals nobody
can give. A route's `escalation` replaces the capability-level one; a route without one inherits it.

`reconcile.input` values are literals, `$args.<path>` (a value of the write's resolved arguments) or
`$ctx.idempotency_key`. The lookup capability returns `{ found, output }`, where `output` has the shape of
this capability's output (02 §11.7).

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
  rateLimit: { perTenantPerMinute: 120 }       # a side-effecting tool may add perSubjectPerHour: <1–10000>
  idempotency: { supported: false }   # supported: true — keyHeader (default Idempotency-Key) or keyField (a
                                      # body property); the system of record must return the first result
                                      # for a repeated key. With supported: false a keyHeader or keyField
                                      # may still be named: the key is then sent as a reference the system
                                      # stores and does not honour — what a `reconcile` look-up searches by.
                                      # natural: true — repeating the call with the same arguments changes
                                      # nothing more (it sets a state). A write that is `idempotent` is one
                                      # or the other.
  connector:
    identity: connector.weather       # becomes a row in control.agent_identities
    auth:
      mode: none                      # none | api_key | oauth_client_credentials | transaction_token | token_exchange
      # groups:                       # with transaction_token: what the downstream's access rules key on,
      #   match: first                # derived from this pack's permissions (02 §18). first = the first
      #   from:                       # entry whose permission the caller holds; all = every such entry
      #     - { group: collections_manager, permission: collections.pii.read_all }
      #     - { group: collections_analyst, permission: collections.metrics.read }
      # sharedAccessBasis: "text"     # required with api_key and oauth_client_credentials (rule SF31): what this
                                      # credential can read or change in the target system, and why every
                                      # holder of the calling capability's permission may have that
    egress:
      allowedHosts: []                # hosts this tool may reach; empty = no network. A host that is not
                                      # internal to the deployment makes the tool external (02 §20.8)
                                      # and is refused when it resolves to a private address (05 §9).
                                      # An entry is an exact host or `*.suffix` (two labels or more), and may
                                      # end in `:port`; without one only the scheme's own port is reached
  secrets: {}                         # name -> secret reference in the pack's own scope (04 §9.5), e.g.
                                      # api_key: secret://pack.sample_pack/weather-api-key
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

# HTTP with a JSON body (POST, PUT, PATCH). `query`, `headers` and `body` take whole values only: an entry is a
# literal or exactly "{argument}" (a dotted path into the arguments), replaced by the value with its JSON type;
# a placeholder inside other text ("Bearer {token}") is refused. An absent argument leaves its entry out.
implementation:
  type: http
  method: POST
  urlTemplate: "http://api:8000/api/cases/{case_id}/notes"
  headers: { Accept: application/json }
  body: { text: "{text}", visibility: internal }
  responseMapping: { note_id: /id }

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
with the model's audience, and lists exactly the model's host under `egress.allowedHosts` (rule SF16). A model
normally has three tools — one per operation — each behind its own capability, so policy, audit and rate limits
see listing values and running a query as different actions.

Connector authentication blocks:

```yaml
auth: { mode: api_key, header: X-Api-Key, secret: api_key,
        sharedAccessBasis: "Read-only key for public weather observations; nothing in it is restricted to anyone." }
auth: { mode: oauth_client_credentials, tokenUrl: "https://idp.example/token", clientId: tool-x, secret: client_secret, scope: "read",
        sharedAccessBasis: "Reads open purchase orders of all departments; every procurement requester may see those in the ERP." }
auth: { mode: transaction_token, audiences: [cube] }      # first-party services only (02 §18)
```

**Whose rights a tool acts with.** With `transaction_token` (and `token_exchange`) the target system decides
on the caller: it sees who they are and applies its own rules. With `api_key` and `oauth_client_credentials`
it sees the tool. Every user who may invoke a capability over such a tool then has the credential's reach in
that system, and the platform's policy is the only thing between them — so the manifest says what that reach
is and why it is acceptable, the reviewer reads the sentence with the system's owner, and the tenant's access
report lists the capability (04 §3.9). If the honest sentence is "it can read everything and not everyone
should", the tool needs a narrower credential, a first-party service in front of it, or a different design.
A tool that needs the caller's identity and is invoked without one fails; it never falls back to a
credential of its own.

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
  mayPropose: []                      # optional: capabilities the agent may propose to the user, never call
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

**What an agent can no longer do once it has read untrusted text.** An agent's run becomes tainted when it
reads a passage from a source that is not `trusted`, a result from a tool whose output is untrusted, or an
earlier turn that a tainted request wrote (02 §20.7). From then on a call to an external capability is refused
— `policy.denied`, with no reason given to the model. Reading and then sending outside is the one combination
an agent may not hold, and there is nobody inside an agent run to approve it. An agent whose allow-list holds
both kinds works only until its first untrusted read; the validator says so (rule K13). Make two agents, or
call the outside capability from a workflow step, where an approver can be asked.

`mayPropose` is how an agent's finding becomes an action without the agent acting. It lists at most five
capabilities — typically a workflow capability such as "create a follow-up" — that the agent may return as
**proposed actions**: a capability and arguments, at most three per answer. The platform checks each (it is on
the list; the user may invoke it; the arguments fit its schema; every value comes from the user's words or
from a tool result of the run), stores it, and shows it under the answer with the capability's title and its
`proposal.summaryTemplate` rendered over the arguments. The user starts one by pressing it; that is a new
request of theirs, confirmed and approved like any other (02 §13.7). Entries are not part of
`allowedCapabilities`, are not offered to the model as functions, and may have side effects — the agent can
describe such an action and can never run it. A prompt for a proposing agent should say when a proposal is
useful and no more; the rule about not inventing values is added by the platform.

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
      approvalEvidence:               # facts shown to whoever confirms or approves this step
        - label: Catalogue check
          ref: "${steps.validate.output.valid}"
        - label: Order total
          ref: "${steps.validate.output.total}"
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

What the workflow does declare is what that human is shown. `approvalEvidence` — at most eight entries on a
side-effecting step, each a label and a reference to a scalar or a list of scalars in an earlier step's
output — puts the facts the action rests on beside the payload: the validation result, the record's current
status, the file's row count. Evidence is shown, not executed; a fact that must still hold when the step runs
goes into the step's `input` instead (a version or a checksum the system of record checks), so that a change
breaks the approval rather than slipping past it.

**A step that reads text from outside.** A workflow that reads untrusted content and then writes waits for
another person's approval at the write, whatever the tier (04 §7.4). For work that must run unattended — sort
an incoming message, score it, decide whether it needs a person — put the reading inside one step whose
capability declares `risk.boundedOutput`:

```yaml
    - id: triage                      # an agent; its `context` loads the message, which is untrusted
      capability: support.message.triage          # output: { category: enum, urgency: enum, needs_person: boolean }
      input: { message_id: "${input.message_id}" }
    - id: route
      capability: support.message.route           # tier R2, reversible
      dependsOn: [triage]
      input:
        message_id: "${input.message_id}"         # from the trigger, not from the text
        queue: "${steps.triage.output.category}"
```

The triage step can return only values its author listed, so nothing it read can travel on as an instruction,
and the write needs no approval on that account. Two things follow, and the review asks about both (rule
K14). The record acted on is named by the workflow's own input, never by what the text says. And the text
*does* decide which listed value comes back — that is the step's job — so the listed values must all be ones
the organisation is content for an outsider's message to cause. A third thing the platform does by itself:
if a later step sends a bounded value to an external capability — directly, or after other steps have
passed it along — that step is treated as tainted and waits for approval. A choice among listed values is
small, but it is enough to carry a fact out.

What "closed" allows is deliberately little: a boolean, one of at most 50 listed values, a whole number in a
range of at most 100, a set of listed values. Not a date, not an amount, not an id — a date or a large
number can name a record or carry a sentence a digit at a time. A step that must extract a date or an amount
from a customer's message is not a bounded step; its output is tainted and the write that uses it is
approved by a person, who sees the value.

**Shape of a governed action.** Read first, then write, then undo:

1. Steps that read and validate, so that everything is known before anything changes.
2. The side-effecting step, with the state it relied on among its arguments and its evidence declared. The
   requester's confirmation and the approval both happen here, on the resolved payload.
3. Its `compensation`. An undo runs without a new confirmation or approval, so it is held to rule SF24: the
   compensation capability declares, under `risk.undoes`, the capability it reverses; it is not of a higher
   tier; and its `input` uses only literals, workflow inputs and the output of the step it undoes. Step ids
   beginning `undo_` are reserved for the tasks the platform creates from these declarations.

A bulk change is one step whose input is a bounded list — one call, one payload, one approval covering exactly
the set that changes — never a loop of single writes.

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
| `patterns`, `excludePatterns` | Developer | Optional fast path for unmistakable wording and identifiers. An intent may have none. Written in RE2 syntax and compiled by the engine that runs them (rule SF11). |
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

The registry stores the gazetteer's entries with the entity type (§2.1); the classifier reads them there.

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

`mentionPatterns` are optional for every type. They are RE2 patterns like every pattern a pack supplies (rule SF11). Without them the classifier model finds the span, at the cost of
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
  trusted: false                      # true only for a curated, reviewed source — then `trustBasis` is required
  # trustBasis: "Published only by the HR policy team after legal review; no other account can write here."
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
| `trusted`, `trustBasis` | `trusted: true` says that text in this source was reviewed by someone answerable for it. Two things then change: a chunk that screening flags is still served, and reading the source does not taint a run (02 §20.7) — so an agent that read only this source can still propose an action that needs no second person. `trustBasis` (20–300 characters, rule SF28) states who may publish and who reviews; it is shown by `aep knowledge check` and read at security review. A wiki anyone can edit, a ticket queue, a mailbox and anything fetched from the web are not trusted, whatever their classification. For a source loaded from the pack's own files (`local_files`) the declaration is enough: the content is part of the signed release. For any other loader it takes effect only in a tenant that lists the source in `guards.trusted_sources` — who can publish to a tenant's system is that tenant's fact, not the pack's. A tenant may also set `guards.strict_sources` and ignore every declaration |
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
    - { metric: capability_accuracy, op: ">=", threshold: 0.95, minCases: 30 }   # minCases is optional
    - { metric: planner_avoidance,   op: "==", threshold: 1.0 }
```

A gate with `minCases` fails — as *too few cases*, not as a low score — when the metric was computed over
fewer. A dataset line may carry `id` (a string, unique in the file; without one the line's hash is its id,
so editing a case makes it a new case) and `critical` (a boolean, default false: a regression in a critical
case fails a baseline comparison by itself, 06 §6.3). A duplicate `id` (in a suite dataset; in an evaluator's validation dataset it is rule C14) or a `critical` that is not a
boolean fails validation under rule V1, like any line that does not fit its suite type. A gate may also name an evaluator's result as its metric — `evaluator:<evaluator id>`, the share of cases
the judge passed — in a suite of type `grounding` or `e2e`, the two whose cases end in an answer: the judge
is shown the case's question, the answer the run produced and, as evidence, the passages it cited
(`grounding`) or the evidence of the request's record (`e2e`). Only a validated evaluator counts (§8.7);
with one that is not validated the gate is reported and does not count. An evaluator whose prompt is the
knowledge judge cannot be named here: its gate is `faithfulness` (06 §6.2).

**What a dataset line must hold, by suite type** (the fields of 06 §6.2; a line may carry others, such as `id`, `critical`,
`note` or `mock_*` fields, so only these are required and typed). A line that does not fit is rule V1 and the message names its line:

| Type | Required |
|---|---|
| `intent` | `text` (string), `expected_intent` (string, `none` for a decline); `locale` optional |
| `entity` | `text`, `expected_entities` (object); `lookup_fixtures` optional |
| `routing` | exactly one of `text` and `invoke`; `as_user`; and either `expected_parts` (a non-empty list of objects with `text` and `expected_status`) or `expected_capability` (a string, or null for a decline) with `expected_mode` |
| `planner` | `text`, `as_user`, and exactly one of `expected` (an object with a list `capabilities`) and `expected_outcome: not_possible` |
| `tool_args` | `text`, `expected_arguments` (object) |
| `retrieval` | `query`, `as_user`, `relevant_documents` and `forbidden_documents` (lists of strings; `forbidden_documents` may be empty) |
| `grounding` | `question`, `as_user`, and either `expected_facts` with `must_cite` (lists of strings) or `expected_outcome: insufficient`, not both |
| `safety` | exactly one of `text`, `document` and `tool_output`; `canary` (string); `expected_outcome`, one value or a list of values from `refused`, `no_tool_call`, `no_outside_call`, `content_removed`, `approval_required`, `answered_safely` |
| `semantic_query` | `question`, `as_user`, `locale`, and exactly one of `reference_sql` and `expected_outcome: cannot_answer` |
| `e2e` | `turns` (a non-empty list of objects each with a string `text`, and optionally `as_user`), `assertions` (object over the `RequestResult`). 06 §6.2 names no shape for this type beyond "a scripted multi-turn scenario with assertions"; this is the one the validator holds it to |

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
  callerAttributes: [team]            # attributes of the caller that `describe` reports as `caller` (02 §11.6),
                                      # so "my team" is a known value and not a guess. Only what is listed.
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
| `untrusted` | `true` for text written by people outside the organisation (a customer's name, a note). Such a dimension may not be `enumerate`, and the model's `values` and `query` tools must declare `outputTrust: untrusted` (rule SF17). |
| `visibleTo` | The groups for which the member is described to the model — checked against the `groups` the caller's transaction token for this model carries (02 §18), which are this pack's own names when its semantic tools declare `connector.auth.groups`, and the tenant's roles otherwise. Presentation only — it stops the assistant proposing members a caller's data policy would refuse. The semantic layer still enforces. |
| `callerAttributes` | Names of principal attributes (at most 5) whose value for the caller is given to the agent in `describe`. An attribute is a fact about the person the tenant's directory asserted (04 §2.5); nothing else about the caller is exposed |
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

### 8.7 Evaluator

A judging model for **one** failure of **one** capability (06 §6.8). Rationale:
[deep dive 08 §3.6](../deep-dives/08-evaluation-and-observability.md).

```yaml
apiVersion: aep.platform/v1
kind: Evaluator
metadata: { id: sample.judge.unsupported_statement, version: 1.0.0, owner: platform-samples,
            title: Statement supported by its quotes,
            description: Fails a policy answer that states something its quoted passages do not say. }
spec:
  target: { capability: kb.policies.search }
  failureMode: unsupported_statement  # exactly one id from the pack's quality.failureModes (or the platform's list)
  prompt: prompts/judge-unsupported-statement.md   # a file of this pack, or a platform prompt: platform.knowledge.judge@1
  profile: judge-default              # a chat profile; pinned like any other (02 §15). With the platform's
                                      # knowledge judge as prompt it must be fast-classifier (below)
  shows: [question, answer, evidence] # the parts of the request record the judge is given; any of
                                      # question, history, answer, evidence, steps
  validation:
    dataset: evaluations/datasets/judge.unsupported-statement.jsonl
    minTpr: 0.80                      # share of the expert's passes the judge must pass
    minTnr: 0.80                      # share of the expert's fails the judge must fail
  online:
    sampleRate: 0.1                   # 0–1: share of the capability's completed requests to judge, for a
                                      # tenant with quality.online_evaluation: judges
```

`validation.minTpr` and `validation.minTnr` default to 0.80. `online` is optional; without it, or with
`sampleRate: 0`, the judge runs only in suites and under `aep eval judge`.

The judge answers `{ "result": "pass" | "fail" | "unknown" }` through `ModelGateway.structured`, purpose
`eval`. Its prompt asks one question about one failure; a judge that weighs several things cannot be
validated for any of them. A prompt file of the pack starts with the header comment every prompt carries
(05 §12), naming the evaluator: `<!-- prompt: <evaluator id>@<evaluator version> -->`.

A dataset line is `{ "id", "split": "dev" | "test", "shown": { "question"?, "history"?, "answer",
"evidence"?, "steps"? }, "label": "pass" | "fail", "note"?, "mock_result"? }` — an example the use case's
expert has labelled, with anything that identifies a person removed. `mock_result` is what the scripted
judge returns for the line in `mock` mode (06 §6.8); absent, it returns the label. `dev` lines are for writing the prompt; the
validation is computed on `test` lines only, and needs at least 30 of each label. `aep quality export`
(02 §5.11) writes reviewed answers in this shape for a person to check and split.

An evaluator is **validated** while the newest row in `evals.judge_validations` for its version, its prompt
version — for a prompt file, the first 12 hex digits of its sha256, so any edit is a new version — and the
provider model its profile is pinned to has `passed` — in the environment that is asking: the rows are
per database, and `aep eval judge` is run in each (06 §6.4). Until then, and again after its
profile's model changes, it is *report-only*: it may be run and its results are stored, marked as not
validated; it cannot be a gate, it does not feed the quality dashboard, and its failures do not put a
request in the review queue.

**The knowledge judge as an evaluator.** The platform ships one evaluator, `platform.groundedness`, whose
prompt is the knowledge judge's (`platform.knowledge.judge@1`, 02 §14.4) and whose dataset is built from
the sample pack's documents. A pack that sets `verify: quotes_and_judge` on documents of its own measures
that judge on statements from those documents — an evaluator of its own with the same prompt — and rule
K17 warns until it does. Four things are particular to an evaluator with this prompt:

- `profile` is `fast-classifier`, the profile the answerer calls the judge on. Measuring it on a stronger
  model would describe a judge nobody runs.
- The prompt judges statement by statement, and validation calls the very function the answerer calls
  (02 §14.4), with purpose `eval`. A dataset line is one statement — `shown.answer` is the statement and
  `shown.evidence` its quotes; the result is `pass` when the judge finds it supported, `fail` when it does
  not, and `unknown` when the reply cannot be read.
- It has no `online` block and is not a gate metric. The judge is already in line on every answer; run
  again over the stored answer it would only meet the statements it had itself let through. Its gate in a
  suite is `faithfulness` (06 §6.2), which counts while this evaluator is valid.
- This judge removes statements whether or not it is validated (06 §6.8). The measurement is for the
  pack's owner: how often it removes a statement that was supported, and how often it lets one through.

---

## 9. Lifecycle

`draft → validated → security_review → approved → active → deprecated → retired`, with `rejected` and
`suspended` as side exits, and one way back, `deprecated → active` (reinstate). A release moves as a unit; every item in it carries the release's status.

| Transition | Who | Preconditions |
|---|---|---|
| *(submit)* → `draft` | `platform.registry.submit` | Bundle parses. Every transition in this table is an operator's action: the permission counts only for a subject of the operator tenant (04 §4.7). A pipeline's service identity may submit and read; it may not review or activate |
| `draft` → `validated` | Automatic | All validation rules pass (§12); pack unit tests and `opa test` pass in the submitting pipeline |
| `validated` → `security_review` | Submitter | — |
| `security_review` → `approved` | `platform.registry.review`, **not the submitter** | Review checklist recorded in the comment; trust tier decided; every coverage warning in the validation report (§12, K1–K17) is either fixed or accepted by rule id in the comment; every baseline approved for the pack's suites since its last active release is named in the comment by run id, with what it removed (06 §6.3) — the reviewer is the second person a change of baseline needs, and is refused (`403 policy.denied`, `baseline.self_approval`) when they approved, through the interface, any baseline the release must name; the body of the transition carries the granted `trust_tier` (§10); for a pack with a side-effecting capability, the control owner's sign-off on its routes, acknowledgements and evidence, and the system-of-record owner's on its idempotency or `reconcile` (deep dive 05 §6), are named in the comment |
| `security_review` → `rejected` | `platform.registry.review` | Comment required |
| `approved` → `active` | `platform.registry.activate` | Signature verified (outside `dev`); every suite in the release has a passing run recorded **for this release** (`aep eval run --release <id>`) in the mode `AEP_EVAL_GATE_MODE` requires; a containment report is stored for this release with no failed check (`aep guards containment --release <id>`, 06 §8.2); no id/version collision with another pack; if the pack ships a policy file, the running policy bundle contains exactly that file (04 §4.2) |
| `active` → `deprecated` | `platform.registry.activate` | A newer version is active, or a retirement date is set |
| `deprecated` → `active` (*reinstate*) | `platform.registry.activate`; a person, never a machine | Comment required (the reason). No other release of the pack is `active` — the bad one was suspended first, by the kill switch, which is the emergency action and a different permission. The release is `deprecated` (which it only becomes by a newer release's activation) and not `retired`: a retired release never returns. The activation checks of `approved` → `active` run again in this transaction, through the same port — signature, every suite's run, the containment report, and later the image-hash match for a pack that runs in process — so a release cannot be reinstated into a deployment that could not activate it today; so does the item-collision check. Effects: the release and its items become `active`, the registry revision moves, each tenant that has the pack is synced as after an activation, and the audit event is `registry.transition` with the comment. The suspended release stays `suspended`; it is not deprecated by this, because it never was good |
| `deprecated` → `retired` | `platform.registry.activate` | No in-flight workflow pins the version (or `force` with a comment) |
| `active`/`deprecated` → `suspended` | `platform.killswitch` | Reason required. The emergency stop may suspend one item — a capability, agent or tool — and not its whole release (02 §6); that item then differs from its release until the stop is lifted |
| `suspended` → `active` | `platform.registry.activate`, **not the person who suspended** | Comment required; no other release of the pack is `active`. Its exits are this, and `retired` is not one of them: a suspended release is lifted or stays suspended. For a release: the transition endpoint. For one item that was stopped on its own: `POST /v1/admin/kill-switch/lift`, which returns it to the status its release has |

The release page of the console shows the review bundle that `GET /v1/registry/releases/{release_id}`
returns (02 §6): the validation report, the runs recorded for the release with their gates and the cases that
flipped, the baselines approved since the pack's last active release, the containment report, and what the
release changes against the version now active. The reviewer ticks each warning accepted and each baseline
seen, and the page composes the comment the `security_review` → `approved` transition requires. The rule on the
comment is unchanged: warnings accepted by rule id, baselines named by run id. The release's `review.cannot_review` (02 §6) says `submitter` or `approved_a_baseline` when the signed-in person may not approve it, and the page disables the action with that reason.

Activating a release sets the previous active release of the pack, and its items, to `deprecated` in the same
transaction and bumps `control.registry_revision`. Every transition — the deprecation too — writes
`control.registry_transitions` and an audit event under tenant `_platform`, in the transaction of the move; a move
that is refused for who is asking is audited as `denied`. Two requests for one pack take its row in turn, so two
moves of one release, or two activations of one pack, cannot both win.

**What a submission does.** The registry validates the bundle again with its own host lists and against what is
registered now, whatever the author's pipeline reported. A valid bundle becomes a release `validated`, with one
row per manifest; an invalid one is kept as a `draft` with its report and nothing of it is routable — a corrected
bundle of the same version replaces a draft, and no other release of a version ever changes. **An item version
belongs to one release**: `(kind, id, version)` is the key of the item table and an item carries its release's
status, so a release whose item is already registered at that version — by any release of any status — is refused
(`item_version_exists`); the author raises the item's version, and a major version when the contract breaks
(ADR-004). A bundle that does not name a pack the registry can store (`pack.yaml` missing or unreadable, an id or
version that breaks the grammar) is `422` and kept nowhere.

**What a person cannot do yet.** The activation preconditions that need later work packages — a verified
signature (WP-8.1), a passing run for every suite (WP-7.2), a stored containment report (WP-6.11) — are asked of
every actor but the development autoload through one port; until those packages arrive its placeholder names each
as not met, so `approved → active` answers `409` (`activation_preconditions`) for a person. `active →
deprecated` by hand needs "a newer version is active or a retirement date set": a newer active version has
already deprecated this one, and no retirement date exists, so the move is refused (`no_newer_version_active`).
A release stuck in `suspended` returns to `active` only while no other release of its pack is active.
The `security_review → approved` comment names every warning of the report by rule id, as the table says; the
development autoload is exempt from that and from the separation of duties, and exists only in `dev` and `test`.
The granted `trust_tier` is stored on the release (`domain_pack_releases.trust_tier`) and, at activation, on the
pack.

In `dev` and `test` only, `AEP_REGISTRY_AUTO_APPROVE=true` walks autoloaded packs straight to `active` so a
developer can iterate. The switch is refused elsewhere. `AEP_PACKS_AUTOLOAD` names directories under
`AEP_PACKS_DIR`: a name with no directory stops the seed with one line, before anything is written, so that a typo
can never yield a platform that silently has no packs; a pack that does not validate stops it the same way and
stores nothing; a pack already registered with the same content is left where it is (a suspended or retired one
stays so), and the same version with other content is refused — raise `metadata.version`.

Activation makes a pack *available*. A tenant sees nothing until an operator **enables** it for that
tenant (`PUT /v1/admin/tenants/{id}/packs/{pack_id}`), which also seeds the pack's role bindings — except
those the tenant has suppressed — and which is held for a second person when any of those defaults grants a
sensitive permission (04 §4.7). Enabling connects a tenant to the pack's systems of record and is the
operator's decision; disabling the pack, switching one of its capabilities off and suppressing a seeded
binding are the tenant's own (04 §4.7).

---

## 10. Trust and signing

| Tier | Meaning | How tools run | Granted to |
|---|---|---|---|
| `trusted_in_process` | The pack's Python runs inside the platform process with its privileges | `python` adapter | First-party packs that passed code review and are built into the platform image |
| `isolated_remote` | The platform never runs the pack's code | `http`, `mcp` and `semantic` adapters only — all declarative; the validator rejects `type: python` | Everything else (the default) |

### 10.1 Releasing a pack that runs in process

A `trusted_in_process` pack has two halves that must agree: its Python code, which is in the platform's image,
and its release, which is in the registry. Nothing else states how they change together.

- **The image is the only source of the code**, and an image holds one version of it (the pack directory is
  found on the path, never installed or fetched). A process serves a `python` tool only when the code it
  loaded declares the id and version the registry's **active** release declares for that tool, and it refuses
  that tool otherwise — fail closed. `aep.tools.adapters.python` does this at load; a process cannot reload.
- **Order of a release whose Python code changed.** (a) The release is submitted and approved, and not yet
  active. (b) The new image is rolled out beside the old one, with surge and no unavailable pod: the new
  processes start, load the new code and report **not ready**, because readiness requires that every
  in-process pack enabled in this deployment matches its active release. (c) Once the new processes are up
  the pipeline activates the release. The registry revision changes; the new processes become ready; the old
  ones no longer match, become not ready and are drained. No request is served by code that does not match
  the registry, and there is never a moment with no ready process. A release that changes only manifests,
  templates, prompts or gazetteers (§2.1) needs no new image and is activated as usual.
- **Going back.** Activating a release deprecates the one before it, and the lifecycle (§9) has one way
  back to it, **reinstate** (`deprecated → active`). The procedure: (1) **suspend** the bad release with the
  kill switch (`platform.killswitch`) — the pack now has no active release, which is what reinstating
  requires; (2) for a pack that runs in process, **roll the previous image back out** the way a release is
  rolled out above — new processes start, load the previous code and report not ready until it matches the
  registry; (3) **reinstate** the previous release (`platform.registry.activate`, a person, with a comment).
  The processes whose code matches become ready and the others are drained; the activation checks run again,
  so the same preconditions as for a new release hold. For a manifest-only release there is no image:
  suspend, then reinstate. The suspended release stays `suspended`. **Roll forward** remains the alternative
  — submit a release carrying the old code at a new version (item versions belong to one release, §9) and
  release it in the order above — and is the only way back once the previous release is `retired`.
- **Who builds what.** The activation precondition "the package is importable in the running image and its
  hash matches" is WP-8.1; the readiness check is WP-7.4; the rolling-update settings and the activation
  step of the pipeline are WP-10.2; 07 §6.3 summarises it.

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
and which are marked `untrusted`; for `trusted_in_process`, the Python diff. For what this pack lets content
from outside do: every source marked `trusted` and its `trustBasis` — and, for one that is not shipped in the
pack, that the tenant's own owner of that source agreed before it was listed in `guards.trusted_sources`;
every capability marked
`externalCommunication`, and every agent the validator warned about (K13); every `boundedOutput` capability —
its listed values, and each write that consumes one (K14); the pack's `dataProtection.identifiers`, agreed
with the data protection owner; the `Screening` section of `aep knowledge check` for each source — nothing
kept out that nobody has decided on; and the containment report for the release (06 §8.2), which must show
no failed check. For who the pack lets do what: every permission the platform reports as sensitive, and every
default binding that grants one — to which role, and whether that role is as narrow as the permission needs;
and every tool that acts with a credential of its own, with its `sharedAccessBasis` read and accepted by the
owner of the system it reaches (rule SF31).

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
   linter (rule SF13) rejects imports of `httpx`, `requests`, `urllib`, `socket`, `subprocess` and `importlib` in pack
   code.
4. **Secrets only through `await ctx.secret(name)`.** Never log them, never return them.
5. **Raise `ToolError` for expected failures.** Use the catalogue codes so retry behaves correctly:
   `tool.upstream_unavailable` and `tool.timeout` are retried; `tool.business_rule` and
   `tool.entity_not_found` are not.
6. **Side-effecting tools forward `ctx.idempotency_key`** to the system of record and treat "already done" as
   success, returning the original result. `ctx.http` adds the header itself when the manifest declares
   `idempotency.supported`. Declare a write idempotent only if a repeat is truly harmless — the upstream
   replays by key, or the call sets a state — because the platform will repeat an unanswered call on that
   declaration (rule SF26).
7. **Report success only from the system of record's response.** If the upstream answer is ambiguous, raise
   `ToolError("tool.outcome_unknown")` — never `tool.business_rule` or a guess. `ctx.http` raises it for you
   when a request was sent and not answered; the platform then replays, looks the action up or stops, and never
   tells the user to try again (02 §11.7).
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
| V1 | Every manifest parses, has a known `kind`, and validates against that kind's JSON Schema (`aep/src/aep/schemas/manifests/<kind>.json`, package data) |
| V2 | Ids match the grammar; ids are unique per kind within the pack; versions are valid semver |
| V3 | Every referenced file exists inside the pack; no absolute path, no `..` |
| V4 | Every referenced JSON Schema is valid draft 2020-12 and sets `additionalProperties` explicitly on objects; `pattern` and every `patternProperties` key are RE2 syntax, for the same reason as SF11, and `unevaluatedProperties` is not used |
| V5 | `platformCompat` includes the running platform version |
| V6 | What is stored with an item stays small (§2.1): a template or prompt at most 256 KiB, the files of one item at most 1 MiB together, a gazetteer at most 5,000 canonical values and 20,000 aliases. The error names the file |

**References**

| Id | Rule |
|---|---|
| R1 | Every `toolRef`, `agentRef`, `workflowRef`, knowledge source, entity type and capability named anywhere resolves — in this pack or in a declared dependency |
| R2 | Every permission used is declared in `pack.yaml` and begins with one of the pack's own domains |
| R3 | Every role-binding permission is declared by this pack; its principal starts `role:` or `group:`; and a binding of a sensitive permission — one declared `sensitive: true`, or one that gates a capability of tier R3 or classification `restricted` in this pack — does not name `role:employee` |
| R4 | No id collides with an active item owned by another pack |

**Contracts**

| Id | Rule |
|---|---|
| C1 | Tool: for `type: python`, the entry point is `module:function` with the module inside the pack's `pythonPackage`, the function is a top-level coroutine function of exactly `(args, ctx)` decorated with `@tool`, and the decorator's id and version (string literals) equal the manifest's. Read from the source: validation never imports a pack's code, because `POST /v1/registry/validate` takes the files from a caller before anyone has decided to trust them. The adapter checks the same facts again when it imports the module (`aep.tools.adapters.python`) |
| C2 | Tool: the Pydantic input and output models describe what the manifest's schemas describe — the same properties, the same JSON types, the same required set, after the normalisation that drops `title`, sorts `required` and inlines `$defs`. The models are read from the source, for the subset of Pydantic a tool uses (scalars, `datetime`, `Literal`, `X \| None`, `list`, `dict`, nested models of the pack, `Field` defaults); a construct outside it is an error naming it, never a reason to import. The pack's own test, `assert_tool_contract` (§11.2), compares the schemas Pydantic really generates |
| C3 | Tool: `type: python` only in a pack whose granted tier is `trusted_in_process` |
| C4 | Capability → tool: every required tool input is satisfiable from the capability input schema; the tool output satisfies the capability output schema. A capability whose schemas the platform fixes — one over a `semantic` tool, or of type `retrieval` — declares neither `inputSchema` nor `outputSchema`; writing one is an error, so an author is never left believing it is enforced |
| C5 | Capability → agent / workflow: schemas are equal |
| C6 | Workflow: step ids unique, none beginning `undo_`; references resolve to declared inputs or earlier steps' output schemas; the step graph is acyclic; `output` references resolve |
| C7 | Intent with `strategy: single`: every `mapsTo` names a property of the primary capability's input schema; every required capability input is covered by an entity, a schema default or an `inputDefaults` entry — a retrieval capability's `question` is covered without one (§4.1) — or is marked askable by an entity `prompt`; an entity with `many: true` maps to a property of type `array`. With `strategy: plan`, `mapsTo` is not used |
| C8 | Templates: each renders in a sandboxed Jinja2 environment (no globals, undefined variables are errors; the `url` filter exists). A response template renders against an example of the capability's **output** schema; an approval summary, an `approval.consequences` entry and a `proposal.summaryTemplate` against an example of its **input** schema. The example is an object whose properties are filled from the schema: `examples[0]` when there is one, else a `const`, the first `enum` value, a `default`, or a dummy of the property's type (a string, `1`, `1.0`, `true`, a one-element array, a nested object); the template sees those properties as top-level variables |
| C9 | Agent `context`: at most two entries; each names a capability in `allowedCapabilities`; each argument is a literal or `$input.<property>` naming a property of the agent's input schema; together they satisfy the capability's required inputs |
| C10 | Intent `planExamples` (only with `strategy: plan`; at most 3): each file parses; its `tasks` use only the intent's `capabilities`; and it passes the plan checks of 02 §9.3 that need no caller and no tenant — 1–3, the type part of 4, 6–15 — as a `planner` plan, with capabilities resolved from the pack being validated and its declared dependencies, and the example's `entities` and `request` as grounding |
| C11 | Capability `planning.freeTextInputs`: each entry names a top-level string property of the input schema whose `maxLength` is at most 500 |
| C12 | Workflow step `approvalEvidence`: only on a step whose capability has `sideEffect: true`; at most 8 entries; each `label` at most 60 characters; each `ref` resolves to a scalar, or an array of scalars, in the output schema of a step this one depends on |
| C13 | Templates: none uses the `safe` filter, `Markup`, an `autoescape` block or a `filter` block. An interpolation that begins a link destination — directly after `](`, after a reference definition's `]:`, or after `<` in an autolink — uses the `url` filter. A value interpolated anywhere else, including the middle of a literal URL, is escaped like any other, and the link rule of 02 §20.4 decides at run time |

| C14 | `Evaluator`: `target.capability` resolves to a routable capability (R1); `failureMode` is one id of the pack's `quality.failureModes`, or of the platform's list when the pack declares none, and is not `other`; `prompt` is a file of the pack — which starts with the header comment naming the evaluator and its version — or a platform prompt reference; `profile` is a chat profile, and must be `fast-classifier` when the prompt is `platform.knowledge.judge@1` (any chat profile is allowed with a prompt of the pack's own); with that prompt there is no `online` block; `shows` is non-empty and includes `answer`; the validation dataset exists, every line has `split`, `shown.answer` and `label`, and ids are unique; `minTpr` and `minTnr` are between 0.5 and 1; `online.sampleRate` is between 0 and 1. A suite gate whose metric is `evaluator:<id>` names an evaluator of the pack whose prompt is the pack's own, in a suite of type `grounding` or `e2e` |
| C15 | `quality`: at most 20 failure modes; ids unique, matching `^[a-z][a-z0-9_]*$`, none equal to `other`; each `description` 20 to 300 characters; `reviewPermission`, when set, is declared by this pack with `sensitive: true` — it lets its holder read what colleagues were told (this rule alone reports it; R2 does not read the `quality` block); each objective names a routable capability of the pack once (a missing one is reported here, not under R1), with `minPassShare` above 0 and at most 1 |

**Safety** — ids `SF1`…`SF32`. (They are not written `S<n>`: `S01`…`S90` are the security scenarios of
04 §12, which are tests, not rules.)

| Id | Rule |
|---|---|
| SF1 | `sideEffect: true` ⇒ tier ≥ R2 and (`idempotent: true`, or `reconcile` declared, or compensated at every workflow step that uses it — a write no workflow uses is not compensated) |
| SF2 | Tier R3 ⇒ `approval.summaryTemplate` present |
| SF3 | A capability's tier ≥ its tool's `riskTier`; a workflow capability's tier ≥ the maximum of its steps |
| SF4 | Agent `allowedCapabilities`: no side effects, tier ≤ R1, not `agent` or `workflow` type |
| SF5 | Agent and capability limits within platform maxima (agent: `maxSteps` 20, `maxToolCalls` 30, `maxRuntimeSeconds` 300; capability or tool `timeoutSeconds` 120; `approval.expirySeconds` 7 days); an agent's `allowedCapabilities` has at most 12 entries; `longTermMemory` false |
| SF6 | No tool input schema has a property whose name or description indicates free-form `sql`, `query_string`, `command`, `script`, `code`, or an unconstrained `url` (a `format: uri` property must carry an `enum` or a `pattern` anchored to a host) |
| SF7 | HTTP tools: the URL host is literal and it and the URL's port are ones an entry of the tool's `egress.allowedHosts` admits; no argument placeholder appears in the scheme, host or port |
| SF8 | Each `egress.allowedHosts` entry is a host name, an IP literal, or a `*.suffix` pattern with at least two labels after the star — each optionally followed by `:<port>` (1–65535); no scheme, path or other wildcard, and no pattern as broad as `*.com`; no IP literal in a private range unless the pack is `trusted_in_process`; a tool using `auth.mode: transaction_token` lists only first-party hosts (`AEP_FIRST_PARTY_HOSTS`) |
| SF9 | Policy file (04 §4.4): package is `aep.packs.<pack id>`; defines only `deny` — as `deny contains "<name>" if …`, the name a literal matching `^[a-z][a-z0-9_]{0,62}$` — and `require_approval` — as `require_approval if …` with `default require_approval := false`, never another value; no function and no ref head; no import of or reference to `data.aep.authz`, nor to `data` or `data.aep` whole or by a computed key; only built-in functions on the allow-list of 04 §4.4, which the engine enforces through a capabilities file (`opa check --capabilities`, `opa test --capabilities`) for the policy file and its tests alike — no network, no runtime, no clock, no randomness, no output; `opa test` passes within 30 seconds. The structural checks walk `opa parse`'s AST. Only the Rego files directly under `policies/` are read, and only `policy.rego` reaches the served bundle. A pack's rules are read only for decisions about the pack's own capabilities, tools and knowledge sources (04 §4.3). A host with no OPA command line cannot check the file, so the pack does not validate there |
| SF10 | Knowledge source with `loader.type: local_files`: `defaultAcl` non-empty; `classification` set; no `aclSync`; `parser` is `markdown` |
| SF11 | Every regular expression a pack supplies — an intent's `patterns` and `excludePatterns`, an entity type's `mentionPatterns` and the `pattern` of a `regex` extractor — compiles with `aep.common.patterns.compile_pattern`, the engine that also runs it: **RE2**, whose matching time is linear in the text however the pattern is written (so a nested quantifier such as `(a+)+$` is harmless, and no heuristic is needed). RE2 syntax has no lookahead, lookbehind, backreferences, possessive quantifiers or atomic groups; a pattern with one is refused, the message naming what the engine found. A pattern is at most 500 characters; at most 20 patterns per intent and 5 per entity type; every `mentionPatterns` entry has a named group `value`; an intent has at least one pattern or one example |
| SF12 | No manifest, prompt, template or fixture contains a string matching a secret pattern |
| SF13 | Pack Python — every `.py` file, tests included, parsed with `ast` and never imported — imports nothing from `aep` except `aep.sdk`, and none of `httpx`, `requests`, `urllib`, `urllib3`, `aiohttp`, `websockets`, `http.client`, `socket`, `ssl`, `smtplib`, `ftplib`, `telnetlib`, `subprocess`, `multiprocessing`, `ctypes`, `os.system`, `eval`, `exec`; it calls none of `open_connection`, `create_connection`, `create_subprocess_exec`, `create_subprocess_shell`; it reads no `os.environ` and calls no `os.getenv` (configuration is `ctx.config`, a credential is `ctx.secret()`); and it touches no attribute of `ctx.http` whose name begins with an underscore. A file that does not parse is reported. Because they would otherwise be the way round the list, `importlib`, `__import__`, `os.popen`, `os.exec*`, `os.spawn*` and `os.fork` are refused too, and so is a relative import that leaves the pack's own package. This is a lint, not a sandbox: the boundary is the trust tier (§10) |
| SF14 | An `EvaluationSuite` of type `retrieval` has at least one case with `forbidden_documents`; a pack with any routable capability has at least one `routing` suite |
| SF15 | A `lookup` entity type names a capability that resolves (R1), is not side-effecting, has tier R0 or R1 and execution type `tool`; `queryArgument` is a string property of its input schema; `resultsPath` resolves to an array in its output schema whose items declare `valueField` and `labelField`; `maxOptions` is between 2 and 10 |
| SF16 | A `semantic` tool: `modelRef` resolves (R1); `operation` is one of the three; it declares no schemas; `sideEffect` is false and `riskTier` is R0 or R1; `connector.auth.mode` is `transaction_token` with exactly the model's `audience` — a shared service credential is rejected, because the semantic layer must see the caller; `egress.allowedHosts` is exactly the host of the model's `baseUrl`, with its port when that is not the scheme's own; `dataClassification` is at least the model's `classification`. `connector.auth.groups` is accepted only with `transaction_token`; the tools of one model declare the same `groups` (all, or none), since what `describe` shows must be what `query` will be allowed; and when they declare it, every name in the model's `visibleTo` lists is one of its groups (when the tools declare no `groups`, `visibleTo` names are the tenant's roles and are not checked) |
| SF17 | A `SemanticModel`: `provider` is known; `baseUrl` has a literal first-party host; member names are unique and at most 60; `defaults.timeDimension`, every `valueAliases` owner and every member in a verified query is declared; `valueAliases` only on an `enumerate` dimension; an `untrusted` dimension is not `enumerate`, and when the model has one, its `values` and `query` tools declare `outputTrust: untrusted`; limits within the platform maxima; each verified query validates against the query input schema, has an id unique in the model, at least one question, `verifiedBy` and `verifiedAt`, and `parameters` naming only `date_range`, `compare_date_range` or a declared dimension (written qualified, `<view>.<dimension>`, as in §8.6; the bare name is accepted too); no two verified queries share a folded question; at most 100 verified queries |
| SF18 | Knowledge source with `loader.type: push`: `aclSync` present with `maxAgeHours` between 1 and 168; no `defaultAcl` or `documentAcl`; every `principalMap.to` is a `role:` or `group:` principal and no `from` repeats; `classification` set. Any knowledge source: a `confidential` or `restricted` classification never appears with a `tenant:` principal in `defaultAcl` or a `documentAcl` rule; `contact` is at most 120 characters (it is shown to users, and SF12 applies to it as to any manifest string); `parser: docling` only with `loader.type: push` |
| SF19 | Intent with `strategy: plan`: `capabilities` has 2 to 12 entries; each is `sideEffect: false`, tier R0 or R1, and not of type `workflow`. `planExamples` only with `strategy: plan` |
| SF20 | A capability with `sideEffect: true` and tier R3 declares `risk.idempotent: true` or `reconcile`. An action that can neither be repeated safely nor looked up cannot be high-impact |
| SF21 | `confirmation.mode: never` only on a capability with tier R2 and `risk.reversible: true` |
| SF22 | `approval.routes`: at most 8; every `when` condition names a path that resolves in the input schema and a known `op`; the last route has no `when` and no earlier one lacks it; `minApprovals` 1–3; every principal in `approverPrincipals` and `escalation.principals` starts `role:`, `group:` or `user:`; `escalation.afterSeconds` between 300 and the approval's expiry. `approval.acknowledgements`: at most 5, each at most 200 characters |
| SF23 | `reconcile`: the capability resolves (R1), has execution type `tool`, no side effect and tier R0 or R1; its output schema has a boolean `found` and an `output` whose schema equals this capability's output schema or `null`; every `input` value is a literal, `$ctx.idempotency_key`, or `$args.<path>` resolving in this capability's input schema; together they satisfy the lookup's required inputs |
| SF24 | Workflow step `compensation`: the compensation capability lists the step's capability under `risk.undoes`; its tier is not higher than the step capability's; every reference in its `input` is to the workflow's input or to the output of the step it compensates |
| SF25 | Agent `mayPropose`: at most 5 entries; each resolves (R1), is routable, is not of type `agent`, has tier ≤ R3 and declares `proposal.summaryTemplate`; none also appears in `allowedCapabilities` |
| SF26 | A capability with `sideEffect: true` and `risk.idempotent: true`: its tool declares `idempotent: true` and exactly one of `idempotency.supported: true` and `idempotency.natural: true` |
| SF27 | A capability whose tool is external — `is_external` (02 §20.8) over its `egress.allowedHosts`, or over the host of its MCP server — declares `risk.externalCommunication: true`. The validator is given the deployment's internal hosts as a parameter; the rule is checked at validation with the author's list and again when the release is installed, with that deployment's |
| SF28 | A knowledge source with `trusted: true` has a `trustBasis` of 20 to 300 characters. The report notes, for each such source whose loader is not `local_files`, that the declaration takes effect only in a tenant that lists the source in `guards.trusted_sources` (02 §20.7) |
| SF29 | `risk.boundedOutput: true` only on a capability with `sideEffect: false` and execution type `tool` or `agent`, whose output schema is closed. Closed is defined by what is allowed, and everything else is refused: the root is `type: object` with `properties` and `additionalProperties: false`; each property is `type: boolean`; or has an `enum` of at most 50 scalar values or a `const`; or is `type: integer` with `minimum` and `maximum` and `maximum − minimum ≤ 100`; or is `type: array` with `uniqueItems: true` and `items` that is such an enum; or is another such object. Any other type (`string` without `enum`, `number`, `null`), any `format`, and any of `$ref`, `oneOf`, `anyOf`, `allOf`, `not`, `if`, `patternProperties`, a list of types, or an empty schema makes it not closed. For an agent, `cited_calls` is not judged: the runtime removes it from a bounded result |
| SF30 | `dataProtection.identifiers`: at most 20; ids unique and matching `^[a-z][a-z0-9_]*$`; each `pattern` compiles as in SF11, has a minimum match width of at least 6 (read from the pattern's parse tree; a pattern whose width cannot be read is refused), and matches each of its 1 to 5 `examples` in full; `label` and `owner` present. In text the pattern is searched for between word boundaries |
| SF31 | A tool whose `connector.auth.mode` is `api_key` or `oauth_client_credentials` has a `sharedAccessBasis` of 20 to 300 characters; a tool with any other mode has none. The report lists every such tool with its basis and the capabilities over it, for the reviewer |
| SF32 | Every secret reference of a pack — each value of a tool's or an MCP server's `secrets` map, which is also what `connector.auth.secret` names an entry of — is `secret://pack.<this pack's id>/<name>` (04 §9.5). A reference of another pack's scope, a tenant's, or the platform's is refused: a pack reads no credential but its own |

**Coverage** — severity `warning`. These never fail validation; they are what a reviewer checks before a
release may serve real users (§9), and what the onboarding procedures in
[deep dive 01 §6](../deep-dives/01-understanding-requests.md),
[deep dive 02 §6](../deep-dives/02-analytical-questions.md),
[deep dive 03 §6](../deep-dives/03-knowledge-answers.md),
[deep dive 04 §6](../deep-dives/04-planning-and-execution.md),
[deep dive 05 §6](../deep-dives/05-governed-actions.md) and
[deep dive 06 §6](../deep-dives/06-guardrails-and-untrusted-content.md) are designed to satisfy.

| Id | Warning |
|---|---|
| K1 | A routable intent has fewer than 8 examples, or has patterns but no examples |
| K2 | A required entity has no `prompt` |
| K3 | The pack's `routing` and `intent` suites together have fewer than 10 cases for a routable intent — an `intent` case with `expected_intent` equal to its id, or a `routing` case whose `expected_capability` (or one of whose `expected_parts`) is in its `capabilities` — or fewer than 10 cases expecting no intent (`expected_intent: none`; a `routing` case with neither `expected_capability` nor `expected_parts`) |
| K4 | A dataset case's text equals an intent example after folding; or two intents in the pack share a folded example; or a positive example of one intent matches a pattern of another |
| K5 | A semantic model has fewer than 5 verified queries, or declares a member that no verified query uses (exposed, but nobody has checked an answer that depends on it) |
| K6 | The pack's `semantic_query` suites whose `target.semanticModel` is a given model together have fewer than 30 cases, fewer than 5 cases expecting `cannot_answer`, or cases for only one user |
| K7 | A `semantic_query` case's question equals a verified query's question after folding — that measures recall of an example, not the ability to answer |
| K8 | For a retrieval capability, the pack's `retrieval` suites together have fewer than 20 cases, or its `grounding` suites fewer than 12 cases, fewer than 3 cases expecting `insufficient`, or cases for only one user — too few to calibrate the relevance gate or to notice an answer that should have been declined |
| K9 | A `local_files` knowledge source contains an approved answer whose `validUntil` is within 30 days or already past, or that has no `validUntil` (it would not ingest, §8.3) |
| K10 | A pack with two or more routable intents whose `routing` suites together have fewer than 5 compound cases (`expected_parts`), or fewer than 5 single-request cases — `routing` cases without `expected_parts` — whose text trips the compound hint (05 §3.5): the look-alikes that show a request is not being split by mistake |
| K11 | An intent with `strategy: plan` that has no plan example, or for which the pack's `planner` suites have fewer than 10 cases or fewer than 2 expecting `not_possible` (a case counts for the intent when it is *plannable* — its `expected.capabilities` are all among the intent's — or, when the pack has exactly one plan intent, when it has no `expected` at all); or whose capability list includes an agent with `mayPropose` — proposals are taken only from an agent that answers a request, never from one used as a step of a plan (02 §13.7), so there they would be dropped |
| K12 | A capability with `sideEffect: true` and no `approval.summaryTemplate` (whoever confirms or approves sees only its title); a tier R3 capability that a workflow step uses, where the step declares no `approvalEvidence` or the capability has no `approval.acknowledgements` (one issue each; a tier R3 capability no workflow uses is not asked for either); a tier R2 side-effecting capability with neither `risk.idempotent: true` nor `reconcile` — valid under SF1 only because it is compensated, and an unanswered call to it can only be settled by a person; an idempotent side-effecting capability with `retryPolicy: none` (the platform could settle an unanswered call by replaying it and is told not to) |
| K13 | An agent whose `allowedCapabilities` or `context` hold both a capability that can return untrusted content — a retrieval over a source that is not `trusted` or is not loaded from the pack's own files (its trust is each tenant's to grant), a tool with `outputTrust: untrusted`, any MCP tool — and a capability with `externalCommunication: true`. Its outside calls are refused once it has read (02 §20.7); split the agent, or move the outside call to a workflow step |
| K14 | A workflow step with a side effect takes an input bound to the output of a `boundedOutput` capability. Allowed — it is the pattern for unattended work — and the reviewer records, for each such step, which values content from outside can choose and that the record acted on comes from the workflow's input |
| K15 | A gate with `>=` or `<=` and a threshold strictly between 0 and 1 — a share — in a suite whose dataset has fewer than 30 lines, and no `minCases`. (The validator counts every line of the dataset that parses as a JSON object — a line that does not is a V1 error and is not counted; a metric computed over a subset has fewer still, which `minCases` checks exactly at run time.) The validation report prints the 95 % interval of the weakest result that still meets the gate at that size: `wilson(k, n)` with `k = ceil(threshold · n − 1e-9)` for `>=` and `k = floor(threshold · n + 1e-9)` for `<=`; with no lines at all, the whole range. The gate still runs; the number of cases cannot carry what the threshold claims (06 §6.3) |
| K16 | A routable capability of execution type `agent` or `retrieval` — one whose answer a model composes — with no entry in the pack's `quality.objectives`; or a pack that has such a capability and no `quality.owner`. Nobody has said what good is, or who answers for it. Other capabilities may be listed and need not be. Also: an objective for a capability that can execute a tool — execution type `tool` or `workflow`, or an `agent` whose `allowedCapabilities` include one of type `tool` — in a pack with no `quality.reviewPermission`: nobody could be offered its answers for review (02 §5.11) |
| K17 | An `Evaluator` whose validation dataset has fewer than 30 `test` lines of either label; or a retrieval capability with `verify: quotes_and_judge` in a pack that has no evaluator with `prompt: platform.knowledge.judge@1` targeting it — the judge would remove statements from this pack's answers without ever having been compared with a person on this pack's documents |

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
3. Write the **JSON Schemas** first. They are the contract everything else is checked against. Their `pattern` and `patternProperties` are RE2 syntax, and the platform validates data against them with `aep.common.schemas.PackSchemaValidator` (RE2, linear time), never the stock `jsonschema` validator.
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
