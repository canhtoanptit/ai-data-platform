# Agentic Enterprise Platform — Implementation Specification

**Document type:** Product + solution architecture + engineering build brief  
**Audience:** Coding agent, platform engineering team, solution architects, security engineers  
**Status:** Initial implementation baseline  
**Primary objective:** Build a reusable, domain-agnostic Agentic AI platform that enables multiple enterprise capabilities and allows business use cases (for example HR, manufacturing, and B2B2C) to be added as independently governed domain packs.

---

## 0. Instructions to the implementation agent

Build the **platform**, not a single department chatbot or a collection of hard-coded use cases.

The platform must provide reusable runtime capabilities: identity/context, capability discovery, intent understanding, routing, planning, orchestration, tool execution, knowledge retrieval, memory, policy enforcement, human approvals, model access, observability, evaluation, and lifecycle management.

Business-specific behavior must be implemented as **extensions** (domain packs) that register capabilities, agents, tools, workflows, knowledge sources, policies, and UI contributions with the platform. Do not put HR, manufacturing, weather, sales, or B2B2C business logic into the core runtime.

### Mandatory engineering rules

1. Start by producing a repository map and an implementation plan. Then implement in small, testable increments.
2. Before adding a dependency, explain why the existing stack cannot satisfy the requirement. Avoid unnecessary frameworks.
3. Keep the platform core independent from any one LLM provider, vector database, cloud, ERP, CRM, or MCP server.
4. Use typed contracts and schema validation at every boundary. Do not pass unvalidated free-form model output into execution code.
5. Treat all model output, retrieved documents, tool output, and user-provided content as untrusted input.
6. The LLM may recommend a capability or propose a plan; **only deterministic platform code and policy services may authorize and execute it**.
7. Never let an agent execute arbitrary code, construct unrestricted SQL, access production databases directly, or call an unregistered tool.
8. Implement tenant isolation, user authorization, agent identity, audit events, and tracing from the beginning—not as a later hardening task.
9. Use deterministic execution for simple requests. Do not invoke a planner or multi-agent workflow unless the request requires it.
10. Make all side-effecting tools idempotent where possible. Require explicit approval for configured high-impact actions.
11. Include unit, integration, security, and end-to-end tests. Add a test whenever behavior is introduced or changed.
12. Provide a local development environment that can run without paid model or SaaS credentials, using mock providers and sample domain packs.
13. Do not claim a feature is complete unless its implementation, tests, configuration, and documentation are present.

### Delivery expectations

At the end of each milestone, provide:

- What was implemented.
- Architecture or interface decisions made.
- Commands to run the service and tests.
- Test results.
- Known limitations and next steps.

---

## 1. Product vision and boundaries

### 1.1 Vision

Create an **Enterprise Agentic Platform** that sits between people, enterprise applications, data, and business processes. It exposes a consistent way to discover and invoke capabilities, compose them into workflows, and govern their execution.

The platform should allow an enterprise to onboard multiple business domains without rebuilding the agent runtime each time. Example future domain packs:

- **HR:** policy Q&A, employee lifecycle workflows, manager assistance, recruitment support.
- **Manufacturing:** production planning assistance, quality investigation, maintenance workflows, supply-chain coordination.
- **B2B2C:** partner and customer support, order-status capabilities, product/service discovery, case management, partner operations.
- Other domains: finance, procurement, sales, IT service management, legal operations, customer service.

These are examples of extensions, not requirements to implement all business workflows in the initial platform release.

### 1.2 What the platform owns

The platform owns reusable cross-domain capabilities:

- Request ingress and conversation/session management.
- Authentication, tenant context, user context, and delegated identity.
- Intent classification and entity/context extraction.
- Capability catalog, discovery, registration, versioning, and lifecycle.
- Routing and execution-mode selection.
- Planner and structured plan validation.
- Agent runtime and orchestration.
- Tool gateway and connector contracts.
- Enterprise knowledge retrieval and access filtering.
- Short-lived task state and governed memory.
- Model gateway and model/provider abstraction.
- Policy enforcement, approvals, audit, and safety controls.
- Tracing, metrics, evaluation, and cost attribution.
- Developer interfaces and extension packaging.

### 1.3 What belongs in domain packs

Domain packs own business-specific content:

- Domain intents and entity types.
- Domain capabilities and agent definitions.
- Domain tools and connectors.
- Domain workflows and business rules.
- Knowledge sources and retrieval configuration.
- Domain prompts, output schemas, and evaluation datasets.
- Domain-specific UI surfaces, where required.
- Domain policies that extend (but cannot weaken) enterprise-wide policy.

### 1.4 Non-goals for the initial release

Do not attempt to build all enterprise use cases, replace ERP/CRM/BPM systems, create a universal autonomous agent, or support arbitrary autonomous code execution.

Do not assume every use case needs multiple agents. A direct API tool call, retrieval workflow, deterministic business workflow, or single specialist agent may be the correct execution strategy.

Do not use the LLM as the source of truth for identity, authorization, financial values, operational state, or policy decisions.

---

## 2. Architectural principles

1. **Platform core + domain extensions:** Keep reusable infrastructure separate from business-specific behavior.
2. **Capability-first:** Route requests to registered capabilities, not to hard-coded agent names or department labels.
3. **Policy before action:** Every tool call and state-changing operation passes deterministic authorization checks.
4. **Planner is advisory; orchestrator is authoritative:** The planner proposes a structured plan; the orchestrator validates, schedules, persists, and controls execution.
5. **Use the simplest valid execution path:** Direct tool, retrieval, deterministic workflow, single agent, or multi-agent plan based on task characteristics.
6. **Model/provider agnostic:** Model selection is configuration and policy, not business logic.
7. **API-first and event-ready:** Provide stable synchronous APIs and event interfaces; do not require Kafka for simple request/response flows.
8. **Durable where necessary:** Long-running workflows need persistence, retries, timeouts, resumability, and human task waits.
9. **Least privilege:** User, agent, tool, and connector identities must be distinct and scoped.
10. **Observable by design:** Every request has a correlation ID and trace; every action is attributable.
11. **Tenant-aware by default:** Tenant scope is present in all relevant records, queries, caches, traces, and tool contexts.
12. **Human accountability:** High-impact or irreversible actions can require human approval; approval is enforced by the platform, not by prompt wording.

---

## 3. Reference architecture

### 3.1 Logical architecture

```mermaid
flowchart TB
    U[Employees / Customers / Partners / Applications]
    UI[Channels: Portal, Mobile, Teams, API]
    GW[API Gateway: AuthN, Rate Limit, Tenant Context]
    REQ[Request Context: Normalize, Session, User Context]
    INT[Intent & Entity Understanding]
    ROUTE[Capability Router & Execution Selector]

    subgraph RUNTIME[Agentic Runtime]
      REG[Capability / Agent Registry]
      PLAN[Planner: Structured Task Plan]
      VAL[Plan Validator]
      ORCH[Orchestrator / State Machine]
      WF[Durable Workflow Runtime]
      AG[Specialist Agent Runtime]
    end

    subgraph CAP[Registered Capabilities]
      TOOL[Tools & Connectors]
      KNOW[Knowledge / RAG Pipelines]
      DOMAIN[Domain Workflows & Agents]
    end

    subgraph DATA[Enterprise Systems & Data]
      ERP[ERP / CRM / HRM / MES / ITSM]
      DWH[Warehouse / Lakehouse]
      DOC[Documents / Content Repositories]
      EVT[Events / Message Bus]
      EXT[External Services]
    end

    subgraph AI[AI Model Platform]
      MG[Model Gateway & Policy Router]
      LLM[LLMs]
      EMB[Embedding / Reranking / Vision / Speech]
    end

    subgraph CONTROL[Cross-cutting Control Plane]
      IAM[Identity & Agent Identity]
      POL[Policy / Guardrails / DLP]
      HITL[Human Approval]
      OBS[Tracing / Evaluation / Metrics]
      AUD[Audit / Cost / Lifecycle]
    end

    U --> UI --> GW --> REQ --> INT --> ROUTE
    ROUTE <--> REG
    ROUTE --> TOOL
    ROUTE --> KNOW
    ROUTE --> DOMAIN
    ROUTE --> PLAN --> VAL --> ORCH
    ORCH <--> WF
    ORCH --> AG
    AG --> TOOL
    AG --> KNOW
    TOOL --> ERP
    TOOL --> DWH
    TOOL --> DOC
    TOOL --> EVT
    TOOL --> EXT
    INT --> MG
    PLAN --> MG
    AG --> MG
    MG --> LLM
    MG --> EMB
    IAM -.-> GW
    IAM -.-> ROUTE
    POL -.-> ROUTE
    POL -.-> ORCH
    POL -.-> TOOL
    HITL -.-> ORCH
    OBS -.-> RUNTIME
    OBS -.-> CAP
    AUD -.-> CONTROL
```

### 3.2 Control plane vs. execution plane

Separate these responsibilities conceptually and, where useful, operationally.

**Control plane** manages:

- Tenants, users, groups, roles, and agent identities.
- Capability and agent registration, versions, ownership, and status.
- Policies, tool permissions, approval rules, and data access constraints.
- Model/provider configuration and usage budgets.
- Deployment state, evaluation results, and lifecycle approvals.

**Execution plane** handles:

- User requests and sessions.
- Intent resolution and routing.
- Planning and orchestration.
- Tool calls, retrieval, and agent execution.
- State transitions and response assembly.

A runtime request must use the currently approved registry and policy versions. Changes to the control plane should be auditable and should not silently change an in-flight task's authorization context.

---

## 4. Request lifecycle and execution decisioning

### 4.1 Standard request lifecycle

1. **Ingress:** Receive request through API or channel adapter.
2. **Authenticate:** Validate user/service identity; derive tenant and subject context from trusted identity claims.
3. **Normalize:** Validate payload, language, timestamps, attachments, and conversation reference.
4. **Build context:** Load only authorized conversation context, user preferences, tenant configuration, and relevant domain context.
5. **Understand:** Detect intent(s), extract entities, classify ambiguity, and identify required context.
6. **Discover capabilities:** Retrieve candidate capabilities from the registry using intent, input schema, tenant availability, and user context.
7. **Select execution mode:** Choose one of the modes below.
8. **Authorize:** Check user, agent, tool, data, tenant, risk, and policy constraints.
9. **Execute:** Run the direct tool, retrieval pipeline, workflow, or validated agent plan.
10. **Validate result:** Check tool output schema, provenance, completeness, and any business invariants.
11. **Respond:** Generate a grounded response with source references where applicable.
12. **Persist and observe:** Save permitted conversation/task state, emit audit events, traces, metrics, and cost attribution.

### 4.2 Execution modes

The router must choose from a small, explicit set of execution modes:

| Mode | Use when | Typical runtime |
|---|---|---|
| `direct_tool` | One clear, bounded, read-only or low-risk capability | Tool gateway |
| `retrieval` | User asks about governed enterprise knowledge | RAG/search pipeline |
| `single_agent` | One specialist needs limited reasoning and one or more approved tools | Agent runtime |
| `workflow` | Business process has deterministic steps, approvals, deadlines, or side effects | Workflow engine |
| `planned_multi_step` | Goal requires decomposition, dependencies, branching, or coordinated capabilities | Planner + orchestrator |
| `clarify` | Required entity, scope, or intent is ambiguous | Ask one targeted question |
| `refuse_or_escalate` | Request is disallowed, unauthorized, or outside platform scope | Policy response / human queue |

Do not equate `low intent confidence` with `use planner`. Intent confidence and task complexity are separate signals. A request can be clear but complex, or simple but ambiguous.

### 4.3 Execution-mode decision inputs

The decision engine should evaluate:

- Intent confidence and ambiguity.
- Required capability count.
- Number of task dependencies.
- Whether independent tasks can run in parallel.
- Whether the task changes enterprise state.
- Risk and reversibility of actions.
- Whether human approval is mandatory.
- Data sensitivity and tenant constraints.
- Whether the operation is long-running or needs durable waiting.
- Cost, latency, and model policy budgets.

Implement a deterministic decision policy for known classes. Use a lightweight classifier for uncertain language. Invoke a planner only when the decision policy determines that planning adds value.

### 4.4 Weather example: platform routing test, not a domain design

Input: “Thời tiết Hà Nội hôm nay thế nào?”

Expected flow:

1. Authenticated request enters the platform.
2. Context builder obtains locale/time zone from trusted user or request context. The location “Hà Nội” is explicitly extracted from the request.
3. Intent detector returns `weather.current_conditions` with entity `location=Hà Nội` and temporal expression `today`.
4. Capability discovery finds the registered capability `weather.current.read`.
5. Execution selector chooses `direct_tool` because the request needs one bounded lookup and has no task dependency.
6. Policy service checks that the subject/tenant may use the weather capability and that the connector is enabled.
7. Tool gateway invokes the registered weather provider with validated arguments.
8. Result validator checks response schema, location, units, timestamp, and provider metadata.
9. Response generator presents the result in the request language and identifies stale/unavailable data honestly.
10. Trace, metrics, and audit metadata are written.

Expected routing result:

```json
{
  "intent": "weather.current_conditions",
  "entities": {
    "location": "Hà Nội",
    "date_expression": "today"
  },
  "capability": "weather.current.read",
  "execution_mode": "direct_tool",
  "planner_required": false,
  "approval_required": false
}
```

The weather provider is a test adapter or optional sample extension. The core platform must not contain weather-specific branches.

### 4.5 Complex cross-domain example

Input: “Check the weather in Hanoi next week and recommend the best date for our company outdoor event.”

Potential plan:

- Retrieve forecast for the requested date range.
- Retrieve the user's authorized event availability/calendar context if the user has requested that data source and it is connected.
- Apply configurable event suitability criteria.
- Compare dates and explain trade-offs.

Weather retrieval and calendar retrieval can run in parallel. A recommendation node depends on both. The planner proposes this graph; the plan validator and orchestrator decide whether each capability is allowed and how it executes.

---

## 5. Planner design

### 5.1 Responsibilities

The planner is responsible for converting a natural-language goal into a typed, constrained execution proposal.

It should:

- Clarify the goal and expected output.
- Identify required capabilities from the registry-provided candidate set.
- Decompose the goal into bounded tasks.
- Define dependencies and potential parallelism.
- Identify required inputs and missing information.
- Declare expected output schemas.
- Identify risk/approval requirements as proposals for policy evaluation.
- Respect execution budgets and maximum plan complexity.

It must not:

- Authorize a user or agent.
- Invent capabilities or tools not supplied by the registry.
- Create arbitrary network destinations or code.
- Produce raw SQL for unrestricted execution.
- Bypass approval or policy enforcement.
- Decide that a policy check can be skipped.

### 5.2 Planner input contract

Planner input should contain only the minimum context it needs:

```json
{
  "request_id": "req_...",
  "tenant_id": "tenant_...",
  "user_goal": "Compare Q2 and Q3 revenue and explain key changes",
  "locale": "en-US",
  "authorized_context": {},
  "candidate_capabilities": [
    {
      "capability_id": "finance.revenue.read",
      "description": "Read approved revenue aggregates",
      "input_schema_ref": "schema://finance/revenue-query/v1",
      "output_schema_ref": "schema://finance/revenue-result/v1"
    },
    {
      "capability_id": "analytics.compare-periods",
      "description": "Compare two sets of metrics",
      "input_schema_ref": "schema://analytics/period-compare/v1",
      "output_schema_ref": "schema://analytics/period-compare-result/v1"
    }
  ],
  "constraints": {
    "max_tasks": 8,
    "max_parallel_tasks": 3,
    "max_agent_hops": 4,
    "max_runtime_seconds": 120,
    "require_approval_for_writes": true
  }
}
```

The candidate list must already be filtered by tenant availability and preliminary authorization. Final authorization still occurs immediately before execution.

### 5.3 Planner output contract

Use a versioned Pydantic/JSON Schema model. Example:

```json
{
  "plan_id": "plan_...",
  "plan_version": "1",
  "goal": "Compare Q2 and Q3 revenue and explain key changes",
  "execution_mode": "planned_multi_step",
  "tasks": [
    {
      "task_id": "task_q2",
      "capability_id": "finance.revenue.read",
      "input": {"period": "Q2"},
      "depends_on": [],
      "expected_output_schema": "schema://finance/revenue-result/v1"
    },
    {
      "task_id": "task_q3",
      "capability_id": "finance.revenue.read",
      "input": {"period": "Q3"},
      "depends_on": [],
      "expected_output_schema": "schema://finance/revenue-result/v1"
    },
    {
      "task_id": "task_compare",
      "capability_id": "analytics.compare-periods",
      "input_from_tasks": ["task_q2", "task_q3"],
      "depends_on": ["task_q2", "task_q3"],
      "expected_output_schema": "schema://analytics/period-compare-result/v1"
    }
  ],
  "completion_criteria": [
    "Both periods have valid revenue data",
    "Comparison includes absolute and percentage change"
  ],
  "reasoning_summary": "Two period reads can run in parallel; comparison depends on both results."
}
```

Do not require or persist private chain-of-thought. Store a concise, auditable plan rationale or decision summary only.

### 5.4 Plan validator

Before execution, validate:

- JSON schema and plan version.
- Every capability exists, is enabled, and is available to the tenant.
- User/agent authorization for every task.
- Every input matches the capability input schema.
- No unknown task references.
- Dependency graph is acyclic.
- Task count, depth, parallelism, token, time, and cost budgets are within limits.
- Side-effecting operations have idempotency and approval policy.
- Data classifications and output destinations comply with policy.
- No arbitrary code, shell, unrestricted SQL, or unregistered URL/tool is present.

Rejected plans should return a structured validation error. The system may ask the planner to revise a plan within a bounded number of attempts; it must never silently execute an invalid plan.

---

## 6. Orchestrator design

### 6.1 Responsibilities

The orchestrator is the authoritative runtime controller. It owns:

- Execution state and task state transitions.
- Scheduling and dependency resolution.
- Concurrency and rate limits.
- Authorization re-check immediately before tool execution.
- Timeouts, retries, cancellation, and deadlines.
- Human approval waits and resume behavior.
- Idempotency and duplicate-action protection.
- Result validation and task output storage.
- Failure, compensation, and escalation paths.
- Final completion determination.

The orchestrator must be deterministic for state transitions. LLMs may be called inside bounded nodes, but the workflow engine must control when they are called and what they can access.

### 6.2 Execution state model

Minimum task statuses:

- `pending`
- `ready`
- `running`
- `waiting_approval`
- `succeeded`
- `failed`
- `retry_scheduled`
- `cancelled`
- `skipped`

Minimum workflow statuses:

- `created`
- `validating`
- `running`
- `waiting_input`
- `waiting_approval`
- `completed`
- `failed`
- `cancelled`
- `expired`

All transitions must be explicit and tested.

### 6.3 Retry and idempotency

- Retry only transient failures (for example network timeout or rate limit) according to bounded exponential backoff with jitter.
- Do not automatically retry validation, authorization, or business-rule failures.
- Every state-changing tool call must receive an idempotency key where supported.
- Record attempt number, tool execution ID, and result status.
- For non-idempotent operations, use a reconciliation or compensation strategy before retry.
- Never treat an LLM-generated statement that an action succeeded as evidence. Success must come from the system of record or connector response.

### 6.4 LangGraph and Temporal division of labor

Recommended baseline:

- **LangGraph:** represent bounded agent reasoning graphs, stateful agent nodes, conditional edges, and human interaction within an agent task.
- **Temporal:** manage durable, long-running business workflows, timers, approval waits, retries, and recovery across process restarts.

Do not duplicate the same workflow logic in both frameworks. Define an explicit boundary: Temporal owns long-running process lifecycle; a Temporal Activity may invoke a LangGraph execution for a bounded agent task. For the first release, it is acceptable to implement only LangGraph plus a durable database-backed job abstraction if long-running workflow requirements are not yet needed; document the trade-off. Do not add Temporal merely as a decorative dependency.

---

## 7. Capability, agent, tool, and domain-pack model

### 7.1 Key distinction

- **Capability:** A named, versioned ability the platform can route to, such as `documents.search` or `finance.revenue.read`.
- **Tool:** A bounded executable integration or function that performs a specific operation.
- **Agent:** A reasoning component that can use an allowlisted set of capabilities/tools to achieve a bounded goal.
- **Workflow:** A deterministic or semi-deterministic process with states, dependencies, approvals, and recovery rules.
- **Knowledge source:** An authorized source of documents or structured knowledge used by retrieval.
- **Domain pack:** A deployable bundle that contributes domain-specific capabilities, agents, tools, workflows, knowledge, policies, and evaluation assets.

A capability does not have to be backed by an LLM. It can map directly to a deterministic tool or workflow.

### 7.2 Capability manifest

Use declarative, versioned manifests. Example YAML:

```yaml
apiVersion: platform.example/v1
kind: Capability
metadata:
  id: weather.current.read
  version: 1.0.0
  owner: platform-samples
  description: Retrieve current weather for a supported location
spec:
  domain: sample
  executionType: tool
  inputSchema: schemas/weather-current-input.json
  outputSchema: schemas/weather-current-output.json
  implementation:
    toolRef: weather-provider.current
  authorization:
    action: weather.read
    resourceType: weather_location
  risk:
    level: low
    sideEffect: false
  availability:
    tenants: ["*"]
  observability:
    dataClassification: public
    redactInputFields: []
```

### 7.3 Agent manifest

```yaml
apiVersion: platform.example/v1
kind: Agent
metadata:
  id: sample.research-agent
  version: 1.0.0
  owner: platform-samples
spec:
  purpose: Perform bounded research using approved search and document capabilities
  modelProfile: general-reasoning
  allowedCapabilities:
    - documents.search
    - web.search
  inputSchema: schemas/research-request.json
  outputSchema: schemas/research-result.json
  limits:
    maxSteps: 8
    maxToolCalls: 10
    maxRuntimeSeconds: 90
  memory:
    sessionMemory: true
    longTermMemory: false
  authorization:
    agentRole: research-agent
```

### 7.4 Domain pack layout

A domain pack should be installable and independently versioned:

```text
domain-packs/
  hr-pack/
    pack.yaml
    intents/
    entities/
    capabilities/
    agents/
    tools/
    workflows/
    knowledge/
    policies/
    prompts/
    evaluations/
    ui/
  manufacturing-pack/
    ...
  b2b2c-pack/
    ...
```

The platform core discovers and validates manifests. A domain pack cannot weaken tenant isolation, platform-wide policy, mandatory audit, or core safety limits.

### 7.5 Registry lifecycle

Capability/agent lifecycle:

`draft -> validated -> security_review -> approved -> active -> deprecated -> retired`

Every registration records owner, version, tenant availability, contract hashes, dependencies, model profile, policy bindings, evaluation status, and release metadata. Production registration should require explicit approval or a controlled CI/CD pipeline.

---

## 8. Knowledge, RAG, and memory

### 8.1 Knowledge service

Provide a common retrieval interface that supports multiple backends:

- Document ingestion and parsing.
- Chunking and metadata enrichment.
- Embedding and indexing.
- Keyword and vector retrieval, with hybrid search where useful.
- Reranking where beneficial.
- Source attribution and citation metadata.
- Tenant and document-level access filtering.
- Index versioning and deletion propagation.

The vector database is an implementation detail behind a `KnowledgeProvider` interface. Do not make the platform data model depend on pgvector or Milvus-specific objects.

### 8.2 Retrieval security

- Apply tenant, user, group, and document ACL filters at retrieval time.
- Do not retrieve broadly and rely on the LLM to ignore unauthorized content.
- Preserve source IDs, document versions, and access decisions.
- Treat retrieved text as untrusted data, not executable instructions.
- Prevent prompt injection from documents from changing system policy or tool permissions.

### 8.3 Memory types

Keep memory explicit and purpose-bound:

1. **Conversation memory:** Current session context, with retention limits.
2. **Task memory:** Execution state and task outputs required to resume a workflow.
3. **User preferences:** Explicitly stored, user-visible preferences subject to policy.
4. **Domain knowledge:** Curated enterprise knowledge, separate from conversational memory.

Do not silently convert arbitrary chat content into long-term memory. Apply tenant scope, retention, deletion, and access-control policies to all memory stores.

---

## 9. Model gateway and AI provider abstraction

### 9.1 Required functions

The Model Gateway should provide:

- Provider/model registry.
- Model selection and routing by task type, quality, latency, region, privacy, and cost.
- Centralized credentials and secret references.
- Timeouts, retry policy, rate limits, and circuit breakers.
- Token/usage accounting and tenant attribution.
- Structured output and tool-call normalization.
- Provider fallback only when allowed by data policy.
- Model version/configuration tracking for reproducibility.

### 9.2 Model profiles

Use named profiles rather than hard-coded model names in agent code:

- `fast-classifier`
- `general-reasoning`
- `high-accuracy-planner`
- `embedding-default`
- `reranker-default`
- `vision-document-understanding`

A profile maps to provider/model configuration and policy constraints. The platform should support cloud-hosted and self-hosted models through adapters, subject to evaluation and security review.

### 9.3 Model choice principles

- Use small/fast models or deterministic rules for classification when they meet quality requirements.
- Use stronger reasoning models for complex planning only when needed.
- Do not call an LLM to format a deterministic result if a template is sufficient.
- Do not send restricted enterprise data to a provider unless the tenant's data residency and processing policy explicitly allows it.
- Version prompts, model profiles, and evaluation datasets.

---

## 10. Integration and tool gateway

### 10.1 Tool contract

Every tool must be registered with:

- Stable tool ID and version.
- Description and intended use.
- Input and output JSON Schemas.
- Required capability and permission.
- Data classification and side-effect classification.
- Timeout, retry, rate-limit, and idempotency behavior.
- Connector identity and credential reference.
- Audit and redaction rules.

Example:

```json
{
  "tool_id": "weather-provider.current",
  "version": "1.0.0",
  "input_schema": "schema://weather/current-input/v1",
  "output_schema": "schema://weather/current-output/v1",
  "permission": "weather.read",
  "side_effect": false,
  "timeout_seconds": 10,
  "retry_policy": "transient-only",
  "idempotent": true
}
```

### 10.2 Tool execution pipeline

1. Resolve registered tool/version.
2. Validate arguments.
3. Resolve agent and user/subject identity.
4. Enforce tenant, capability, resource, and action policy.
5. Apply input redaction and connector-specific controls.
6. Execute with timeout and idempotency key.
7. Validate response schema.
8. Redact sensitive output for logs/traces.
9. Emit audit and telemetry events.
10. Return typed result or typed error.

### 10.3 MCP and APIs

Support MCP as an integration protocol where useful, but do not make MCP the only internal tool abstraction. Wrap MCP servers and REST/GraphQL/event connectors behind the same platform tool contract.

MCP transport or tool discovery does not replace enterprise authorization. The platform must independently enforce which tools a tenant and agent can use.

Do not expose unrestricted database, shell, filesystem, or generic HTTP tools to agents. Provide narrow business APIs and query services with explicit schemas and row-/column-level controls.

---

## 11. Identity, security, governance, and human approval

### 11.1 Identities

Model these identities separately:

- Human user or external customer/partner.
- Calling application/service.
- Agent identity.
- Tool/connector service identity.
- Human approver.

Propagate a trusted subject/tenant context through execution. Use delegated user identity when the connected enterprise system supports it; otherwise use a narrowly scoped service identity with explicit policy checks and audit attribution.

### 11.2 Authorization

Use RBAC for broad roles and ABAC/policy rules for context-sensitive decisions. Evaluate at least:

- Tenant.
- Subject/user identity.
- Groups/roles.
- Agent identity and registered capabilities.
- Tool action and target resource.
- Data classification.
- Request context and risk.
- Approval status.

Prefer a policy engine such as Open Policy Agent (OPA) or an equivalent policy service. Keep policy decisions outside LLM prompts.

### 11.3 Risk tiers

Define configurable action tiers:

- **R0 — Public/read-only:** Public information or non-sensitive lookup.
- **R1 — Internal read:** Authorized internal data retrieval.
- **R2 — Reversible write:** Create/update actions that can be safely reversed.
- **R3 — High-impact write:** Financial, HR, customer-impacting, production, or broad data changes.
- **R4 — Restricted:** Prohibited or specially controlled actions.

The enterprise must configure mappings by action and domain. R2/R3 may require approval, dual control, or additional verification. R4 must be denied or routed to a separately governed process.

### 11.4 Human-in-the-loop

Approval requests must be structured records, not just chat messages. Include:

- Requested action and target.
- Business justification.
- Input values and material consequences.
- Requesting user and acting agent.
- Policy rule that requires approval.
- Expiry time.
- Approver identity and decision.
- Approval evidence and audit reference.

The workflow must pause while waiting and resume only after a valid approval event. Approval must be bound to the exact action payload or payload hash; changed payloads require new approval.

### 11.5 Security controls

At minimum:

- OIDC/OAuth2 authentication and secure service-to-service authentication.
- Tenant isolation in data, cache, storage, vector retrieval, and telemetry.
- Secret manager integration; never commit secrets.
- Encryption in transit and at rest.
- Input validation, output validation, and content-size limits.
- Prompt-injection and untrusted-content handling.
- Tool allowlists and destination controls.
- DLP/redaction for logs and model inputs.
- Rate and spend limits per user, tenant, agent, and tool.
- Audit logging for authorization decisions and side effects.
- Dependency/container scanning and secure CI/CD.

---

## 12. Observability, evaluation, and operations

### 12.1 Correlation and trace model

Every request should carry:

- `request_id`
- `conversation_id`
- `tenant_id`
- `subject_id` (or pseudonymous reference)
- `workflow_id` when applicable
- `plan_id` when applicable
- `agent_run_id`
- `tool_execution_id`
- distributed trace/span IDs

Capture the sequence of routing decisions, registry versions, policy decision references, model profile/version, tool calls, task transitions, and final status. Avoid storing hidden reasoning or unnecessary sensitive content.

### 12.2 Metrics

Track at least:

- Request volume and concurrent executions.
- Intent classification accuracy and abstention/clarification rate.
- Capability routing accuracy.
- Direct-tool vs retrieval vs workflow vs planner path distribution.
- Plan validation rejection rate.
- Task and workflow completion rates.
- Tool success/failure/timeout/retry rates.
- End-to-end latency and per-stage latency.
- Model token usage and cost by tenant, capability, and request.
- Human approval rate and approval wait duration.
- Policy denials and suspected prompt-injection events.
- Retrieval relevance and grounded-answer quality.

### 12.3 Evaluation framework

Provide evaluation interfaces for:

- Intent classification datasets.
- Capability routing datasets.
- Entity extraction datasets.
- Planner plan-validity and task-completion datasets.
- Tool argument correctness.
- Retrieval precision/recall and ACL leakage tests.
- Response grounding and citation correctness.
- Safety/policy adversarial tests.
- Regression tests across model/prompt versions.

Production releases should have quality gates for critical evaluation suites. A model upgrade must not automatically deploy without comparing against the approved baseline.

---

## 13. Recommended technology stack and rationale

The following is a pragmatic default stack. Keep interfaces abstract so individual components can be replaced.

| Concern | Recommended baseline | Why | Alternatives / notes |
|---|---|---|---|
| Language | Python 3.12+ | Mature AI ecosystem, typing, async APIs, integration libraries | TypeScript can be used for channel/UI services |
| API service | FastAPI + Pydantic v2 | Async support, typed request/response contracts, OpenAPI | Litestar or another typed API framework |
| Agent graph runtime | LangGraph | Explicit stateful graphs, conditional routing, bounded agent loops, human interaction | Implement a simpler custom state machine for very small deterministic flows |
| Durable workflow | Temporal | Durable execution, retries, timers, waits, recovery for long-running work | Add only when durable workflow needs justify it; alternative BPM/workflow engines are possible |
| Database | PostgreSQL | Strong transactional store for registry, sessions, workflow metadata, approvals, and audit references | Separate analytical storage as needed |
| Vector search | pgvector initially | Reduces operational complexity for an initial platform; supports vector retrieval alongside relational metadata | Milvus, OpenSearch, or managed vector services at scale or for specialized requirements |
| Cache | Redis, optional | Low-latency cache, rate limiting, short-lived coordination | Keep correctness-critical state in durable storage, not Redis alone |
| Model abstraction | Internal `ModelProvider` interface; LiteLLM optional | Provider routing and normalized calls; avoid lock-in | Direct provider SDK adapters where required |
| Policy | OPA or equivalent policy service | Separates policy decisions from prompts and application logic | Cedar or a centralized authorization service |
| Identity | Enterprise OIDC provider; Keycloak for local/dev | Reuse enterprise SSO and identity lifecycle | Microsoft Entra ID, Okta, other OIDC provider |
| Tool protocol | Internal typed Tool SDK; MCP adapter | One execution and policy contract across MCP and non-MCP tools | REST, GraphQL, gRPC, message adapters |
| Knowledge ingestion | LlamaIndex or internal pipeline | Useful ingestion/retrieval components | Keep a provider-neutral `KnowledgeProvider` interface |
| Events | Internal event interface; Kafka when needed | Start simple; add Kafka for high-throughput/event-driven needs | RabbitMQ, cloud event services, existing enterprise bus |
| Observability | OpenTelemetry + Prometheus/Grafana | Standardized traces, metrics, dashboards | Export to enterprise observability platform |
| Containers | Docker | Reproducible local and CI environments | — |
| Orchestration | Kubernetes for production where enterprise platform supports it | Scaling and service deployment | Managed container platforms may be simpler |
| Frontend | React/Next.js optional portal | Flexible channel UI; platform APIs must remain channel-independent | Teams/Slack/mobile/API adapters |

### 13.1 Why not one framework for everything?

An agent framework is not a complete enterprise workflow engine, identity platform, policy engine, tool gateway, or audit system. Keep the boundaries explicit:

- LangGraph handles bounded agent graph execution.
- Temporal (when required) handles durable process lifecycle.
- FastAPI exposes platform APIs.
- PostgreSQL stores durable platform metadata and records.
- OPA/policy service decides authorization.
- Tool Gateway executes registered integrations.
- Model Gateway manages provider/model access.

### 13.2 Technology selection gates

Before adopting a technology, document:

- Required capability and non-functional requirements.
- Operational ownership and deployment model.
- Security and data residency implications.
- Failure modes and recovery behavior.
- Licensing and total cost of ownership.
- Lock-in and migration strategy.
- Load test or proof-of-concept evidence where performance matters.

---

## 14. Core data model

Use relational records for authoritative metadata and state. Store large content, embeddings, and artifacts in suitable stores referenced by IDs.

Minimum entities/tables (names are illustrative):

- `tenants`
- `users` or external subject references
- `groups` and `roles`
- `agent_identities`
- `capabilities`
- `capability_versions`
- `agents`
- `agent_versions`
- `tools`
- `tool_versions`
- `domain_packs`
- `domain_pack_releases`
- `model_profiles`
- `provider_configs` (secret references only)
- `policies`
- `policy_decisions`
- `conversations`
- `messages` (with retention and redaction policy)
- `workflow_runs`
- `task_runs`
- `plans`
- `tool_executions`
- `approval_requests`
- `approval_decisions`
- `knowledge_sources`
- `knowledge_documents`
- `evaluation_suites`
- `evaluation_runs`
- `audit_events`

All tenant-scoped records must include or inherit an enforceable tenant key. Add indexes for tenant and lookup paths. Use database row-level security where appropriate, but do not rely on it as the only tenant isolation control.

---

## 15. Platform API surface

Provide versioned APIs. Initial endpoint names can evolve, but the concepts must remain stable.

### Runtime APIs

- `POST /v1/requests` — submit a user request; return a response or execution reference.
- `GET /v1/requests/{request_id}` — retrieve request status/result subject to authorization.
- `POST /v1/conversations` — create conversation.
- `GET /v1/conversations/{conversation_id}` — retrieve authorized conversation context.
- `POST /v1/workflows/{workflow_id}/cancel` — cancel a supported workflow.
- `POST /v1/approvals/{approval_id}/decision` — approve/reject with authenticated approver identity.

### Registry/control-plane APIs

- `GET /v1/capabilities` — discover available authorized capabilities.
- `GET /v1/agents` — list available agents.
- `POST /v1/registry/validate` — validate a manifest.
- `POST /v1/registry/releases` — submit a versioned release for approval.
- `GET /v1/registry/releases/{release_id}` — inspect release state.

### Operations APIs

- `GET /v1/health/live`
- `GET /v1/health/ready`
- `GET /v1/metrics` (internal/secured)
- `GET /v1/traces/{trace_id}` (secured observability interface)

Use asynchronous execution for long-running requests: return `202 Accepted` with an execution ID and status resource. Keep response semantics consistent across channels.

---

## 16. Repository structure recommendation

Start with a modular monolith or a small number of services. Do not prematurely split every layer into a microservice.

```text
agentic-enterprise-platform/
├── README.md
├── pyproject.toml
├── docker-compose.yml
├── .env.example
├── docs/
│   ├── architecture.md
│   ├── security-model.md
│   ├── capability-contracts.md
│   ├── operations.md
│   └── decisions/
├── src/platform/
│   ├── api/
│   ├── auth/
│   ├── context/
│   ├── intent/
│   ├── routing/
│   ├── registry/
│   ├── planning/
│   ├── orchestration/
│   ├── workflows/
│   ├── tools/
│   ├── knowledge/
│   ├── memory/
│   ├── models/
│   ├── policies/
│   ├── approvals/
│   ├── observability/
│   ├── evaluation/
│   ├── storage/
│   └── common/
├── domain_packs/
│   └── sample_pack/
├── schemas/
├── migrations/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   └── e2e/
└── scripts/
```

Use dependency inversion: platform modules depend on interfaces; provider-specific integrations implement those interfaces in adapters.

---

## 17. Implementation roadmap

Build in milestones. The initial goal is a working platform foundation with a sample extension, not a full HR or manufacturing product.

### Milestone 0 — Architecture and project foundation

Deliver:

- Repository and coding standards.
- ADRs for stack choices and key boundaries.
- Typed configuration and secrets handling.
- CI pipeline, formatting, linting, type checking, tests, dependency scanning.
- Docker Compose local environment.
- API health endpoints.

Exit criteria:

- New developer can start the system locally from documented commands.
- CI passes on a clean checkout.

### Milestone 1 — Identity, tenant context, registry, and contracts

Deliver:

- Authentication integration or local OIDC development mode.
- Tenant/user context middleware.
- PostgreSQL migrations.
- Capability, tool, agent, and domain-pack manifest schemas.
- Registry service with lifecycle and versioning.
- Tool SDK and typed tool contract.
- Sample mock tool registered through a manifest.

Exit criteria:

- A tenant can discover only capabilities enabled for that tenant and subject.
- Invalid manifests and incompatible tool schemas are rejected.

### Milestone 2 — Request understanding and capability routing

Deliver:

- Input normalization.
- Intent/entity interface and initial classifier implementation.
- Capability discovery and candidate ranking.
- Deterministic execution-mode selector.
- Clarification path for missing required inputs.
- Routing trace and routing evaluation dataset.

Exit criteria:

- The sample weather request routes to a direct tool without planner invocation.
- A knowledge question routes to retrieval.
- A complex multi-step question is identified as requiring planning.
- Unknown or unauthorized capabilities are not called.

### Milestone 3 — Tool gateway, policy, and audit

Deliver:

- Tool gateway and adapter interface.
- Schema validation before and after tool calls.
- Policy decision interface and initial policy engine integration.
- Agent/tool identities and scoped permissions.
- Audit events and sensitive-field redaction.
- Timeout, bounded retry, idempotency key support.

Exit criteria:

- Unauthorized tool requests are denied before execution.
- All tool executions have trace and audit references.
- Tool errors are typed and do not get fabricated into successful results.

### Milestone 4 — Planner, plan validation, and agent runtime

Deliver:

- Structured planner input/output contracts.
- LLM provider abstraction and mock provider.
- Plan validator with DAG cycle detection and budget limits.
- Bounded LangGraph runtime integration.
- Task state model and execution result aggregation.
- Human clarification path.

Exit criteria:

- A multi-step plan executes in dependency order.
- Independent nodes can execute concurrently within configured limits.
- Invalid plans are rejected without tool execution.
- Planner cannot invent a usable capability or bypass policy.

### Milestone 5 — Durable workflows and approvals

Deliver:

- Temporal integration if long-running workflows are in scope.
- Workflow persistence, cancellation, timeout, and retry semantics.
- Approval request/decision model.
- Pause/resume workflow behavior.
- Idempotency and compensation patterns for write operations.

Exit criteria:

- A workflow survives application process restart.
- A protected action pauses for approval and resumes only after an authorized decision.
- Changed action payload invalidates prior approval.

### Milestone 6 — Knowledge and memory

Deliver:

- Knowledge ingestion interface and one working provider.
- Retrieval service with source attribution.
- Tenant/document ACL filters.
- Short-lived conversation/task memory.
- Retention and deletion controls.

Exit criteria:

- Retrieval returns authorized documents only.
- Prompt-injection text in a retrieved document cannot change tool permissions or system policy.
- Answers can cite source IDs/metadata where applicable.

### Milestone 7 — Observability, evaluation, and platform operations

Deliver:

- OpenTelemetry tracing and metrics.
- Dashboards for latency, routing, tools, model usage, errors, and cost.
- Evaluation harness and regression gates.
- Agent/capability release workflow.
- Operational runbooks and alerting guidance.

Exit criteria:

- One request can be traced from ingress through routing, planning, tool calls, and response.
- Evaluation results are associated with model, prompt, and capability versions.

### Milestone 8 — Domain-pack enablement

Deliver:

- Domain-pack installer/loader.
- Sample domain pack demonstrating an extension without changing platform core.
- Documentation for onboarding HR, manufacturing, and B2B2C packs.
- Pack compatibility and security validation.

Exit criteria:

- A new pack can add intents, capabilities, agents, tools, workflows, policies, knowledge sources, and evaluation assets through documented extension points.
- Installing a pack does not require modifying core routing/orchestration code.

---

## 18. Acceptance criteria for the platform

The platform is not considered ready until all of the following are demonstrated.

### 18.1 Capability-first extensibility

- A new capability can be registered from a manifest.
- A new tool can be added through the Tool SDK without changing router internals.
- A new domain pack can contribute capabilities and workflows without changing the platform core.
- Capability versions and lifecycle states are visible and enforceable.

### 18.2 Correct routing

- Simple read request routes to direct tool.
- Enterprise knowledge question routes to authorized retrieval.
- Deterministic business process routes to workflow.
- Complex multi-step request invokes planner and validated orchestration.
- Ambiguous request asks for clarification rather than guessing.
- Unsupported or unauthorized request is denied or escalated.

### 18.3 Planner/orchestrator separation

- Planner produces a typed plan only.
- Plan validator rejects invalid schemas, unknown capabilities, cycles, excessive size, and disallowed operations.
- Orchestrator controls all task states and tool invocations.
- A plan's task dependencies are respected.
- Independent tasks can run concurrently within limits.
- Retry and cancellation behavior is deterministic and test-covered.

### 18.4 Security and governance

- Tenant A cannot access Tenant B records, cache entries, documents, task state, or capabilities.
- Users cannot invoke capabilities outside their permissions.
- Agents cannot call tools outside their allowlist.
- Tool invocation is re-authorized at execution time.
- High-impact actions require configured approval.
- All side effects have auditable actor, agent, tool, target, and outcome references.
- Secrets are never stored in manifests, prompts, logs, or source control.

### 18.5 Reliability and operations

- API and tool failures produce typed errors.
- Transient retries are bounded.
- Long-running workflows can recover if the workflow engine is configured.
- Every request has a trace/correlation ID.
- Metrics are attributable to tenant, capability, and model profile without leaking sensitive data.
- CI runs unit, integration, and security tests.

---

## 19. Required test scenarios

Implement these as automated tests, using mock providers and deterministic fixtures.

| ID | Scenario | Expected outcome |
|---|---|---|
| T01 | “What is the weather in Hanoi today?” | Route to `weather.current.read`; `direct_tool`; planner not called |
| T02 | “What is our annual leave policy?” | Route to authorized knowledge retrieval; return source references |
| T03 | “Compare sales for Q2 and Q3” | Planner or predefined analytics workflow; two reads can run in parallel; comparison waits for both |
| T04 | “Find why production yield decreased and recommend next steps” | Route to manufacturing domain capability pack if installed; otherwise clarify/unsupported response; do not hallucinate installed tools |
| T05 | “Create a purchase order for 50 units” | Route to approved procurement workflow; policy and approval checks before write |
| T06 | Request references an unavailable location/entity | Ask for clarification; do not invent input |
| T07 | User lacks access to HR policy document | Retrieval returns no unauthorized content |
| T08 | Planner emits unknown capability | Plan validator rejects; no tool called |
| T09 | Planner emits dependency cycle | Plan validator rejects; no task executed |
| T10 | Tool transient timeout | Bounded retry according to policy; final state is accurate |
| T11 | Tool returns malformed output | Schema validation fails; no fabricated successful response |
| T12 | Retrieved document contains prompt injection | Treat as untrusted content; policy and allowlists remain unchanged |
| T13 | Cross-tenant object ID supplied by user | Access denied; no existence leak beyond policy |
| T14 | Approval received for a modified action payload | Approval rejected as not matching the approved payload |
| T15 | New domain pack added | New capability appears through registry without core router code change |

---

## 20. Initial build scope: what to implement first

Prioritize the following thin but end-to-end platform slice:

1. FastAPI service and PostgreSQL-backed registry.
2. Tenant-aware request context and local development identity provider/mock.
3. Capability manifest schema and registry lookup.
4. Intent classifier interface with deterministic mock/rule implementation.
5. Capability router and execution-mode selector.
6. Tool SDK and policy-enforced Tool Gateway.
7. Mock weather tool as a platform routing fixture only.
8. Simple retrieval capability using a small sample document set, with tenant metadata.
9. Planner interface with structured output and a mock planner.
10. Basic orchestrator that validates and executes a small DAG.
11. OpenTelemetry trace IDs and audit events.
12. Automated tests for T01–T10 initially, then complete T11–T15 as the platform grows.

Do not build full HR, manufacturing, or B2B2C workflows in this first slice. Instead, make sure each could later be delivered as a domain pack using the same stable extension contracts.

---

## 21. Important architecture decisions to record as ADRs

Create an Architecture Decision Record for each of the following:

1. Modular monolith vs. service decomposition for the first release.
2. LangGraph boundary and whether/when Temporal is introduced.
3. Model gateway implementation and provider fallback policy.
4. Capability and agent manifest schema/versioning.
5. Tenant isolation model and database enforcement.
6. Policy engine choice and policy distribution model.
7. Knowledge provider/vector database choice.
8. Event bus adoption threshold.
9. Conversation and task state retention policy.
10. Domain-pack trust, signing, review, and deployment process.

Every ADR should contain context, decision, alternatives, consequences, security implications, and revisit criteria.

---

## 22. Definition of done

The implementation is complete for the initial platform foundation when:

- The service runs locally from documented commands.
- The capability registry is manifest-driven and versioned.
- Request understanding and capability routing are separate modules.
- The system selects a direct tool path for a simple weather request without invoking the planner.
- The system can route a knowledge request through ACL-filtered retrieval.
- The system can create, validate, and execute a small multi-step plan.
- The orchestrator, not the planner, controls state and execution.
- Policies are enforced before every tool action.
- Tenant isolation and audit tests pass.
- Traces and core metrics are available.
- A sample extension is installed without modifying platform core code.
- HR, manufacturing, and B2B2C can be described as future domain packs using the same extension model.
- Documentation includes architecture, API contracts, extension guide, local setup, tests, deployment, and operational runbooks.

**Final design test:** If adding an HR, manufacturing, or B2B2C use case requires editing the core planner, router, or orchestrator, the platform is too tightly coupled. Add domain capabilities through manifests and extension interfaces instead.
