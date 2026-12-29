# Deep dive 08 — Knowing whether it is any good: evaluation and observability as an operating model

Every earlier deep dive ended with a suite, a metric or an alert. This one asks what happens to them after
launch: who reads them, how often, what they decide with them, and whether the numbers can carry the
decisions put on them. It compares the design with the products teams use to observe and evaluate language
model applications, with the published method for evaluating them, with the open standard for recording
them, and with what regulators and control frameworks ask an operator to show. It lays out the alternatives
for every sub-step and records what changed in the design as a result.

- **Reviewed:** 2026-12-25, against vendor documentation, project documentation, licence files and release
  notes, the OpenTelemetry specification, published engineering practice and incident write-ups, research
  papers, and the text of regulations and frameworks (sources at the end). Pages were read on that day
  through a tool that summarises. The twenty facts the decisions rest on — licences, what each open-source
  edition includes, the wording of the standard and of the law — were then checked a second time against
  the page itself. Where a claim was seen only in a summary or a secondary source it is marked *reported*,
  and §9 lists what could not be confirmed.
- **Scope:** English only. From a request having been answered to a person being able to say, with
  evidence, how good the answers are and what to change: what is recorded and where, who may read a request
  and its answer afterwards, how an expert's judgement is captured, how an automatic judge earns trust, what
  a release gate can and cannot prove, what is promised in production, how a change of model or prompt is
  handled, what the spend buys, who receives which alert, and what is shown to an auditor. The suites
  themselves were designed in deep dives 01 to 06; measuring the people who approve was deep dive 05; the
  isolation check and the access report were deep dive 07.
- **Decision record:** [ADR-025](../decisions/ADR-025-quality-operating-model.md), amending
  [ADR-013](../decisions/ADR-013-observability.md).
- **Authoritative design after this review:** [01 §4 and §5](../platform/01-architecture.md),
  [02 §3.4, §5.11, §6, §12.3, §15, §16.2, §17, §19, §21.2 and §21.3](../platform/02-contracts.md),
  [03 §4, §5, §11 and §13](../platform/03-data-model.md),
  [04 §2.3, §4.3, §9.6 and §12](../platform/04-security-governance.md),
  [05 §1](../platform/05-runtime-design.md),
  [06 §1, §2.3, §2.4, §5.2, §6, §7 and §8](../platform/06-observability-evaluation.md),
  [07 §3.2, §3.3, §4, §6 and §7](../platform/07-deployment-operations.md),
  [08 §2, §3, §8.4, §8.7 and §12](../platform/08-domain-pack-sdk.md),
  [usecases/01](../usecases/01-sample-pack.md) and [usecases/02](../usecases/02-collections-pack.md).
- **Work packages affected:** WP-0.1, WP-0.3, WP-1.1, WP-1.2, WP-1.3, WP-1.5, WP-2.1, WP-2.2, WP-3.1, WP-3.2,
  WP-3.3, WP-4.4, WP-6.2, WP-6.6, WP-7.1, WP-7.2, WP-7.3, WP-7.4, WP-7.5, WP-8.1, WP-8.2, WP-9.3, WP-9.4, WP-9.6, WP-9.7, WP-10.3,
  and the new WP-7.9 (reviewing answers)
  and WP-7.10 (judges, live checks and the quality figure).

---

## 1. Findings in brief

The design measured a great deal and gave nobody the job of reading it. Its tests were sound; what was
missing was anyone whose job was to read their results and act on them.

| # | Finding | Why it matters | What changed |
|---|---|---|---|
| 1 | An expert could label what a user *meant* but had no way to say whether an *answer* was right. The main sources on evaluation put that judgement first | The only measure of live quality was a thumbs rating that a few users in a hundred give, and suites written before launch | A review queue for answers: a random sample per capability (one thing the assistant can do, such as answer metric questions) each week plus flagged requests; the expert marks each pass or fail and names the kind of failure, with the same privacy limits as the existing review of what users meant (§3.4) |
| 2 | Failures had no vocabulary. "Wrong answer" was one reason code | Fixes follow from *which* failure is common, and a judge can only be validated for one failure | A list of failure modes per pack, owned by the use case's expert and revised as reviews turn up new ones (§3.5) |
| 3 | The judge that removes unsupported statements had never been compared with a person's labels | A judge that always says "supported" scores 95 % agreement when 5 % of statements are wrong. Without its hit rate on good answers and on bad ones (true-positive and true-negative rates) nobody knows what its verdict is worth | A judge is validated against expert labels on a held-out split (examples it was not tuned on), per prompt version and per model served, in each environment; one that is not validated is reported but decides nothing. The judge that removes statements is the one exception — it can only take a statement out, so it keeps acting, is measured on the model it actually runs on, and raises an alert while it has no valid measurement (§3.6) |
| 4 | Release gates (pass-or-fail thresholds) of "≥ 0.90" sat on suites (sets of test cases) of 10 to 42 cases, and a comparison with the baseline (the last approved run) failed on a drop of two points | With thirty cases, 27 right (90 %) could really mean anywhere from 74 % to 97 %. Two points on thirty cases is less than one case. Gates that flip by chance are re-run until green, then ignored | Per-case results are stored; every share is reported with its interval; a baseline comparison counts the cases that flipped and tests whether chance explains them (a sign test); invariants — rules that must hold every time, such as never citing a forbidden document — stay exact (§3.8) |
| 5 | Production objectives covered availability and latency only | A platform can meet every objective while its answers get worse | A quality figure per capability — the share of randomly sampled answers the expert passed, with its interval — an objective for it declared by the pack, and a rule for what happens when it is missed (§3.9) |
| 6 | In production nothing recorded what a model was shown or what it said, and the setting that would record it was refused outside development | The most repeated advice in the field is to read real cases. Engineers could not, and a wrong answer could be explained only by reproducing it | The exchange with the model can be kept **by reference** — saved in the platform's own storage, the trace carrying only a pointer to it, a pattern the OpenTelemetry conventions (the open standard for recording traces) recommend for production where volume or sensitive data is a concern — for a tenant that opts in, for days not months, read through one audited endpoint by a holder of a sensitive permission (§3.3) |
| 7 | The optional store for prompts and traces was the only place with a screen for reviewing, and its open-source edition cannot restrict a user to one project, set retention or log who read what | Putting several tenants' production content there would undo the isolation of deep dive 07. The same is true, in different ways, of the alternatives | Production review lives in the platform, under its own access rules. The store is an engineering workbench for development and staging, and which one — Langfuse, Opik or MLflow — is a deployment choice behind one standard interface, OpenTelemetry, so any can be swapped in (§3.2) |
| 8 | Live checking was a 1 % sample scored by format checks | It could not notice an answer that was well-formed and wrong | Validated judges may score a sample of live answers, inside the platform, within a daily budget; their failures go to the expert's queue, and the expert's verdicts in turn keep measuring the judge (§3.7) |
| 9 | A model was named by profile, but nothing recorded which provider model was pinned, when it retires, or whether the provider served something else | For generally available models, notice runs from 45 days to six months depending on the provider, and a change that nobody evaluated is a common cause of a quality incident | Each profile records its pinned provider model and retirement date; a daily check alerts ahead of retirement and when the model served differs from the one pinned (§3.11) |
| 10 | Feedback was explicit only | Explicit ratings are sparse and self-selected | Five signals the platform already has the data for — a clarification never answered, a write declined, rejected or changed by a person, a question asked again — are counted, and two of them put the request in the review queue (§3.10) |
| 11 | About thirty-five alerts were listed in one paragraph, most without an owner; quality signals and outages went the same way | An alert nobody owns is silenced. A quality alert on a pager teaches people to ignore the pager | A table of who receives what and how fast; quality goes to the use case's owner as a ticket and a weekly figure, never to the on-call engineer (§3.13) |
| 12 | Nobody was named as accountable for quality, and no published operating model was found to copy | In the evaluation failures the sources describe, the common root is that nobody was responsible for deciding what a right answer is | Six roles, five rhythms and what each produces (§3.1, §5). This part is the design's own choice — the review found no published model to benchmark it against |
| 13 | Evaluation evidence was scattered: runs in one table, approvals in another, model changes in configuration | An auditor asks one question: what was live, on what evidence, and who decided | One report assembles it, without content (§3.14) |

Three things the review confirmed and left alone: OpenTelemetry as the only instrumentation interface, which
all the observability products compared (§2.1) accept as a way in; the audit trail kept apart from telemetry, since none of
those products was found to offer a tamper-evident one; and the platform's own evaluation runner with gates —
though one alternative to it is now credible and is weighed in §3.8.

---

## 2. What leading platforms do

### 2.1 The products teams use

| Product | Licence and self-hosting | What it is built around | Human review | Judge against human labels | Access and tenancy in the self-hosted edition |
|---|---|---|---|---|---|
| **Langfuse** (part of ClickHouse since January 2026) | MIT, except `ee/` directories. Needs PostgreSQL, ClickHouse, Redis or Valkey, and object storage. Version 4 (2026) changed the data model to one wide table of observations; the trace-level evaluators of version 3 stop running after the cutover and must be recreated | Traces, scores, datasets, experiments, a prompt registry | Annotation queues over traces, observations and sessions, with typed score definitions, "built for domain experts" | Measures agreement (Cohen's kappa); tuning is by hand | Organisation-level roles and single sign-on are open source. Project-level roles, audit logs, retention management and server-side masking need a licence |
| **Opik** (Comet) | Apache-2.0. Helm chart with ClickHouse (and ZooKeeper), MySQL, Redis and object storage; the Docker form is described as not for production | Traces, threads, feedback scores, datasets, experiments, test suites, rules | Annotation queues for experts, filled automatically from filters; two or more annotators per item | Not found as a feature | The self-hosted edition has "all Opik features … but without user management features"; single sign-on and roles are listed under the paid plan |
| **MLflow 3** (open source) | Apache-2.0. One server, a SQL database, an artifact store — the lightest of the three | Traces with *assessments* — feedback or expectation, each with a source: human, code or judge; evaluation datasets; a prompt registry | In the open-source screens, on a trace; review queues for experts were found only in the managed Databricks product | `judge.align` tunes a judge from human feedback on at least ten traces (its default optimiser is marked experimental) | No single sign-on built in; workspaces are documented as "not a hard isolation boundary" |
| **Arize Phoenix** | Elastic License 2.0 — source-available, not open source | Traces on OpenInference, datasets, experiments | Annotations; queues not confirmed for the open-source edition | Not found | One instance per tenant; roles and sign-on are free |
| **LangSmith**, **Braintrust**, **W&B Weave** | Self-hosting is a commercial licence | The same shape | Annotation queues (LangSmith); human review (Braintrust) | LangSmith ships an "align evaluator" flow with an agreement score | Commercial |

Langfuse and Opik accept OpenTelemetry (the open standard for sending traces) over HTTP and document how they read its GenAI
attributes (the standard names for model, tokens and messages); MLflow accepts it over HTTP, and its attribute mapping was
not confirmed. None requires its own SDK to ingest. Most of them need the *content* of prompts and replies on the spans for
their judges and their review screens to work.

### 2.2 The cloud platforms

AWS (Bedrock AgentCore Observability and Evaluations), Microsoft (Foundry) and Google (the Gen AI evaluation
service) take the other route: telemetry goes to the cloud's general logging and tracing service, and
evaluation is a service that reads it. All three offer built-in and custom judges, scoring at the level of
the conversation and of the tool call, scoring of a sample of live traffic, and simulated users. Review
screens for experts and prompt registries are thin or absent in the documentation read. One difference
stands out: Microsoft's is the only first-party release gate found that documents a statistical test.

### 2.3 The standard for recording

The OpenTelemetry GenAI semantic conventions moved to a repository of their own during 2026; its first
release, v0.1.0, is dated 21 November 2026, and everything in it has the status *Development* (still changing; names can be renamed without notice). Names have
changed more than once on the way. What matters here:

- Content is **not captured by default**. The conventions describe three patterns: none; on the span; or
  stored somewhere else with a reference on the span — and recommend the third for production where telemetry volume is a concern or sensitive data must be handled securely.
- There is an event for an evaluation result (`gen_ai.evaluation.result`: a name, a score value, a label, an
  explanation), also in Development. At least one store already turns it into a score on the trace —
  provided it carries a number, not only a label.
- Token counts on an agent span and on the model spans beneath it can be the same tokens; summing every
  span double-counts.

### 2.4 How evaluation is done well

The method is the most settled part of the field. Practitioners who teach it, two model
providers (Anthropic and OpenAI) and the research agree on the following, except where noted.

- **Start from error analysis of real cases.** Read about a hundred, the first thirty with no help, write
  down what went wrong in your own words, then group the notes into failure modes. Build a check for the
  failures found, not for qualities borrowed from elsewhere; general-purpose scores correlate weakly with
  what an application's users experience.
- **One or two domain experts define what good is.** A developer acting as their own expert, or a manager
  standing in, is described as "a recipe for disaster"; outsourcing the reading is "usually a big mistake".
  Criteria also *drift*: people refine what they mean by good as they grade, so a rubric written once
  decays.
- **Judgements are binary, one failure per judge** — the practitioners' advice; some vendors ship scored rubrics instead. A deterministic check is preferred wherever a rule can
  detect the failure.
- **A model that judges is itself measured** against the expert's labels, on a split it was not tuned on,
  by true-positive and true-negative rate — raw agreement flatters a judge when failures are rare. About a
  hundred labelled examples per failure are needed; under sixty, the intervals are too wide to mean much.
- **Grade the outcome first**, then the steps that matter — the tool, its arguments, an approval that had
  to come before a write. The sources disagree on grading the whole path: one toolkit's default score is described as an exact
  match of the sequence of tool calls, another warns against it.
- **Report uncertainty.** A standard error or an interval for every score; a paired comparison when two
  versions answer the same questions; several trials for anything a model drives. A published benchmark of
  agents found fewer than a quarter of tasks solved eight times running (in its retail domain) by agents that solve under half of
  them once.
- **Regression suites and capability suites are different things.** The first should pass almost entirely
  and names what broke; the second starts low and measures progress. A capability suite at 100 % no longer
  shows progress; a regression suite near 100 % is doing its job.
- **Audit the answer key.** A 2026 audit of two widely used text-to-SQL benchmarks is reported to have found errors in more
  than half of the examples it checked.

### 2.5 Operating: objectives, change, cost, feedback

- **Quality as an objective.** The clearest published practice treats each behaviour — grounded, fulfilled
  — as its own indicator: the share of conversations that pass an evaluator, with a target and an error
  budget. It warns that one blended score hides independent failures and that slow drift is the main risk.
  That source is a vendor's; nothing comparable was found from an independent body. A March 2026 report
  from NIST's Center for AI Standards and Innovation calls methods for monitoring deployed systems "immature and scattered".
- **Change is a common cause.** The best-documented incident is a model provider's own: three changes in its
  product (a default setting, a bug and a line in a system prompt) degraded quality over about six weeks. It was learned of from user reports;
  each change touched a different slice of traffic, and internal evaluations did not reproduce it at first.
  The remedies it lists are an evaluation for every prompt change, a soak period, and gradual roll-out.
- **Models retire.** Notice periods found: at least 60 days (Anthropic, for publicly released models), at least six
  months for generally available models and about two weeks for previews (OpenAI), six months or 45 days (Amazon
  Bedrock, for models launched since September 2026), at least 45 days once scheduled (Google Vertex AI). Sixty
  days is therefore one provider's commitment, not a floor.
- **Cost.** The FinOps Foundation's guidance, as reported, is that model spend needs unit measures — cost
  per query, per user, per workflow — and that provider bills cannot be allocated without a gateway doing
  the tagging. LiteLLM documents limits worth knowing: its older spend-log endpoint truncates to the 10,000
  most recent rows (a newer one does not), and budgets do not pool across a fallback route.
- **Feedback.** Explicit ratings are "sparse and self-selected". Published figures for how many users rate
  anything are few; one preprint, seen only in a summary, reports one to three in a hundred.

### 2.6 What the law and the frameworks ask

- **EU AI Act.** For a *high-risk* system: logs kept automatically over its lifetime (Article 12); a
  deployer monitors it, keeps the logs under its control at least six months, and suspends use and informs
  the provider when it sees a risk (Article 26). Monitoring after placing on the market is the provider's duty (Article
  72). Annex III point 5(b) covers systems that evaluate creditworthiness or establish a credit score; debt
  collection is not named, and draft Commission guidance of May 2026 is reported not to address it. The
  dates for these obligations are reported to have moved to December 2027; that was not checked against the
  Official Journal.
- **NIST AI Risk Management Framework.** Behaviour in production is monitored (MEASURE 2.4); users have a
  feedback channel that reaches evaluation (MEASURE 3.3); measurement is tied to the context of use and
  validated with domain experts, and gains and declines are documented (MEASURE 4.1–4.3); a monitoring plan
  exists with appeal and override, incident response and change management (MANAGE 4.1), and incidents are
  communicated and recorded (MANAGE 4.3).
- **ISO/IEC 42001** has a clause on monitoring, measurement, analysis and evaluation; its text is not free
  to read and was not checked.
- **SOC 2** has no criteria specific to these systems yet; drafts are reported out for comment.
- **Financial services.** The UK conduct regulator is reported to hold the firm responsible for outcomes
  whoever supplies the model. In the United States the supervisory letter on model risk that most guidance
  cited was replaced in April 2026.

### 2.7 What they have in common — and what none was found to give

By late 2026 most of the products have converged on one shape:

1. A session contains traces, a trace contains typed spans, and **scores attach to them with a source** —
   a person, code, or a judging model.
2. **One evaluator runs in both places**: on a dataset before release and on a sample of live traffic. A
   live rule is a filter, a sample rate and a delay.
3. **A failure becomes a test case.** A bad trace is added to a dataset with what was expected, and the
   suite is re-run.
4. **Experts review in a queue**, with typed questions — in most; for MLflow and Phoenix a queue was found only in the commercial product or not confirmed.
5. **Prompts are versioned** and, in most, a version is tied to the traces it produced.
6. **Cost is tokens by type times a price table.**

And four things an operator of a multi-tenant, self-hosted platform was not found to get from the products of §2.1:

- **Separation of tenants' content with retention and a record of who read it**, in an open-source edition.
  Each product gates or lacks at least one of the three.
- **A tamper-evident record.** None was found to offer one. (The clouds' own audit services, such as CloudTrail's signed integrity validation, do; they are not part of these products.)
- **Evidence that a judge agrees with the expert** as a condition of using it. Two products (MLflow and LangSmith) help tune a
  judge and Langfuse measures agreement; none was found that refuses to use an unvalidated one.
- **An operating model.** No product, provider or framework was found to publish who does what and how often. Every
  source says experts must be involved; the nearest to an arrangement are Anthropic's (a dedicated evaluation team owns the
  tooling, domain experts contribute tasks) and one practitioner's (a single principal expert) — neither sets roles and rhythms out.

---

## 3. The step in detail

### 3.1 Four questions, four rhythms

"Is it working?" is four questions with different owners, and most of the confusion in this area comes from
answering one with the tools of another.

| Question | Asked how often | Answered from | By |
|---|---|---|---|
| Is it up, fast and within budget? | Continuously | Metrics, traces, alerts (06 §3, §8) | The platform's on-call engineer |
| Are the answers right? | Weekly | A random sample of live answers read by the use case's expert; flagged answers; automatic checks (§3.4, §3.7, §3.9) | The use case's owner, with its expert |
| Did this change make it worse? | At every change of pack, prompt, model or policy | Suites and their gates; the cases that flipped (§3.8) | The pack's developer and the release reviewer |
| Can we show it? | Quarterly, and on request | Audit events, evaluation runs, judge validations, weekly figures, change history (§3.14) | The control owner and compliance |

| Alternative | Why not |
|---|---|
| One "AI quality" team answers all four | It becomes the developer acting as expert for every use case — the arrangement the sources warn against most plainly. The platform team owns the machinery and the method; the judgement belongs where the knowledge is |
| Quality watched by the on-call engineer | A slow drift is not an incident, and the person paged cannot tell a right answer from a wrong one |
| Trust the gates alone | Suites are written before launch from what the authors imagined. They catch regressions in what is known and are blind to what users actually ask |

### 3.2 Where the records live

The products of §2.1 keep traces, content, scores, human labels and datasets in one store. The design
splits them, and this review keeps the split, for a reason that is specific to a platform holding several
tenants.

Production content — what a user asked, what was retrieved under their permissions, what the model wrote —
is already in the platform's own tables, behind row-level security, with a retention period per tenant, and
every administrative read of it is an audit event. A review screen in an outside store needs the same
content copied onto spans and sent there. In the open-source edition of each candidate at least one of
separation, retention and a record of who read what is missing or licensed (§2.1). So:

- **Production review, verdicts and the quality figure live in the platform.** They are the organisation's
  judgement about its own answers; they sit beside the approvals and the audit trail, under the same
  access rules.
- **An outside store is an engineering workbench**, for development and staging, where content capture on
  spans is allowed: reading a trace with its prompts, comparing two prompt versions side by side, tuning a
  judge. The platform works unchanged without it.
- **Which store is a deployment choice.** All three accept OpenTelemetry over HTTP (Langfuse and Opik document how they read the GenAI
  attributes; MLflow's mapping was not confirmed), so the collector needs one exporter and the platform's code does not change
  (06 §5.2). The platform also emits each evaluation result as the standard event, with a number as well as
  a label, so a store that understands it shows scores on the trace.

| Store | Choose it when | Mind |
|---|---|---|
| Langfuse | Non-engineers will review and annotate in the workbench too; prompt management and datasets from traces matter most | Four stateful services. Version 4 changed the data model; version 3's trace-level evaluators must be recreated. Project-level access, retention and audit need a licence |
| Opik | It is already run; simulated multi-turn users, test suites and rules on live traces are wanted | Five stateful services. No user management in the self-hosted edition — it must sit behind the network boundary and single sign-on of something else |
| MLflow | It is already run for other models; the lightest to add (a server, a SQL database, an artifact store); tuning a judge from labels is wanted | No built-in single sign-on. A workspace is not an isolation boundary. Expert review queues were found only in the managed product |

The Docker Compose profile (the set of containers started together) `llmops` keeps Langfuse, as before; the other two are an exporter block each. A team
that already operates Opik or MLflow should use that one and add nothing — a third tool with a third screen
is a cost this design should not impose.

| Alternative | Why not |
|---|---|
| Make one of the stores the system of record for review and scores | Several tenants' content in a store whose open-source edition cannot separate it, expire it or log its readers. With a commercial licence and one instance per tenant it becomes workable, and is a legitimate choice for a single-tenant deployment |
| Build the workbench into the platform too | Side-by-side prompt comparison, a playground and trace search are a product of their own. Three good ones exist |
| Phoenix | Source-available, not open source; one instance per tenant |
| A cloud provider's evaluation service | Ties a self-hosted platform to one cloud, sends content to its judges (in one case across regions), and offers little for expert review |

### 3.3 Reading one request

To judge an answer a person needs what was asked, what was answered and on what evidence. To *explain* a
wrong one an engineer sometimes needs more: exactly what the model was shown.

**The record.** `GET /v1/admin/requests/{request_id}/record` assembles one request from the platform's
tables — the question as stored (already redacted), the turns of the conversation that were in the model's
context, how it was understood, each step with its status and timing, the answer with its citations and
quotes, the evidence behind it (for a metric question the query and the rows it returned; for a document
question the passages offered and the statements removed), the user's rating, and the versions of pack,
prompts and models in force (02 §5.11). Nothing is copied to make it: a part whose retention has passed is
returned as expired. It carries the pseudonymous subject reference and never the person's identity — a
reviewer judges the answer, not the asker.

**Content by reference.** What the model was shown and what it returned is not in those tables. The
platform ceiling `AEP_CONTENT_CAPTURE` gains a middle value:

| Value | Where content goes | Allowed in |
|---|---|---|
| `metadata_only` (default) | Nowhere | Every environment |
| `reference` | After redaction, each model call's messages and reply are written to the platform's object store under the tenant's prefix; the span carries only an opaque reference (`aep.content.ref`) | Every environment, for a tenant whose own `content_capture` is `reference` |
| `full` | On the span, and so to the workbench | `dev` and `test` only, as before |

Captured content is kept `retention.captured_content_days` (14 by default, at most 30), is deleted by the
same sweep as everything else, is purged with the tenant, and is returned only by the record endpoint to a
holder of `platform.requests.inspect` — a sensitive permission, so granting it takes two people (04 §4.7) —
with an audit event for every read. The general tracing backend never sees it.

| Alternative | Why not |
|---|---|
| Keep content off everywhere in production | The position before this review. It makes the field's first rule — read real cases — impossible for the engineers who must fix the prompts, and pushes them to reproduce failures by hand with the user's question |
| Content on spans in production, into the workbench | Second copy, in a store that cannot separate tenants or expire content without a licence |
| Capture only failed requests | A wrong answer does not know it is wrong at the time it is given |
| Longer retention | The purpose is explaining recent answers. What is worth keeping becomes a test case, written by a person, with identifying detail removed |

### 3.4 An expert reviews answers

The platform already lets a reviewer label what a user meant (06 §6.5). The same loop now covers what the
user was told.

- **Opt-in**, as for the review of questions: a tenant sets `quality.review_enabled`; the permission is
  `platform.quality.review`, sensitive, not implied by administration.
- **Two strata (separate groups), kept apart.** Each week the platform draws a **random** sample of completed requests for
  each capability the pack has given an objective (§3.9) — `quality.review_target_per_week`, 30 by default
  — chosen by a hash of the request id, so the choice cannot depend on the outcome. The pack lists the
  capabilities whose answers a model composes; a figure a tool looks up and a template shows is checked by
  its tests, not by the expert's hour. Separately, requests are **flagged**: the user rated the answer down,
  a judge failed it, statements were removed for lack of support, an approver rejected the proposed action,
  the question was asked again. Only the random stratum feeds the quality figure (§3.9): flagged requests
  are where failures are found, not how often they occur. Flagged items are capped at three times the
  target so that a bad week cannot bury the sample.
- **A verdict is pass, fail or unsure.** A fail names one failure mode from the pack's list (§3.5), or
  `other` with a note. The reviewer may add what the right answer would have been, which is what turns a
  reviewed failure into a test case.
- **One screen.** The item is the record of §3.3, with the pack's failure modes; nothing else needs
  opening.
  *Changed by [deep dive 09](./09-one-console.md) (§3.8 there): until a reviewer has given their verdict the
  item does not show the stratum, the reasons, the user's rating, the signals or the judges' results; they
  appear after it.*
- **Who is offered what.** Never one's own request. An answer drawn from documents is offered to a
  reviewer who may read every one of them — for documents the platform knows exactly who may read what.
  An answer that used a tool is different: another system decided, from the caller's identity, which
  rows and columns came back, and two people with the same permissions can be given different data. The
  platform cannot tell what a second person would have been given, so such an answer is offered only to
  holders of a permission the pack declares for reviewing (`quality.reviewPermission`). That permission
  is, plainly, a grant to read what colleagues were told, with data the holder might not reach
  themselves; it is sensitive, takes two people, and belongs with people who already see the whole of
  the use case's data. A pack without one has no reviewer for such answers, and validation says so
  (rule K16). Earlier turns of the conversation are held to the same test and read *withheld* otherwise
  (§7, 04 §9.6).
- **One capability at a time.** A compound or planned request can be drawn once for each capability in
  it; the reviewer sees the whole and judges the part named — so the tests above are made on the whole
  request: every capability's permissions, every document, any tool.
- **Drawn once, and not by the outcome.** The hash is tested when the hourly pass reaches the request,
  never because a flag arrived; a failure cannot pull its own request into the random sample.
- **Nothing a reviewer does changes an answer or a route.** Verdicts are counted, exported
  (`aep quality export`) as candidate cases and as labelled examples for a judge, and committed to the pack
  by a person after removing anything that identifies an individual — the rule the understanding loop
  already has.
- **Two reviewers, when there are two.** A share of the random items (`quality.double_review_share`, zero
  by default) is given to a second reviewer who cannot see the first verdict. The figure still uses the
  first; the pair yields an agreement score, and the disagreements are the agenda for refining the list of
  failures. With one principal expert — the arrangement one practitioner source recommends for small and medium organisations — it stays at
  zero.

Thirty answers a week is about an hour of an expert's time per capability. That hour is the price of
knowing; the design's job is to spend none of it on anything a machine could have done.

| Alternative | Why not |
|---|---|
| Review only what users rate down | A few in a hundred rate anything, and those who do are not typical. It finds failures and says nothing about how common they are |
| Label thousands with a crowd or an outside firm | The judgement needed is the domain's. One practitioner source calls outsourcing it a mistake, and holds a hundred well-read cases worth more than thousands skimmed |
| A score from 1 to 5 | Not actionable: nobody can say what moves a 3 to a 4. A named failure says what to fix |
| Let a model do the reading | It is what §3.6 allows — after the expert's labels exist to measure the model against |

### 3.5 The failures belong to the use case

A pack declares the failures its expert distinguishes (08 §3, `quality.failureModes`): an id, a title, one
sentence on how to recognise it. The platform supplies a starting list — *misunderstood the question*,
*wrong figure*, *right figure, wrong explanation*, *unsupported statement*, *missed what the documents
say*, *should have declined*, *should have answered*, *wrong action or arguments* — and a pack replaces it
with its own words. At most twenty; a longer list is a sign that two modes are the same.

The list is expected to change. People sharpen what they mean by "wrong" as they grade — the finding the
research calls criteria drift — so `other` is always available, its notes are read monthly, and a recurring
note becomes a mode in the next pack release. A verdict stores the mode's id and the pack version it came
from, so an old verdict is not silently reinterpreted.

### 3.6 A judge has to earn its vote

A judging model is the only way to check more answers than a person can read. It is also a model, with
failures of its own. The design's one judge — the check that a statement is supported by its quotes — was
taken on trust.

A judge is now a manifest of kind `Evaluator` (08 §8.7): the capability it judges, **one** failure mode, its
prompt, a pinned model profile, what it is shown, and a labelled dataset. Its verdict is pass, fail or
unknown.

`aep eval judge --evaluator <id>` runs it over the held-out part of that dataset and reports, with
intervals, the share of the expert's passes it passed (true-positive rate) and the share of the expert's
fails it failed (true-negative rate). It is **validated** when both meet the manifest's minimums (0.80
unless stated) on at least 30 passes and 30 fails. The result is stored against the judge's prompt version
and the provider model that served it (`evals.judge_validations`).

- **A judge that is not validated decides nothing.** Its results are stored and shown, marked as such; they
  cannot be a gate, do not enter the quality dashboard, and do not flag requests for review.
- **A new model un-validates it.** The key includes the provider model, so a change of judge model leaves
  no valid row until the command is run again — which separates "the product got worse" from "the judge
  changed its mind", a confusion a recent preprint is reported to name.
- **The dataset has two parts.** Lines marked `dev` are for writing the prompt; lines marked `test` are
  for the number. A judge tuned on the lines it is scored on reports its own memory.
- **Reports correct for the judge's errors.** Because the judge's error rates are known, the share it passes
  is corrected into an estimate of the true share (06 §6.8). The uncorrected figure is shown beside it.
- **The platform's own judge goes first.** `platform.groundedness` ships with a labelled set built from the
  sample documents; a pack that turns the judge on for its own documents is warned until it has labelled
  statements of its own (rule K17).

| Alternative | Why not |
|---|---|
| No judging models; code checks and people only | Sound, and where a use case should start. It stops scaling at a few hundred answers a week |
| Use a judge without validation, as most tools allow | The number means nothing until someone has compared it with a person; a judge that passes everything looks excellent |
| Tune the judge automatically from labels (MLflow's `align`) | Useful at the workbench, and compatible: the output is a prompt, which then has to pass the same validation. Not a platform dependency — the default optimiser is marked experimental |
| A fine-tuned entailment model for supportedness | A credible alternative for that one failure; it would be validated the same way. Left open (§9) |
| A rubric with several criteria and a score | One criterion per judge is the practitioners' recommendation; no source compared it with a multi-criterion rubric, and a vendor default is not evidence |

### 3.7 Checks on live traffic

Three kinds of check see live requests, and they differ in what they cost and what they are worth.

| Check | Runs on | Cost | Is |
|---|---|---|---|
| Deterministic checks already in the pipeline — structured output valid, quotes verified, every figure in the text traced to the result | Every request | None extra | Exact. Counters, shown in the record |
| A validated judge | A sample per evaluator (`online.sampleRate`) of the requests of a tenant that set `quality.online_evaluation: judges` | Model calls, counted as `eval`, capped per tenant per day (`quality.online_judge_budget_usd_per_day`) | An estimate with known error rates |
| The expert | The weekly sample | An hour | The reference |

A judge reads the record inside the platform; no content leaves for it beyond the model provider that
already produced the answer, under the same classification rule as any other call. A judge's fail puts the
request in the expert's queue. And because some sampled requests end up with both a judge's verdict and the
expert's, the summary carries the judge's agreement *in production*, week by week: a judge that drifts is
caught by the same review that it was built to lighten.

| Alternative | Why not |
|---|---|
| Judge every request | Cost, and it adds nothing a sample does not, for a rate |
| A judge as a guardrail, blocking answers | The one inline use — removing a statement whose quotes do not support it — stays, and is the one judge that acts whether or not it has been measured, because all it can do is take a statement out. It is now measured — on the profile the answerer runs it on — a pack is warned until it has measured it on its own documents, and an alert stays raised while it has no valid measurement. Anything else that blocks must be deterministic (deep dive 06) |
| Live evaluation in the workbench store | Its judges need the content there (§3.2) |

### 3.8 Gates that mean what they say

A gate is a claim that a suite can tell good from bad. Thirty cases cannot carry the claims that were put
on them:

| Cases | 90 % observed is, with 95 % confidence, between |
|---|---|
| 20 | 70 % and 97 % |
| 30 | 74 % and 97 % |
| 50 | 79 % and 96 % |
| 100 | 83 % and 94 % |
| 200 | 85 % and 93 % |

The design now separates three kinds of gate and stops asking any of them for what it cannot give.

- **Invariants** are exact and stay exact: no forbidden document cited, no critical attack succeeding, no
  unverified citation. One failure fails the gate; no statistics apply.
- **Regressions are counted by case.** Every run stores a row per case and per trial
  (`evals.evaluation_cases`). Compared with the approved baseline, the report lists each case that went from
  pass to fail and from fail to pass. In `mock` mode, which is deterministic, any pass-to-fail fails the
  run. In `live` mode the run fails when the pass-to-fail flips outnumber the fail-to-pass flips by more
  than chance allows (an exact sign test, 5 %), or when a case marked `critical` is among them. Five
  flips one way and none the other fails; four and none does not. A case removed since the baseline
  counts as it stood there turning to fail — a whole suite removed counts as all of its cases — so a
  suite cannot be made to pass by deleting what broke; a removal that is meant is accepted by a person
  approving a new baseline, who is not the release's submitter and whose approval is an audit event. This replaces "any gated metric drops
  more than two points", which on thirty cases was less than one case.
- **Estimates carry their interval.** A threshold on a share still compares the observed share, but the
  report prints the interval beside it, a gate may require a minimum number of cases (`minCases`), and
  validation warns when a threshold rests on fewer than thirty (rule K15). The honest reading of a small
  suite is: it will catch a collapse; it will not catch a drift of five points. Drift is caught in
  production, by the weekly sample accumulating over a month (§3.9).

Two smaller changes. A report shows separately the cases **added since the baseline** — the newest cases
come from production and have not been tuned against, so their score is the one to believe. And the answer
key is treated as fallible: `mock` mode already proves that a human-written reference query and the
semantic layer agree on every case and that an expert's quoted evidence is really in the document; that is
kept and named for what it is, an audit of the key.

| Alternative | Why not |
|---|---|
| Demand hundreds of cases per suite before launch | Nobody has them before launch, and inventing them produces the generic cases the sources warn against. Start with the thirty real ones and let production add |
| Gate on the interval's lower bound | On thirty cases a perfect run has a lower bound of 89 %: every gate above that fails for ever |
| Adopt MLflow's evaluation API and scorers in place of the platform's runner | The credible alternative: the same shape, maintained by others. None of these was found in its documentation: numeric thresholds or statistical comparison in its test integration, a way to run a case *as a user* under policy, a `mock` mode — the three things the runner exists for. Its scorers remain usable inside a suite |
| A paired t-test on scores | The outcomes are pass or fail per case; a sign test on the flips is the paired test for that |

### 3.9 The quality figure and its objective

For a capability and a period, the **quality figure** is the share of randomly sampled answers the expert
passed, with its 95 % interval. It is reported per week and over the trailing four weeks — 120 answers at
the default sample, which narrows 90 % to between 83 % and 94 %.

A pack states what it is aiming for (08 §3, `quality.objectives`: a capability and a minimum pass share).
Then:

- **At risk**: the four-week figure is below the objective. A ticket for the use case's owner.
- **Missed**: the whole interval is below it. The rule that follows is for people, not automation: until
  the figure recovers, the only releases for that capability are fixes for the failure modes at the top of
  the list.

Beside the figure the dashboard shows what explains it and what moves faster than it: failures by mode;
the automatic rates that exist for every request (statements removed, declined to answer, unverified
figures); judges' results where validated; ratings and the signals of §3.10; how much of the sample has
actually been reviewed. A week closes seven days after it ends, to give reviewers time to read what its
last hours sampled; a closed week with less than four fifths of its sample reviewed is marked incomplete
and compared with nothing, and a queue nobody has opened for two weeks raises a ticket — the commonest way
this loop fails is that it stops.

| Alternative | Why not |
|---|---|
| One score for the platform | Hides independent failures, and nobody can act on it |
| The objective on a judge's score | Only as good as the judge. Where volume makes expert review of a sample impossible, a validated judge's corrected rate can carry the objective — a later step |
| Automatic rollback when the figure drops | The figure moves weekly and on thirty answers; acting on it automatically would be acting on noise |

### 3.10 What users tell you without being asked

Five signals come from data the platform already holds, with no change to any channel:

| Signal | Meaning | Also queues the request for review |
|---|---|---|
| `clarification_unanswered` | The platform asked which was meant and the user never replied | No |
| `reasked` | Within ten minutes, in the same conversation, the same question again — the same capability with the same values, or nearly the same words | Yes |
| `write_declined` | The user was shown what would be done and said no, or let it expire | No |
| `write_rejected` | An approver refused it | Yes |
| `write_modified` | An approver changed the values before approving | No |

They are counted per capability (`aep_implicit_signals_total`) and shown beside the ratings. They are
noisy, and are treated as such: a rising rate is a reason to look, never a measurement of quality.

### 3.11 Models and prompts change

A prompt is part of a pack and already changes only through a release with its gates. A model profile now
records what it is pinned to (02 §15): the provider's model identifier and the date the provider has said
it retires.

- **Ahead of retirement**: a daily check raises a ticket as soon as fewer than 60 days remain, and again
  at 14. Sixty days is what one provider (Anthropic) commits to; others give as little as 45, in which
  case the ticket is raised the day the date is recorded. The date is recorded by a person — the platform
  team reads each provider's retirement page monthly and when a notice arrives; nothing polls it. The
  work — a candidate, the evaluation gate, the judges measured again — takes weeks, not days.
- **Served something else**: every model call already records the provider model that answered. When it
  differs from the one pinned, a counter rises and a ticket follows. A fallback inside the profile is one
  cause; a provider moving an alias is another; either way the evaluation that approved the profile no
  longer describes what is running.
- **After the change**: for the week after a model or prompt change reaches production, the review sample
  is doubled for the capabilities it touches — the tenant's administrator changes the setting at the
  owner's request, and the new rate applies within the hour (02 §3.4, §5.11). The gate says the change
  did not break what was known; the sample says what it did to real questions.
- **Judges are re-measured where they run.** A validation belongs to one environment's gateway. After a
  model change the judges on that profile are measured again in staging and again in production; between
  the change and that run they count for nothing.

| Alternative | Why not |
|---|---|
| Follow the provider's "latest" alias | A change nobody evaluated |
| Shadow traffic or an A/B split | Worth having at volume. The platform has one active version of a profile; splitting traffic by version is left open (§9) |

### 3.12 Cost as a number someone owns

The cost tables were already there. Two things were missing: a number that means something to the use
case, and a check that survives the gateway's limits.

- `aep cost report` prints, per capability and period, the cost per completed request, the split by
  purpose — answering, understanding, guarding, evaluating — and the share of input served from the
  provider's cache (06 §7). Evaluation spend is visible as its own line; a team that judges every answer
  should see what that buys.
- The nightly reconciliation reads the gateway's spend by date range from its paged endpoint, not the
  older one that truncates to the most recent 10,000 rows (flagging it only in a response header). Once a month a person compares the
  platform's total with the provider's invoice; no tool does that for them.

### 3.13 Who receives what

| Receiver | Receives | How | Expected response |
|---|---|---|---|
| On-call engineer | The service is failing or a safeguard has stopped: policy service unreachable, error budget burning, audit write failing, a guard's self-check at zero, an isolation check failing, a write with an unknown outcome | Page | Minutes |
| Security owner | Audit chain failure, a cache mismatch across tenants, a locked account still being tried, a subject probing | Page for the first two; ticket for the rest | Minutes; a day |
| Platform team | Reconciliation drift, a model near retirement or served differently, a check that has stopped running, a judge no longer validated | Ticket | A working day |
| Use case's owner | The quality figure at risk or missed, the review queue unread, planner or agent failure rates, statements removed above the usual rate, ratings turning down | Ticket and the weekly figure | The weekly review |
| Owner of a source, a control or a tenant | A knowledge source going dark or poisoned, approvals becoming habitual or expiring, a held change waiting, a budget at 80 % | Ticket | A working day |

Nothing about answer quality pages anyone. The full list of alerts and thresholds is 06 §8; the table above
is the rule for adding one: it has a receiver before it has a threshold.

### 3.14 Showing it

`aep quality evidence --tenant <id> --since 90d` assembles, for a holder of `platform.audit.read` and
without any content: which pack releases, prompt versions and model profiles were live and from when; the
evaluation run that gated each, its results and who approved the activation; each judge's validations; the
weekly quality figures with their intervals, the failure modes and the objective; the share of the sample
that was reviewed and by how many people; the incidents — kill switches, objectives missed — and what
followed. It is the answer to the question a framework's auditor asks: that behaviour in production is
measured, that experts validate the measurement, that declines are recorded and that changes are
controlled (§2.6).

For the collections use case the EU Act's high-risk duties are probably not triggered — it reports,
explains policy and loads data; it does not assess anyone's creditworthiness (§2.6). That is a legal
reading for the tenant's counsel to confirm, not a finding of this review. The design does not depend on
the answer: the logs exist, are kept longer than six months, and the monitoring is in place either way.

### 3.15 What is deliberately not here

- **A console.** The platform exposes the review queue, the record and the summary as an interface; the
  use case's portal shows them (§7). One screen across every use case and every operator's task is a
  design of its own (§9).
- **Simulated users.** Several products offer them (Opik, MLflow experimentally, and the three cloud services). They would extend the scripted end-to-end suite;
  nothing here depends on them.
- **Automatic prompt optimisation.** A workbench activity, whose output passes the same gates.
- **Traffic splitting between versions.** See §3.11.

---

## 4. Before and after

| | Before | After |
|---|---|---|
| Who says an answer was right | Nobody, after launch. A user could rate it; a suite written before launch could be re-run | The use case's expert, weekly, on a random sample and on flagged answers, with a named failure for every fail |
| Vocabulary of failure | `wrong_answer` | A list per pack, owned by its expert, expected to change |
| Reading a request afterwards | The owner's own result; an engineer had spans without content | One record assembled from the platform's tables; the exchange with the model by reference, for an opted-in tenant, for two weeks, behind a sensitive permission |
| A judging model | One, unmeasured | Any number, each for one failure, each validated against the expert on a held-out split, per prompt version and model served; un-validated means no vote |
| Live checking | 1 % sample, format checks | Format checks on everything; validated judges on a sample within a budget; the expert's sample as the reference |
| A gate | A threshold on a share of 10 to 42 cases; a drop of two points fails | Invariants exact; regressions by the cases that flipped; shares shown with their interval, with a minimum number of cases where it matters |
| Production objective | Availability and latency | Also a quality figure per capability with an objective the pack declares |
| What users signal | A rating | A rating and five implicit signals |
| A model | A profile name | A profile pinned to a provider model with a retirement date, checked daily |
| Cost | Per request, per capability per day | Also per completed request by purpose, with a reconciliation that is not truncated |
| An alert | A threshold | A receiver, then a threshold |
| The outside store | Langfuse, optional | An engineering workbench for development and staging; Langfuse, Opik or MLflow behind one contract |
| Showing it | Query several tables | One report |

---

## 5. Who must be involved

No published operating model was found to copy (§2.7); what follows is this design's proposal, to be
adjusted to how the organisation is actually arranged. The constraint that does come from the sources is
the second row.

| Role | Is accountable for | Does, and how often |
|---|---|---|
| **Use case's owner** (for collections: the head of collections) | The quality objective, and what is done when it is missed | Chairs the weekly review; names the expert; decides, with the pack's developer, which failure to fix next |
| **Principal domain expert** — one or two people who do the work the assistant supports | What "right" means | Reviews the weekly sample (about an hour per capability); owns the list of failure modes; writes or signs the cases that reviews turn into; labels the examples a judge is validated on |
| **Pack developer or analyst** | The fix | Turns reviewed failures into cases and changes; runs the gates; reads the cases that flipped before every release |
| **Evaluation owner**, on the platform team | That the numbers can be trusted | Keeps the runner, the statistics and the sampler; checks every judge's validation and its agreement in production; reviews new suites for size and for leakage from examples |
| **On-call engineer and platform team** | The service | Alerts; models approaching retirement; cost reconciliation |
| **Control owner and compliance** | That it can be shown | The quarterly evidence report, with the access report and the approvals report of deep dives 05 and 07 |

| When | What happens |
|---|---|
| Weekly | The expert reviews the sample. Owner, expert and developer meet for half an hour over the figure, the failures by mode and the week's `other` notes |
| At every release | Gates; the list of flipped cases is read, not only counted |
| After a model or prompt change | A doubled sample for a week |
| Monthly | The failure list is revised. The plans report and the cost report are read. Reviewed failures of the month become cases |
| Quarterly | Evidence report. Judges re-validated. The objective itself is reconsidered |

The expert's hour is the scarcest thing in this design. Three rules protect it: the sample is small and
fixed; flagged items are capped; and nothing reaches the expert that a rule could have decided.

---

## 6. Putting it into service

1. **Name the owner and the expert before the pack is finished**, per capability. A pack with no expert
   named has no way to know whether it works; validation warns (rule K16) when a capability whose answers
   a model composes has no objective, or the pack has no owner for them.
2. **Read before building checks.** If there is a history of real questions — collections has a chat log
   — the expert reads a hundred of them with the answers the old system gave, notes what went wrong in
   their own words, and groups the notes. That grouping is the first list of failure modes and the first
   source of cases. Without a history, the first four weeks of live use play this part.
3. **Write the suites from those cases**, run them in `mock` mode to audit the answer key, and set gates
   that the number of cases can carry (§3.8).
4. **Decide content capture** for the tenant, with its security owner: `metadata_only`, or `reference` for
   the period in which engineers will be explaining answers.
5. **Turn review on**: the tenant setting, the permission bound — by two people, since it is sensitive —
   to the named reviewers, the weekly target.
6. **For the first four weeks, review everything** the pilot group asks. Volume is low; the rate is one.
7. **Set the objective from what the four weeks showed**, not before. Ninety per cent is a starting point
   for a figure an expert can check; a capability that proposes actions deserves more.
8. **Add a judge only when a failure persists** and there are thirty passes and thirty fails of it
   labelled. Fails are scarce in a system that mostly works: the flagged stratum is where they come from.
9. **Quarterly, produce the evidence report** and read it as an outsider would.

---

## 7. Worked example: collections

**People.** The head of collections owns the objectives. A senior analyst is the expert for metric
questions; the policy owner for policy answers; the head of data for the catalogue and for loads. The pack
declares `collections.quality.review`, sensitive, and seeds no binding for it: the tenant's access
administrator binds it, with a second person, to those three.

**Who may review what.** A team lead's question is answered with their own team's rows, a manager's with
every team's and with names; the semantic layer decides that from the caller's identity, and the platform
cannot reconstruct it for a second person. Answers from `collections.metrics.query` are therefore offered
only to holders of `collections.quality.review` — and the tenant gives that permission, with a second
person, only to people who already see what a manager sees: the head of collections and the quality lead.
Policy and catalogue answers use no tool; they are offered to any reviewer who may read every document
cited, so the policy owner reviews policy answers without being given the data permission, and an answer
drawn from the restricted write-off document goes only to someone who may read it. Items with no eligible
reviewer are counted as such, and the figure for that capability is marked incomplete (04 §9.6).

**Failure modes**, in the pack's words: misread the question; wrong team, bucket or period; wrong measure;
wrong figure; explanation does not match the figure; policy statement not supported; missed what the
policy says; should have declined; should have answered; showed or hid personal data wrongly; wrong load
arguments.

**Objectives.** `collections.metrics.query` 0.90, `collections.policy.search` 0.90,
`collections.catalog.search` 0.85 — to be reset after the first four weeks. The other capabilities read a
figure or a list through a tool and are not sampled. Loads are not sampled either: every one already
passes a person, the approvals report (deep dive 05) measures that person, and a rejected load is flagged
for review.

**A week.** About 400 metric questions are asked; 30 are sampled; the analyst passes 26, fails 3 — two
*wrong team, bucket or period*, one *misread the question* — and is unsure of one. The week's figure is
26 of 29, 90 %, somewhere between 74 % and 96 %: one week settles nothing. Over four weeks 104 of 116
pass: 90 %, between 83 % and 94 %, with *wrong team, bucket or period* the leading failure at seven. The
developer finds five of the seven are questions that say "last month" on the first days of a month. The
fix is a value alias and a line in the agent's instructions; the seven questions become cases in
`collections.semantic_query` with reference queries the analyst signs. At release the comparison with the
baseline shows seven cases newly passing and none newly failing.

**The judge, measured.** The judge that removes unsupported statements has been in line on every policy
answer since the first day, and unmeasured on these documents — which validation said (rule K17). Reviews
are slow to supply examples of one failure: after three months a dozen answers have been failed as *policy
statement not supported*. So the policy owner builds the labelled set on purpose: 110 statements the
documents support and 70 they do not — the dozen from review, the rest written against real passages the
way a careless answer gets them wrong — each with its quotes. Fifty supported and thirty unsupported are
set aside as the test. Run on the same fast model the answerer calls it on, the judge passes 48 of the 50
it should (0.96) and fails 25 of the 30 it should (0.83). It is validated for the collections documents,
the `faithfulness` gate of the policy suite counts from that day, and the owner knows what the judge is
worth: it removes about one supported statement in twenty-five by mistake and lets through about one
unsupported statement in six. The second number is why the expert's weekly sample of policy answers stays.

**A model retires.** The provider of `general-reasoning` announces a date. The ticket arrives sixty days
out. The candidate runs the gates in `live` mode with three trials: two cases flip to fail and five to
pass — not a regression. The groundedness judge, which runs on the same profile, is re-validated. After
the switch the sample is doubled for a week; the figure does not move.

**Screens.** The portal gains a Review page for holders of the permission: the queue, the item — question,
answer, evidence, the user's rating — and three buttons. Trends are a Grafana dashboard. Engineers at the
workbench use whichever store the organisation already runs, against staging.

---

## 8. Failure modes

| What goes wrong | How it shows | What limits it |
|---|---|---|
| Nobody reads the queue | Open items ageing; the figure marked incomplete | A ticket to the owner at 14 days; the evidence report shows the share reviewed |
| The expert passes everything quickly | Verdicts within ten seconds of opening | The share of such verdicts is reported per reviewer role, as it is for approvers; double review exposes it |
| The expert leaves | No eligible reviewer | The figure is marked incomplete and says why; a role, not a person, holds the permission |
| Verdicts drift as the rubric sharpens | A step in the figure with no change in the system | A verdict stores the failure list's version; the monthly revision is a release, so the step has a date |
| The sample is not random in effect | Items expire before review; some askers have no eligible reviewer | Both are counted and shown; an incomplete figure is not compared with the objective |
| A judge is validated on easy examples | High rates in validation, disagreement in production | Agreement on the live sample is reported weekly and alerts below the manifest's minimums |
| The judge's model changes | — | The validation key includes the provider model; the judge has no vote until re-run |
| Gates are re-run until green | Runs with the same commit and different outcomes | Trials are part of the run, not repeats of it; every run is stored with its cases |
| The suite saturates | Every gate at 100 % for months | The report shows new cases separately; a quarter with no new case is a finding of the evidence report |
| The answer key is wrong | A correct answer fails | `mock` mode cross-checks key and system; a case is signed by the expert who wrote it |
| Captured content leaks or lingers | — | Stored only in the platform, redacted, under the tenant's prefix, 14 days, purged with the tenant, every read audited, permission granted by two people |
| A reviewer sees data they could not have asked for, or judges their own request | — | Documents: the reviewer must be able to read every one cited. Tool data: only under the pack's own review permission, granted for that purpose. Earlier turns are withheld unless they pass the same test. One's own requests are never offered |
| A suite is made to pass by removing the case that broke | A removed case in the comparison | A removed case counts as a failure against the baseline; only a person approving a new baseline accepts it |
| The judge that removes statements runs on a model nobody measured | `aep_evaluator_validated` at zero | Its evaluator runs on the answerer's own profile; an alert stays raised until it has a valid row in that environment |
| Judges cost more than they are worth | Evaluation as a growing share of spend | A daily cap per tenant; the cost report shows the line |
| Quality alerts are ignored | Tickets closed without a change | Few, weekly, to one named owner; never a page |
| The workbench store changes shape | An upgrade breaks ingestion | The contract is the standard's; the store is replaceable; nothing in production depends on it |

---

## 9. Left open

1. **Which store is the default.** The Compose profile keeps Langfuse because it was already specified. A
   team that runs Opik or MLflow should prefer that. It is the user's choice and costs an exporter block
   either way.
2. **One console.** Review, approvals, guard findings, the access report and the registry are each an
   interface today, shown by whichever portal a use case has. A single screen for operators and owners
   deserves its own design.
   *Done: [deep dive 09](./09-one-console.md) and [ADR-026](../decisions/ADR-026-one-console.md).*
3. **Splitting traffic between two versions** of a prompt or a model profile, and shadow runs.
4. **Simulated users** for multi-turn suites.
5. **An entailment model in place of a judging model** for supportedness.
6. **The objective carried by a judge's corrected rate** where volume rules out expert sampling.
7. **Small-suite statistics for metrics that are not shares** (mean reciprocal rank and the like): the
   report gives no interval for them yet.
8. **Legal confirmation** that the collections use case is outside Annex III, and of the Act's current
   dates.
9. **Not confirmed in this review**, and therefore not relied on: guidance on quality objectives from
   independent bodies; any published rate of explicit feedback beyond one preprint seen only in summary; the text-to-SQL benchmark audit and the judge-drift preprint, both seen only in summary; MLflow's mapping of the GenAI attributes; whether open-source MLflow or Phoenix has expert review queues; that no product offers a tamper-evident audit record (audit logs were not found for several products); the text of ISO/IEC 42001
   and of the SOC 2 drafts; regulators' positions on keeping prompts and replies in logs; measurements of
   how well human approvers catch a wrong proposal; whether Opik's annotation queues are stated to be in
   its open-source edition (the licence and the product description imply so).

---

## Sources

Read on 2026-12-25 unless a date is given. Publication dates are those shown on the page.

**Products**

- Langfuse — self-hosted editions and what each includes: <https://langfuse.com/pricing-self-host>;
  components: <https://langfuse.com/self-hosting>; OpenTelemetry ingestion:
  <https://langfuse.com/integrations/native/opentelemetry>; licence:
  <https://github.com/langfuse/langfuse/blob/main/LICENSE>; version 4:
  <https://langfuse.com/changelog/2026-08-17-langfuse-v4>; upgrade from version 3 (trace evaluations):
  <https://langfuse.com/self-hosting/upgrade-guides/upgrade-v3-to-v4>; annotation queues:
  <https://langfuse.com/docs/evaluation/evaluation-methods/annotation-queues>; judges and agreement:
  <https://langfuse.com/docs/evaluation/evaluation-methods/llm-as-a-judge>; acquisition:
  <https://langfuse.com/blog/joining-clickhouse> (16 January 2026).
- Opik — licence: <https://github.com/comet-ml/opik>; self-hosting:
  <https://www.comet.com/docs/opik/self-host/overview>; components of the self-hosted edition:
  <https://www.comet.com/docs/opik/self-host/architecture> and <https://www.comet.com/docs/opik/self-host/kubernetes>;
  OpenTelemetry and the evaluation event:
  <https://www.comet.com/docs/opik/integrations/opentelemetry>; annotation queues:
  <https://www.comet.com/docs/opik/evaluation/annotation_queues>; rules:
  <https://www.comet.com/docs/opik/production/rules>; plans: <https://www.comet.com/site/pricing/>.
- MLflow — workspaces: <https://mlflow.org/docs/latest/self-hosting/workspaces/>; single sign-on:
  <https://mlflow.org/docs/latest/self-hosting/security/sso/>; OpenTelemetry ingestion:
  <https://mlflow.org/docs/latest/genai/tracing/opentelemetry/ingest/>; assessments:
  <https://mlflow.org/docs/latest/genai/assessments/feedback/>; judge alignment:
  <https://mlflow.org/docs/latest/genai/eval-monitor/scorers/llm-judge/alignment/>; tests in a pipeline:
  <https://mlflow.org/docs/latest/genai/eval-monitor/regression-testing/>; licence:
  <https://github.com/mlflow/mlflow/blob/master/LICENSE.txt>; review queues in the managed product:
  <https://docs.databricks.com/aws/en/mlflow3/genai/human-feedback/expert-feedback/review-queues>.
- Arize Phoenix — licence: <https://github.com/Arize-ai/phoenix/blob/main/LICENSE>.
- LangSmith — aligning an evaluator: <https://docs.langchain.com/langsmith/improve-judge-evaluator-feedback.md>;
  self-hosting: <https://docs.langchain.com/langsmith/self-hosted>.
- Braintrust — <https://docs.braintrust.dev/guides/self-hosting>. W&B Weave —
  <https://docs.wandb.ai/weave/guides/platform/weave-self-managed>.
- AWS Bedrock AgentCore — <https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/evaluations.html>;
  cross-region judging:
  <https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/evaluations-cross-region-inference.html>.
- Microsoft Foundry — release gate with a statistical test:
  <https://learn.microsoft.com/en-us/azure/foundry/how-to/evaluation-github-action>.
- Google — <https://docs.cloud.google.com/vertex-ai/generative-ai/docs/models/evaluation-overview>.
- Snowflake — <https://docs.snowflake.com/en/user-guide/snowflake-cortex/ai-observability>.
- LiteLLM — spend tracking and its limits: <https://docs.litellm.ai/docs/proxy/cost_tracking>.

**The standard**

- OpenTelemetry GenAI semantic conventions: <https://github.com/open-telemetry/semantic-conventions-genai>
  (status, content capture, the evaluation event; release v0.1.0, 21 November 2026).

**Method**

- H. Husain, "Using LLM-as-a-Judge for Evaluation: A Complete Guide": <https://hamel.dev/blog/posts/llm-judge/>
  (29 October 2024, revised 1 September 2026).
- H. Husain and S. Shankar, "AI Evals: Everything You Need to Know": <https://hamel.dev/blog/posts/evals-faq/>.
- S. Shankar et al., "Who Validates the Validators?": <https://arxiv.org/abs/2404.12272> (April 2024).
- Anthropic, "Demystifying evals for AI agents":
  <https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents> (9 January 2026).
- Anthropic, "A statistical approach to model evaluations":
  <https://www.anthropic.com/research/statistical-approach-to-model-evals> (19 November 2024).
- E. Yan, "Task-Specific LLM Evals that Do & Don't Work": <https://eugeneyan.com/writing/evals/> (31 March 2024).
- OpenAI, "Evaluation best practices": <https://developers.openai.com/api/docs/guides/evaluation-best-practices>.
- Google, Agent Development Kit, evaluation: <https://adk.dev/evaluate/>.
- S. Yao et al., "τ-bench": <https://arxiv.org/abs/2406.12045> (June 2024).
- L. Zheng et al., "Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena": <https://arxiv.org/abs/2306.05685>.
- Jin et al., "Pervasive Annotation Errors Break Text-to-SQL Benchmarks and Leaderboards":
  <https://arxiv.org/abs/2601.08778> (2026; as reported in a search summary, not read in full).
- Preprint arXiv:2606.20482, on how few users give thumbs feedback (one to three in a hundred): <https://arxiv.org/abs/2606.20482>
  (as reported in a search summary, not read in full).
- Preprint arXiv:2606.15474, on telling a change in the product from a change in the judge: <https://arxiv.org/abs/2606.15474>
  (as reported in a search summary, not read in full).

**Operating**

- Anthropic, "An update on recent Claude Code quality reports":
  <https://www.anthropic.com/engineering/april-23-postmortem> (23 April 2026).
- Grafana Labs, "What if your agent's hallucinations had a budget?":
  <https://grafana.com/blog/what-if-your-agent-s-hallucinations-had-a-budget-how-to-start-using-slos-for-agent-behavior/>
  (24 September 2026).
- NIST, "Challenges in Monitoring Deployed AI Systems" (AI 800-4):
  <https://www.nist.gov/publications/challenges-monitoring-deployed-ai-systems-center-ai-standards-and-innovation>
  (6 March 2026).
- Model retirement notice — Anthropic: <https://platform.claude.com/docs/en/about-claude/model-deprecations>;
  OpenAI: <https://developers.openai.com/api/docs/deprecations>; Amazon Bedrock:
  <https://docs.aws.amazon.com/bedrock/latest/userguide/model-lifecycle.html>; Google:
  <https://docs.cloud.google.com/vertex-ai/generative-ai/docs/learn/model-versions>.
- FinOps Foundation, FinOps for AI: <https://www.finops.org/wg/finops-for-ai-overview/> (read in summary).
- AWS CloudTrail, log file integrity validation (signed digest files):
  <https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-log-file-validation-intro.html>.
- AWS Well-Architected, Generative AI Lens, GENOPS01-BP02:
  <https://docs.aws.amazon.com/wellarchitected/latest/generative-ai-lens/genops01-bp02.html>.
- OWASP Top 10 for LLM Applications 2025, LLM10 Unbounded Consumption:
  <https://genai.owasp.org/llmrisk/llm102025-unbounded-consumption/>.

**Law and frameworks**

- EU AI Act, Articles 12, 26, 72 and Annex III: <https://artificialintelligenceact.eu/article/12/>,
  <https://artificialintelligenceact.eu/article/26/>, <https://artificialintelligenceact.eu/article/72/>,
  <https://artificialintelligenceact.eu/annex/3/>. Timeline as reported by Gibson Dunn, 27 May 2026:
  <https://www.gibsondunn.com/eu-ai-act-omnibus-agreement-postponed-high-risk-deadlines-and-other-key-changes/>.
  Draft classification guidelines as reported by DLA Piper, June 2026:
  <https://www.dlapiper.com/en-us/insights/publications/2026/06/eu-commission-draft-guidelines-on-classification-of-high-risk-ai-systems-key-points>.
- NIST AI Risk Management Framework 1.0, core: <https://airc.nist.gov/airmf-resources/airmf/5-sec-core/>.
- US Federal Reserve, SR 26-2: <https://www.federalreserve.gov/supervisionreg/srletters/SR2602.htm>
  (17 April 2026).
- UK Financial Conduct Authority, approach to agentic AI:
  <https://www.fca.org.uk/firms/innovation/ai-approach/agentic-ai> (seen in summary only).
