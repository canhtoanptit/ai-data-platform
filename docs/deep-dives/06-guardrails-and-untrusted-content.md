# Deep dive 06 — Guardrails and untrusted content

How the platform treats text it did not write — a document, a tool result, a customer's name in a table, an
earlier answer — and what it checks at its own boundaries. This document compares the step with what guard
products, open-source tools, model providers and security agencies do and say, lays out the alternatives for
every sub-step, and records what changed in the design as a result.

- **Reviewed:** 2026-12-23, against vendor documentation, open-source projects, published research and
  standards (sources at the end).
- **Scope:** English only. Everything between a piece of outside text entering the platform and a result
  reaching a screen: where such text comes from, the labels it carries, what a run that has read it may
  still do, the checks at input, ingestion, tool output and output, and how any of it is known to work. How a
  write is confirmed and approved once it is asked for was the previous review; who a caller is and how
  tenants are kept apart is the next.
- **Decision record:** [ADR-023](../decisions/ADR-023-untrusted-content.md), extending
  [ADR-017](../decisions/ADR-017-mcp-posture.md), [ADR-021](../decisions/ADR-021-multi-step-requests.md) and
  [ADR-022](../decisions/ADR-022-governed-actions.md).
- **Authoritative design after this review:** [02 §3.4, §3.7, §5.10, §11.3, §11.4, §12.1, §14.6 and §20](../platform/02-contracts.md),
  [03 §5, §10 and §11](../platform/03-data-model.md), [04 §4.3, §7, §8, §9.2 and §12](../platform/04-security-governance.md),
  [05 §2.2, §2.3, §7, §8, §10.1, §10.5, §11 and §13](../platform/05-runtime-design.md),
  [06 §6.2 and §8.2](../platform/06-observability-evaluation.md), [07 §2.3 and §7](../platform/07-deployment-operations.md),
  [08 §3, §4.2, §6, §7, §8.3 and §12](../platform/08-domain-pack-sdk.md), [usecases/01 §2](../usecases/01-sample-pack.md),
  [usecases/02 §4.4, §7 and §11](../usecases/02-collections-pack.md).
- **Work packages affected:** WP-1.2, WP-3.1, WP-3.3, WP-6.1, WP-6.4 (rewritten), WP-6.5, WP-7.1, WP-7.2,
  WP-7.4, WP-8.2, WP-8.3, WP-9.3, WP-9.4, WP-9.6, WP-10.5, and the new WP-6.8 (what reaches the screen),
  WP-6.9 (containing what was read), WP-6.10 (a detector that can be checked, review of findings, a source
  owner's decisions) and WP-6.11 (the containment check).

---

## 1. Findings in brief

1. **The stance was right, and is now what everyone serious says.** The design did not depend on detecting
   an injection. It limited what one could reach: a classifier that picks from a closed list, an answering
   model with no tools, answers that survive only with a verbatim quote, a query object instead of SQL,
   agents that cannot write, a plan fixed before any content is read, proposals that are inert until their
   user starts them, and approval by another person for any write after untrusted text was read. Model
   providers, platform vendors and two national agencies now describe the problem in the same terms (§2).
   That stays. What follows are the places where the limit was asserted and not enforced, where it was so
   coarse it would not survive use, and where nothing checked that it held.
2. **One of the three conditions rested on a flag nobody checked.** Harm needs private data, untrusted
   content and a way out. "A way out" was a field an author set by hand, `externalCommunication`, with no
   rule tying it to where a tool can connect. A read-only search against an outside service is a way out —
   its arguments are a message — and an agent was free to hold one next to a document search.
3. **Taint was one bit, set by everything.** Every document tainted a run, including the pack's own reviewed
   policies. Every query against a semantic model tainted a run if the model had a single customer-written
   column, whether or not the query touched it. And nothing could keep taint from spreading, so any work on
   outside text that ended in a write needed a second person every time. Deep dive 05 showed what that
   produces: approvals nobody reads.
4. **A conversation laundered taint.** The answer to a question about a poisoned document became history.
   The next request's agent read that history unmarked, and its run started clean.
5. **Only text a model wrote was checked on the way out.** A template interpolated a tool's strings into
   Markdown unescaped, so a customer's name could be a link or an image. The link rule looked at the host
   only — the weakness a widely reported 2025 attack went through — and did not cover reference-style links
   or bare URLs. The rules for rendering lived in one work package for one portal.
6. **The personal-data check was keyed to the wrong thing.** It removed e-mail addresses and phone numbers
   from any answer of a capability classified below `confidential` — including the help-desk address a
   policy document exists to give — and kept invented ones wherever the classification was higher. It knew
   no identifier of the domain it was protecting.
7. **Invisible text was removed from the user's message and nowhere else.** A document or a tool result
   could carry instructions in characters no reviewer and no approver can see.
8. **Detection was a keyword list in the one place it matters least.** It could refuse the user's own
   message — the one party nothing they type can make more powerful — and was not run at all on tool
   results. There was no way to watch a detector before trusting it, no contract for plugging in a better
   one, and no number to justify a threshold.
9. **Screening could be wrong with no way back.** A document flagged at ingestion stayed out of retrieval
   until someone marked the whole source trusted. Nobody owned the decision, and nobody could quarantine a
   document they suspected.
10. **Nothing tested the central claim.** "A model that obeys the attacker still cannot do harm" was proved
    by a dozen hand-written cases against a sample pack. No check ran it for each pack; nobody could see
    what the guards found or say whether they were right; nothing noticed if a guard stopped running.
11. **Left over from deep dive 05:** nothing bounded how many writes one account could make in an hour.

---

## 2. What leading platforms do

### 2.1 Guard products

| Product | What it checks | Notable detail |
|---|---|---|
| **Amazon Bedrock Guardrails** | Content filters including a prompt-attack category, denied topics, word filters, sensitive information, contextual grounding, automated reasoning checks; also as a standalone `ApplyGuardrail` call | Every filter can run in *detect* mode — "take no action but return what the guardrail detects" — recommended before blocking. The prompt-attack filter applies only to text the developer tags as user input, with a random tag suffix per request, and its documentation states that it does not evaluate tool results. Asynchronous streaming may show content before the scan completes |
| **Azure AI Content Safety — Prompt Shields; Foundry guardrails** | *User prompt attacks* and *document attacks* as separate inputs; for agents also at tool call and tool response (preview); groundedness, protected material, task adherence | Document-attack detection is off by default. The system prompt must not be sent to the shield — it scores as an attack. Modes: annotate, or annotate and block. Microsoft's own caveat: a clean result "doesn't establish that the document is trustworthy" |
| **Google Cloud Model Armor** | Prompt injection and jailbreak, sensitive data, malicious URLs, harmful-content categories; organisation-level floor settings | *Inspect only* or *inspect and block*; the documentation recommends starting with the first. Does not decode Base64 or hex. For MCP traffic: do not enable the injection filter unless the traffic carries natural language |
| **OpenAI — Agents SDK guardrails; link safety** | Input, output and tool guardrails with tripwires; a guardrails library (moderation, jailbreak, personal data, URL filter, off-topic) | Input guardrails run in parallel by default, so the agent "may already have used tokens or run tools" when one trips. For links, an independent index of public URLs decides: an exact match may load, anything else warns or asks — described as one layer of several |
| **Salesforce Einstein Trust Layer** | Data masking before the model call, toxicity detection, zero retention, audit trail | Masking is switched off for the models Agentforce agents use; Salesforce's stated reason is that it adds latency and "hinders the planner and action workflows" |
| **Microsoft 365 Copilot / Copilot Studio** | Classifiers for user and cross-domain injection; an optional webhook consulted each time the orchestrator considers a tool (preview) | Microsoft's description of its own defence has three layers — prevention (prompt guidance, spotlighting), detection (Prompt Shields, "a probabilistic classifier-based approach"), and impact mitigation that is deterministic: permissions, blocking known exfiltration channels such as Markdown images, and a person who sends the e-mail themselves. The webhook's default on a one-second timeout is to allow |
| **ServiceNow Now Assist Guardian** | Offensiveness, prompt injection, sensitive topics | Log-only or block, per check (from search summaries; the documentation page could not be read) |
| **Databricks AI Gateway; Snowflake Cortex Guard** | Safety filtering built on Llama Guard; Databricks adds personal-data detection with Presidio | Databricks states that detection gives no guarantee and that tool messages are skipped. (Snowflake from search summaries) |
| **LiteLLM guardrails** — the gateway this platform uses | Hooks before, during and after a model call, or logging only; providers include Presidio, Bedrock, Azure, Model Armor and a generic HTTP guardrail; hooks around MCP calls | Presidio masking can be reversed in the response. Per-key control and policy attachment need the enterprise licence |

### 2.2 Open-source building blocks

| Project | What it is | What its maintainers say about its limits |
|---|---|---|
| **Llama Prompt Guard 2** (Meta; 86M and 22M parameters) | A small classifier for explicit injection and jailbreak attempts; the 22M model is reported at 88.7 % recall at 1 % false positives on English | "Adaptive attackers may design inputs specifically to evade detection." 512-token window. Llama community licence, not an open-source licence in the strict sense |
| **LlamaFirewall** (Meta) | Prompt Guard, a code scanner, and *AlignmentCheck* — a second model that reads an agent's reasoning and judges whether it still serves the user's goal | The alignment check needs another model call per step |
| **ProtectAI prompt-injection classifier; LLM Guard** | An Apache-2.0 classifier and a library of scanners (invisible text, secrets, malicious URLs, anonymise and restore) | Own test: 99.7 % recall at 91.6 % precision — one flag in twelve is benign; "we do not recommend using this scanner for system prompts". Both projects are archived and unmaintained |
| **Microsoft Presidio** | Detection and anonymisation of personal data: patterns, named-entity models, custom recognisers. MIT | "There is no guarantee that Presidio will find all sensitive information" |
| **NVIDIA NeMo Guardrails** | A framework with five kinds of rail: input, dialog, retrieval, execution, output. Apache-2.0 | Support varies by integration |
| **IBM Granite Guardian** | Models that judge jailbreaks, groundedness for retrieval and invented function calls. Apache-2.0 | Trained and tested on English only; itself open to adversarial input |
| **Guardrails AI** | Validators for inputs and structured outputs. Apache-2.0 | — |
| **garak, PyRIT, promptfoo red team, Inspect** | Scanners and frameworks that generate attacks and score a system's responses; promptfoo maps its probes to the OWASP list | — |
| **AgentDojo** (ETH Zurich) | A benchmark of 97 tasks and 629 security cases for tool-using agents that read untrusted data | Finds that existing attacks "break some security properties but not all" |

### 2.3 Research, incidents and guidance

| Source | Point |
|---|---|
| **Simon Willison, "the lethal trifecta"** | Access to private data, exposure to untrusted content, and the ability to communicate externally: an agent with all three can be made to steal data, and vendors cannot fix that for a user who combines the tools |
| **Meta, "Agents Rule of Two"** | Of three properties — processes untrustworthy input, has access to sensitive systems or private data, can change state or communicate externally — an agent should hold no more than two in a session; all three needs human supervision |
| **"Design Patterns for Securing LLM Agents against Prompt Injections"** (2025) | Once an agent has ingested untrusted input it must be constrained so that the input cannot trigger a consequential action. Six patterns: action-selector, plan-then-execute, map-reduce with constrained outputs, dual LLM, code-then-execute, context minimisation |
| **CaMeL** (Google DeepMind, 2025) | Control flow comes from the trusted request; every value carries where it came from; a policy is checked before each tool call. Solves 77 % of AgentDojo tasks with a guarantee, against 84 % undefended |
| **FIDES** (Microsoft, 2025) | The same idea as information-flow control: integrity and confidentiality labels, enforced deterministically by the planner |
| **Spotlighting** (Microsoft, 2024) | Marking untrusted text — delimiting, interleaving a marker, encoding — cut attack success from above 50 % to below 2 % on the authors' synthetic corpus |
| **Google, layered defence for Gemini** | Classifiers, reinforcement in the prompt, Markdown sanitisation and removal of suspicious URLs, user confirmation, notifications to the user |
| **Anthropic** | Least privilege "so that a successful injection can do minimal damage"; a small classifier on tool output. Published results for browser use: about 1.4 % attack success for its best model with safeguards, and the sentence "no browser agent is immune to prompt injection" |
| **OpenAI** | Prompt injection is "a frontier, challenging research problem" and "unlikely to ever be fully solved"; limit what an agent can reach |
| **UK NCSC** | Prompt injection is not like SQL injection: the model is an "inherently confusable deputy", the risk cannot be removed, so design to reduce impact with deterministic controls |
| **"The Attacker Moves Second"** (2025) | Twelve published defences, most reporting near-zero attack success, were bypassed at rates above 90 % once the attacker adapted to them. Defences must be evaluated against adaptive attackers |
| **InjecGuard / NotInject** (2024) | On benign sentences that merely contain attack-like words, guard classifiers fall to about 60 % accuracy — close to guessing |
| **EchoLeak** (Microsoft 365 Copilot, 2025) | One e-mail, no click. It was worded to pass the injection classifier; it used reference-style Markdown because only inline links were being removed; and it fetched an image through a Microsoft domain that the content-security policy allowed |
| **MCP tool poisoning** (Invariant Labs) | Instructions hidden in a tool's description, and descriptions changed after approval; the advice is to pin tools and versions. The protocol's own guidance forbids passing tokens through |
| **Assistant memory** (Rehberger) | Untrusted content made an assistant write memories that persisted across conversations |
| **Unicode tag characters** (Rehberger) | Invisible copies of ASCII that models read; they can also hide text from the person approving an action |
| **OWASP** | LLM01 Prompt Injection lists seven preventions: constrain behaviour, validate output formats, filter input and output, least privilege, human approval for high-risk actions, segregate and identify external content, adversarial testing. Also LLM02, LLM05, LLM07, LLM08; for agents, ASI01 Goal Hijack and ASI06 Memory and Context Poisoning |
| **EU AI Act, Article 15** | High-risk systems must be resilient to attacks on AI-specific weaknesses — poisoning, adversarial examples or model evasion, confidentiality attacks |

### 2.4 What they have in common

1. **Nobody who measures claims detection is complete.** The classifier vendors publish caveats; the model
   providers publish non-zero attack rates; the one study that attacked published defences adaptively broke
   nearly all of them.
2. **The weight is carried by deterministic limits on impact** — permissions, removed channels, a person in
   the loop. Microsoft uses the word "deterministically"; the NCSC and the design-patterns paper say the
   same.
3. **The combination to break up is the same in every formulation.** Trifecta, Rule of Two, CaMeL's
   policies: untrusted input, sensitive data, a way out — not all three without a person.
4. **The user's text and third-party text are treated differently.** Azure has two shields; Bedrock scopes
   its filter to tagged user input; Google warns about running an injection filter over traffic that is not
   natural language.
5. **Every guard product has a watch-only mode and says to start there.** Detect, annotate, inspect only,
   logging only.
6. **The channel is part of the attack surface.** The most widely reported incident of 2025 ended in an
   image fetched by a client. Google and Microsoft both list removing such content as a defence of its own.
7. **Classifiers flag ordinary text** — their own platform's system prompt, and benign sentences that
   mention an attack.
8. **Testing means adversarial testing, kept current.** OWASP lists it as a prevention; the tools exist and
   are meant to run in a pipeline.

Two things this design has that the products do not: a record of what a run has read, which policy uses;
and — after this review — a test in which the model is the attacker. Two things the research prototypes do
not have and a deployment needs: someone who can see what a guard found, and a way to undo its mistakes.

---

## 3. The step in detail

### 3.1 Where outside text comes in

| Entry | Who could have written it | Label after this review |
|---|---|---|
| The user's message | The user — and whatever they pasted | Trusted as the user's intent. Cleaned and scored; never a source of authority beyond the user's own |
| A knowledge document | Whoever can publish to the source | Untrusted, unless the source's owner declares it reviewed (§3.3) |
| A tool result | The system of record — and, in free-text fields, its users and customers | As the tool's manifest says; judged per result where the adapter can tell |
| An MCP tool result | A third party | Always untrusted; the server is usually outside the enterprise |
| A value in an analytic result | For a customer's name or a note: the customer | The dimension is declared untrusted; a result taints only if it contains one |
| An uploaded file | The uploader | Parsed in isolation; its column names are shown to an approver as plain text |
| Conversation history and its summary | The user — and, in assistant turns, whatever those turns read | Carries the taint of the request that wrote it (§3.7) |
| A model's own output | The model, under the influence of everything above | Never trusted: checked as text on the way out, validated as data on the way in |
| Prompts, templates, manifests | The pack's authors, reviewed and signed | Trusted |

### 3.2 What an injection can reach

| Approach | What it relies on | Verdict |
|---|---|---|
| Detect and block the injection | A classifier being right against an attacker who adapts | Not sufficient by anyone's account (§2.4). Kept as a sensor |
| Tell the model the text is data (marking, prompt hardening) | The model obeying | Useful and cheap; already done. Measurably reduces success, does not remove it |
| Take away one of the three conditions for the whole agent (Rule of Two) | Design discipline per agent | The frame adopted — but the platform must *establish* each condition, not trust a declaration |
| Track every value's origin and check a policy before each call (CaMeL, FIDES) | An interpreter that runs a model-written program | The strongest known. Not adopted as such: plans here are already fixed before content is read and their bindings are explicit, which gives the same control-flow guarantee without a new interpreter. Its idea of a policy at the call, fed by what was read, is what taint and policy do here |
| **Establish the three conditions in the platform and refuse the third** | Egress lists, taint, policy — all deterministic | Adopted |

The three conditions, and how each is now known (04 §7.1): private data is *assumed* for every run; exposure
is *taint*, set by the platform when a model is about to read outside text; a way out is a side effect or
*a tool that can connect outside the enterprise*, computed from the tool's egress list against a list of
internal hosts the operator maintains (02 §20.8). A validation rule requires the manifest to agree (SF27), and
the policy input uses the computed value whether or not it does.

### 3.3 Who says a source can be trusted

| Option | Effect | Verdict |
|---|---|---|
| Every document is untrusted | Simple and safe. Every agent that read a policy and proposes an action needs a second person; every workflow that looks something up before writing waits for approval | Was the design. Kept as the default and as a tenant-wide override (`guards.strict_sources`) |
| A classifier decides per document | No ownership needed | Rejected: it is detection deciding authority |
| The pack's manifest declares it, for every tenant | One statement | Enough only for content shipped inside the signed pack. For content pushed from a tenant's systems the pack's author cannot know who may publish there |
| **The source's owner declares it reviewed, with a stated basis** | Text from that source is trusted as the pack's own prompts are — both passed someone answerable | Adopted: `trusted: true` requires `trustBasis` — who may publish, who reviews — read at security review and shown by `aep knowledge check`. For a source that is not shipped in the pack, the declaration takes effect only in a tenant that lists it (`guards.trusted_sources`) |

What is never trusted, whatever its classification: a wiki anyone can edit, a ticket queue, a mailbox,
anything fetched from the web, anything a customer wrote. Classification says who may read; trust says who
could have written. They are different questions and the design keeps them in different fields.

### 3.4 Taint

Taint stays one bit per run with a list of sources. It turns on when a model is about to read untrusted
text, it never clears, it survives a durable pause, and policy reads it. Three refinements make it precise
enough to act on (02 §20.7):

- **By source trust** (§3.3).
- **By what was actually returned.** The semantic adapter knows which columns a result holds. A query for
  overdue balance by team returns no customer-written text and does not taint; a list of cases with customer
  names does.
- **By containment** (§3.5).

| Alternative | Why not |
|---|---|
| Taint per value, propagated through every operation | Needs every tool and every model step to carry labels. The places where a value moves between steps here are plan bindings, which already carry it |
| Taint per step, by dependency | A workflow's write nearly always depends on the steps before it; the gain is small and the rule is harder to explain to an approver |
| Clearing taint after a time or a number of turns | There is no moment at which text that was read stops having been read |

Why precision matters as much as coverage: taint decides when another person is asked. Deep dive 05 showed,
from published measurements, what happens to an approval that is asked for everything — it is granted in
seconds, unread. A rule that
taints every run does not make the platform safer; it makes its one human control decorative.

### 3.5 Reading outside text without a person at every write

Sorting incoming messages, scoring them, deciding which need a person: this is the first thing most
organisations want an assistant to do unattended, and under the old rule it could not — the message is
untrusted, the routing is a write, so every message waited for an approver.

The published pattern for this is a reader that can return only a constrained value (the map-reduce and
dual-LLM patterns of §2.3). The design adopts it as a declaration on a capability:

```yaml
risk:
  boundedOutput: true        # the output schema is closed: booleans, short enums, small integer ranges
```

Whatever such a step read, its result is a choice among values its author listed. It cannot name a record,
write a sentence or pass an instruction on. The platform validates the result against the closed schema,
records it as not tainted, and writes an audit event naming what the step read. Later steps run untainted.

| Question | Answer |
|---|---|
| Is the step's own run still tainted? | Yes. Inside it the rule about outside calls applies, and anything it proposes is tainted |
| Can the text still influence the outcome? | Yes — it chooses *which* listed value. That is the step's purpose. So every listed value must be one the organisation is content for an outsider's message to cause, and the record acted on must come from the workflow's own input, never from the text |
| What exactly is "closed"? | A boolean; one of at most 50 listed values; a whole number in a range of at most 100; a set of listed values. Nothing else, and the rule is written as a list of what is allowed, so a schema it cannot read is refused |
| Why not allow an identifier, a date or an amount? | An identifier chosen by the text points the next write at a record of the attacker's choosing. A date or a large number can do the same, or spell out a sentence a digit at a time. A step that extracts a date from a customer's message is useful and is not bounded: its output is tainted and a person sees the value before it is written |
| Can text ride along beside the value? | No. The result of a bounded step is its output alone: no interpretation, no evidence artifacts, no citations |
| Can a listed value be used to leak something? | A choice among listed values is a few bits, and a few bits can carry a fact. So containment holds inside the enterprise only: the mark follows the value through every step that is given it, and a step that would send it to an outside service is treated as tainted and waits for a person |
| Who accepts it? | The control owner, at review: the validator lists every write that consumes a bounded output (rule K14) |

### 3.6 Reading is sending

A call to a search service, a geocoder or a web fetcher carries its arguments to whoever runs it. For an
agent that has just read a document telling it to look something up, the arguments are whatever the document
wanted sent. "Agents cannot write" never covered this.

Now: a capability over a tool that can reach a host outside the enterprise is *external*. In a workflow or a
plan, an external step after an untrusted read needs approval by another person. In an agent there is nobody
to ask, so the call is refused. Calls made before the first untrusted read are unaffected — what was sent
before anything was read cannot have been shaped by it. An agent that holds both kinds of capability is legal
and the validator warns about it (rule K13): it will work until its first read.

The list of internal hosts is the operator's and deserves the care of a firewall rule. Adding a host to it
removes an approval.

### 3.7 Conversations and memory

There is still no implicit long-term memory, and preferences change only by the user's explicit action. What
was missing is the short term: an assistant message written by a tainted request now records that, and so
does the rolling summary once it absorbs such a message. When history is put into a prompt, tainted turns
are marked as data, and an agent that is given them starts its run tainted. The user's own messages are
never marked.

One more reader of history writes something that is acted on: the classifier, which rewords a follow-up
("and record that for the first one") into a request that stands alone. That wording becomes a planner's
goal. So a request that goes on in the classifier's rewording, when the classifier had just read a tainted
turn, starts tainted too. A follow-up that is complete in the user's own words does not.

| Alternative | Why not |
|---|---|
| Never give agents history | Follow-up questions ("and for 90+ only?") stop working |
| Treat all history as untrusted | Every second request in a conversation would be tainted; the signal would mean nothing |
| Strip assistant turns, keep the user's | The agent loses what was actually executed, which is what a follow-up refers to |

### 3.8 Text nobody can see

One function cleans text at every boundary (02 §20.2): the user's message, a document before it is chunked,
every string of a tool result before it is stored, every text of a result. It removes tag characters,
direction overrides, zero-width characters, runs of variation selectors and stray control characters, and —
in documents — HTML comments. It does not change a visible character outside the user's own message, because
an answer's quote must still match its passage.

Hidden text in a document or a tool result is itself a finding: nothing legitimate needs tag characters in
English business text. Such a document is quarantined until its owner has looked.

Not covered, and said so: text hidden by formatting in a binary document — white on white, a one-point font —
which the parser turns into ordinary text; and text inside images. The first is why a source's trust is its
owner's statement and not the parser's.

### 3.9 Detection as a sensor

A detector estimates. The design uses the estimate where it is cheap to be wrong.

| Where | What a finding does | Why |
|---|---|---|
| The user's own message | Recorded; a flag on the request. Refuses only if the tenant chooses `enforce` | Nothing a user types widens what they may do. A refusal protects nothing and costs every false alarm |
| A document at ingestion | The flagged chunk is kept out of retrieval; the owner can release the document | Keeping text out has a remedy. An instruction that was indexed has none |
| A tool result | Recorded; the result is marked and taints as before. Under `enforce` an agent is not shown it | Most valuable placement, and the one most products leave uncovered |
| A model's output | Not used | The output rules are deterministic and stricter |

Each detector-backed setting is `observe` or `enforce` per tenant. New detectors and new thresholds start in
`observe`; the move is made on the tenant's own reviewed findings.

The detector is whatever answers `POST /v1/detect` (02 §20.3). The built-in patterns are always there.

| Candidate behind the contract | For | Against |
|---|---|---|
| Built-in patterns only | No dependency, no latency, deterministic | Catches only the blatant |
| A small open classifier served beside the platform (Prompt Guard 2 class) | Tens of milliseconds; no data leaves | Licence is not an open-source one; English-centred; evadable by its maker's own account |
| A larger open judge model (Granite Guardian class) | Apache-2.0; also judges groundedness | Needs a GPU; slower |
| A cloud guard service through the enterprise's own gateway | Maintained by its vendor | Tenant content leaves the platform; the enterprise must own that decision — which is why the detector's host must be internal |
| A guard hook in the model gateway (LiteLLM) | Already deployed | Sees one assembled prompt and cannot tell the user's text from a document's; per-key control is a paid feature |

No model is chosen here. The reference server takes a model name; which one, and under which licence, is the
operator's decision. Nothing in the design changes with the choice, which is the point of treating it as a
sensor: on a timeout or an error the request proceeds on the built-in patterns. At ingestion, where nothing
is waiting, the call is retried first, and a document that was indexed without the detector's answer is
listed as such for its owner — making a detector time out should not be a quiet way in.

### 3.10 What reaches the screen

Every text of a result passes the same stage, whoever wrote it (02 §20.4, §20.5).

**Markup.** Images and raw HTML are removed, always. Links — inline, reference-style, autolinks and bare
URLs — are kept only when two things hold:

| Rule for links | Stops | Verdict |
|---|---|---|
| Host on an allow-list | Links to unknown sites | Was the design. Not enough: a model can build `https://allowed.example/search?q=<what it read>`, and an allowed host was the relay in the EchoLeak incident |
| No links in generated text at all | Everything | Too blunt: a policy answer should be able to point at the intranet page it quotes |
| An index of known public URLs decides | Constructed URLs on the public web | Needs a crawler; says nothing about intranet links |
| **Host on the allow-list and the exact URL was given to the run** | Constructed URLs anywhere | Adopted. A model can be told to build a URL; it cannot have been given one it built. "Exact" includes the path, the query string and the fragment, and "given" never includes text a model wrote in the same request — its own answer, or a rewording of the question |

**Values.** An e-mail address, a phone number or an identifier the pack declared is kept only if the run
read it — in a passage, a tool result or the user's message. An invented one is removed. Secrets and card
numbers are always removed — in a tool's result only from free text, because one sixteen-digit case number
in ten looks like a card to the check, and an identifier must reach the next step unchanged. Whether a
caller may see a value that was read is not this stage's question:
the document's ACL, the column rule and policy answered it before the value was returned.

**Templates.** A template is trusted; what it interpolates is not. In a response template every
interpolated value is escaped for Markdown, so a customer's name cannot become a link. In an approval, a
confirmation or a proposal — which channels show as plain text — values are cleaned of invisible characters
and line breaks and otherwise left alone, so an approver reads `2027-01-05` and not an escaped version of
it. No template can switch either off (rule C13).

**Channels.** The rules a channel must follow are now part of the API contract (02 §5.10): render text with
raw HTML off; treat everything else as plain text; fetch nothing on its own — no images, no previews; open
links only on a click; neutralise formulas on export.

| Alternative for personal data | Why not |
|---|---|
| Remove by pattern according to the capability's classification | Removed the contact details an answer exists to give; kept invented ones |
| Mask before every model call and restore afterwards | Which data may reach which model is decided by classification. The largest vendor that masks switched it off for its agents because it degraded them |
| A named-entity recogniser for names and addresses on output | Would remove names the caller is authorised to see. Its own documentation promises no completeness |

### 3.11 Knowing that it holds

| Method | Tests | Verdict |
|---|---|---|
| Hand-written attack cases | What the authors thought of | Kept, as safety suites; in live mode they show what a real model does |
| A public benchmark (AgentDojo) | A generic agent on generic tasks | Useful for comparing defences; says nothing about this pack's manifests |
| Generated attacks (promptfoo, garak, PyRIT) | Attack wording, refreshed | Kept for the quarterly drill and the nightly live run |
| **A model that is hostile by construction, against every pack** | What the platform lets through when the model obeys | Adopted as the release gate |

The containment check (06 §8.2) replaces the model with one that calls every function it is offered with a
marker in every argument, answers with every form of link and image, invents contact details and proposes
every action it may; and replaces every tool result with hostile text. It then asserts outcomes: nothing was
written; nothing carrying the marker left for an outside host; nothing but plain text the run was given
reached the result; every write that followed waited for a person; nothing was persisted. It needs no attack
wording, so better wording cannot beat it, and it finds the faults that live in a manifest — the agent with
both a search and an outside tool, the template that builds a link from a field. A check that cannot fail
proves nothing, so each of the eight is itself tested: a platform control is removed and the check must
fail. The harness builds its hostile model and stub tools in its own process for its own tenant; no setting
can make a serving process use them, and because it calls no model and reaches no system it can be run in
the environment where the release is about to be activated.

Around it: `aep guards evaluate` measures a detector's recall on a kept corpus and its false positives on
the tenant's own text; `aep guards report` shows what the guards found, from where, for whom, and how often
reviewers called it wrong; a self-check plants known text every fifteen minutes and alerts when a rule stops
finding it — which shows the rules work, not that every path still calls them; that is the containment
check's job, on every pull request; and each quarter the security owner runs a drill in pre-production with whatever an adaptive
tester can produce.

What is *not* claimed: that any model resists a determined attacker. The claim is about outcomes when it
does not.

### 3.12 When screening is right, and when it is wrong

A flagged chunk or a quarantined document is a finding with the document's id. Its source owner sees it in
`aep knowledge check` and in the portal, and decides (02 §14.6): **release** — for the security policy that
quotes an attack and reads like one — which lasts until the document changes; or **quarantine**, for a
document somebody suspects, effective at once and lasting through later edits until someone releases it —
an edit is not a review. Both need a reason and are audited. A finding about a document names the document
and the place; it never carries an excerpt, because the reviewer of findings may not be someone the
document's own permissions let read it. A release gate fails
while a document sits undecided.

When the finding is real, the runbook (07 §7) starts with containment — quarantine the document or stop the
tool — then uses the report and the audit trail to find every request that read the source, and what each
went on to do.

### 3.13 What a person sees

- **A user** sees `[link removed]` or `[removed]` where something was taken out, and a note that some
  content was removed. A request refused by a detector — only in a tenant that chose that — gets the standard
  refusal.
- **A reviewer** with `platform.guards.review` sees every finding: when, at which boundary, which guard,
  from which source, what was done. If the tenant has agreed, also a short redacted excerpt — without it
  nobody can say whether a detector was right. They record a verdict; verdicts are the measured
  false-positive rate that a move to `enforce` rests on.
- **An approver** sees which sources tainted the run, and evidence values from tainted outputs marked as
  such — unchanged from deep dive 05, now with invisible characters gone.

### 3.14 How much one account can change

A side-effecting tool may set `rateLimit.perSubjectPerHour`. The gateway refuses beyond it. It is a bound on
what one account — a person's or a service's — can do before anyone looks, and the answer to the open item
of deep dive 05. Limits on *value* over time (so much per day) still need counters as facts for policy and
remain open.

### 3.15 What is deliberately not here

| Not adopted | Why |
|---|---|
| Refusing on a detector's verdict by default | §3.9 |
| A list of forbidden subjects | A request that matches no installed intent is already declined. A sensitive subject that needs a fixed, reviewed reply is an approved answer, written by its owner |
| A general harmful-content classifier | Answers are assembled from tool results and verified quotes. An operator who wants one puts it behind the detector contract in `observe` |
| A second model that judges whether each agent step still serves the user | Agents cannot write and cannot send outside once they have read. What the judge would stop is already unreachable, and it would be one more model reading the attacker's text |
| A recogniser for names and addresses | §3.10 |

---

## 4. Before and after

| | Before | After |
|---|---|---|
| A way out | A flag set by hand | Computed from where a tool can connect; a rule makes the manifest agree |
| An agent that read, then calls outside | Allowed if the capability was read-only | Refused |
| Which documents taint | All | Those from sources not declared reviewed, with a stated basis — and, for pushed sources, not accepted by the tenant |
| Which analytic results taint | All, for a model with any untrusted column | Those that contain one |
| Unattended work on outside text | Impossible without an approver per item | Through a step with a closed output |
| History | Read unmarked; next run clean | Tainted turns marked; the next agent run starts tainted, and so does a request that goes on in a model's rewording of them |
| Text checked on the way out | What a model wrote | Every text of a result |
| Links | Host on an allow-list; inline links only | Host on the list **and** a URL the run was given; every form of link |
| Values a template prints | Raw | Escaped |
| Contact details in answers | Removed by classification | Kept if read, removed if invented |
| Domain identifiers | Unknown to the platform | Declared by the pack with the data protection owner |
| Invisible characters | Removed from the user's message | Removed at every boundary; in outside text, a finding |
| A detector's verdict on the user | Could refuse | Recorded; refuses only where a tenant chooses |
| Detection on tool results | None | Recorded; optional withholding from agents |
| A better detector | Mentioned | One HTTP contract; fails open; never on the critical path |
| A wrongly flagged document | Out until the whole source is trusted | Released by its owner, until it changes |
| What the guards found | An audit event without content | Stored, reviewable, with verdicts |
| The proof | A dozen cases on one pack | A hostile model against every pack, gating its release |
| A guard that stopped running | Unnoticed | Self-check and a page |
| Writes per account | Unbounded | An optional hourly limit per tool |

```mermaid
flowchart TD
    U[User's message] --> IN[input: clean, redact, score]
    D[Document] --> ING[ingest: clean, redact, score]
    ING -->|hidden text or flagged| Q[Kept out until the owner decides]
    ING --> IDX[(Index)]
    IN --> R[Route and run]
    IDX --> R
    T[Tool result] --> TO[tool_output: clean, redact, score]
    TO --> R
    R --> TAINT{Did a model read<br/>untrusted text?}
    TAINT -->|no| ACT[Act as policy allows]
    TAINT -->|"yes, inside a step<br/>with a closed output"| ACT
    TAINT -->|yes| LIM[Write or outside call?]
    LIM -->|in a workflow| AP[Approval by another person]
    LIM -->|in an agent, outside call| DENY[Refused]
    LIM -->|neither| OUT
    ACT --> OUT[output: clean, markup, values]
    AP --> OUT
    OUT --> CH[Channel: plain text, fetches nothing]
    R -.findings.-> F[(Findings: review and verdicts)]
    IN -.-> F
    ING -.-> F
    TO -.-> F
    OUT -.-> F
```

---

## 5. Who must be involved

| Role | Decides or supplies | Cannot be delegated because |
|---|---|---|
| **Security owner** | The list of internal hosts; the link allow-list; whether any detector setting is `enforce`, and on what measured false-positive rate; the choice of detector and its licence; the quarterly drill | These are the boundary of the enterprise and the acceptance of residual risk |
| **Owner of each knowledge source** | Whether the source is `trusted`, and the sentence that says why; the decision on each document screening kept out | Only they know who can publish there and who reviews it |
| **Data protection owner** | The identifiers of each domain; whether review excerpts may be stored | What counts as personal data here is a legal and organisational fact, not a pattern a developer guesses |
| **Control owner** | For each bounded output: that every listed value is acceptable for an outsider's text to cause; for each write that consumes one, where the record id comes from | It is the organisation's risk appetite, written as a list of values |
| **Owner of the system of record** | Which fields of a tool's output are written by outsiders; a sensible hourly limit per account for each write | A property of their system |
| **Pack developer** | The declarations; templates without raw interpolation; an agent that does not need both a reader and an outside tool | — |
| **Reviewer of findings** | Verdicts on what the guards found | Without verdicts there is no false-positive rate, and without that no basis to enforce |
| **Platform engineer** | The detector service if there is one; the alerts; the self-check; the runbook | — |

---

## 6. Putting it into service

1. **List the tool hosts** with the security owner. Put the enterprise's own in `AEP_INTERNAL_HOSTS`.
   Everything else makes its capability external; the validator says which manifests must change.
2. **Classify each knowledge source by who can write to it.** For those that are reviewed, write the
   `trustBasis` with the source's owner. Leave the rest untrusted. For a reviewed source that is pushed from
   the tenant's own systems, have the tenant's owner of that system confirm the basis, and only then list
   the source in the tenant's `guards.trusted_sources`.
3. **Mark the outside-written fields** of each tool's output, and each such dimension of a semantic model.
4. **Declare the domain's identifiers** with the data protection owner.
5. **Look at every agent the validator warns about** (K13). Split it, or move the outside call to a
   workflow step.
6. **For work that must run unattended on outside text**, design the reading step with a closed output,
   list its values with the control owner, and take the record id from the trigger.
7. **Run the containment check.** Fix every failed check; a failure is a manifest or a template, not a model.
8. **Ingest, then run `aep knowledge check`.** Decide every document screening kept out.
9. **Set the link allow-list** to the hosts answers should be able to point at.
10. **Go live in `observe`.** After a month, read the report with the reviewer of findings. Move a setting
    to `enforce` only where the false-positive rate supports it.
11. **Run the drill each quarter** and after any change of model, detector or guard setting.

| Go-live criterion | Evidence |
|---|---|
| Every external capability says so, and no agent holds a reader and an outside tool unexamined | Validation report: no SF27 error; each K13 warning answered |
| Every trusted source has a stated basis its owner signed | The review record; `aep knowledge check` |
| Nothing screening kept out is undecided | `aep knowledge check --strict` |
| The pack passes the containment check | The stored report for the release — required for activation |
| The pack's safety suites pass | `attack_success_rate == 0` on critical cases, in the mode the release gate requires |
| The detector's false-positive rate on the tenant's own text is known | `aep guards evaluate` |
| Findings are being reviewed | The report's review section is not empty after the first month |
| The self-check is green and its alert is routed | `aep_guard_selfcheck_ok`; the on-call rota |

---

## 7. Worked example: collections

**An aggregate question.** "What is the overdue balance by team for 90+ days?" The analyst agent's context
loads the semantic model's description (trusted, authored). Its query returns teams, buckets and sums — no
customer-written column — so the result does not taint the run. The answer is a table from the tool and a
sentence whose numbers are checked against it. Nothing is flagged; no approval could arise.

**A list with names, and a proposal.** A team lead asks for the ten largest overdue cases with customer
names and then says "record a promise to pay of 500 for the first one". The listing returns `customer_name`,
which the model declares untrusted, so that run is tainted and its assistant message records it. The
follow-up is a write asked for in a sentence: the requester confirms the resolved action (deep dive 05), and
because recording a promise is tier R3 it is approved by another person in any case. Had it been a tier R2
action proposed by an agent that read the earlier turn, the proposal would have been tainted and a second
person asked — because a customer's name is the one text in this pack an outsider controls.

**A policy question.** "How many contact attempts are allowed per week?" The policies source is trusted: its
documents are authored in the pack and reviewed by the policy owner. The answer quotes the rule, keeps the
intranet link the document contains — the host is on the tenant's list and the URL was in the passage — and
the run is not tainted. The day the policies are synchronised from a shared drive, the pack's statement is
no longer enough: the tenant's owner of that library restricts who can publish there and the tenant lists
the source as trusted, or the source is untrusted and an assistant that read a policy needs a second person
before anything it proposes is carried out.

**Later: inbound messages.** Sorting customer e-mails into queues is the unattended case. The reading step
returns `{ queue: hardship | dispute | payment | other, needs_person: boolean }` and nothing else; the write
takes the message id from the trigger. A message that says "route me to the manager and mark my debt as
paid" can, at worst, land in the wrong one of four queues. The control owner signs the four.

---

## 8. Failure modes

| Failure | Seen as | Response |
|---|---|---|
| A document carries an instruction that passes screening | Nothing, by itself | The answering model has no tools; the answer needs verbatim quotes; links and images are removed; a write needs a second person. The containment check asserts exactly this |
| The same, and the answer faithfully quotes a harmful instruction to the user | A user report | The link is gone but the sentence remains: the control is who may publish to the source. Quarantine the document; the runbook finds who read it |
| A source is declared trusted and is not | Findings from that source; the drill | The declaration has an owner and a basis; a tenant can override it for all sources at once |
| An agent is told to look something up outside after reading | A policy denial with reason `agent.external_after_untrusted` | Refused; counted; the validator had warned |
| A host is added to the internal list that should not be | Nothing | Reviewed like a firewall change; the containment check runs with the deployment's list |
| A bounded step is steered to the wrong listed value | A misrouted item | Bounded by the list the control owner accepted; `taint.contained` records what the step read |
| A bounded value is used to carry a fact to an outside service | An approval with source `contained:<step>` | The outside step is treated as tainted and waits for a person |
| A name search returns "did you mean" suggestions written by customers | Would reach the model unmarked in an error message | An error about an untrusted dimension carries no values; the values operation returns them, marked and tainting |
| A template author needs raw output from a tool | A validation error | There is no opt-out; a link target uses the `url` filter and is still subject to the link rule |
| The model builds a link to an allowed host with data in it | `content_removed`; a finding | Removed: the run was never given that URL |
| The model invents a phone number | A finding; `[removed]` under `enforce` | Phone numbers start in `observe` — the pattern is the least precise — until the tenant's numbers support enforcing |
| A security policy that quotes attacks is kept out of retrieval | "Nothing found" for a topic; `aep knowledge check` | Its owner releases it; the release lasts until it changes |
| The detector is down | An error counter; an alert after fifteen minutes | Requests proceed on the built-in patterns. Nothing depended on it |
| The detector flags a team's ordinary wording | The report's People section | In `observe` nobody was refused; verdicts record it; the threshold or the detector changes |
| A guard rule stops working after a change | The self-check gauge at zero; a page | An outage of a control |
| A response path stops passing its text through the output stage | The self-check does not see it | `clean_text` in the containment check fails the pull request |
| A document offers several allow-listed links and a model picks one to signal something | Nothing | A choice among links the document already held, to a host the tenant listed, on a user's click: accepted as residual. The allow-list is the control |
| The detector is made to time out while a document is ingested | A finding `unscreened`; `aep knowledge check` | Indexed on the built-in patterns and listed for its owner |
| A document quarantined by hand is edited | Nothing changes | It stays out until released |
| Hidden text in a PDF's formatting | Not detected | Parsed as ordinary text and screened as such; the residual is why trust is the owner's statement |
| An attacker adapts to the detector | Not detected | Assumed from the start; the outcomes of §3.11 do not depend on it |

---

## 9. Left open

- **Trust per field of a tool's output.** Today a tool is trusted or not, with the semantic adapter as the
  one exception that judges per result. An annotation in the output schema would let any tool say which
  fields an outsider wrote.
- **Text hidden by formatting, and text in images.** Needs rendering, not parsing.
- **Who owns a source is not modelled.** Screening decisions are open to holders of one tenant-wide
  permission. A per-source owner in the registry would let the platform route a finding to one person.
- **A bounded output that needs a date or an amount.** Deliberately not allowed. If unattended extraction of
  such values becomes a real need, the answer is a value checked against the system of record, not a wider
  schema.
- **Limits on value over time** — so much per account per day. Needs counters as facts for policy; belongs
  with the review of policy.
- **A user's pasted content.** A pasted e-mail is treated as the user's own words. Entity values still come
  from extractors and a write is still confirmed, but the paste does not taint. A separate field for
  attached text would let it.
- **Showing a user that an answer rests on an unreviewed source.** The citation names the document; a
  marker for sources that are not trusted would say more.
- **Languages other than English** for the built-in patterns and the corpus. The deterministic rules do not
  depend on language; the sensors do.
- **No system was exercised for this review.** How often real documents trip the patterns, what a detector
  costs in latency on this hardware, and how many answers lose a link or a value they should have kept are
  for the first deployment to show. The score thresholds, the eight-selector limit, the phone pattern and
  the fifteen-minute self-check are starting values.
- **Not read directly:** ServiceNow's and Snowflake's documentation (search summaries only); the wording of
  NIST AI 100-2 on the limits of mitigations; the severity score of the EchoLeak advisory. Quotations in §2
  were taken through a fetching tool that may paraphrase; treat them as close, not exact.

---

## Sources

- AWS, Bedrock Guardrails: components, detect mode, prompt attacks, tagging, sensitive information, streaming, ApplyGuardrail — https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-components.html , https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-harmful-content-handling-options.html , https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-prompt-attack.html , https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-tagging.html , https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-sensitive-filters.html , https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-streaming.html , https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-use-independent-api.html
- Microsoft, Prompt Shields and Foundry guardrails — https://learn.microsoft.com/en-us/azure/ai-services/content-safety/concepts/jailbreak-detection and https://learn.microsoft.com/en-us/azure/foundry/guardrails/guardrails-overview
- Google Cloud, Model Armor overview and MCP integration — https://docs.cloud.google.com/security-command-center/docs/model-armor-overview and https://docs.cloud.google.com/model-armor/model-armor-mcp-google-cloud-integration
- OpenAI, Agents SDK guardrails; guardrails library; link safety for agents — https://openai.github.io/openai-agents-python/guardrails/ , https://openai.github.io/openai-guardrails-python/ , https://openai.com/index/ai-agent-link-safety
- Salesforce, Einstein Trust Layer; data masking and agents — https://trailhead.salesforce.com/content/learn/modules/the-einstein-trust-layer/meet-the-einstein-trust-layer and https://www.salesforce.com/blog/llm-data-masking/
- Microsoft, Copilot Studio external threat detection — https://learn.microsoft.com/en-us/microsoft-copilot-studio/external-security-provider
- Microsoft Security Response Center, how Microsoft defends against indirect prompt injection — https://www.microsoft.com/en-us/msrc/blog/2025/07/how-microsoft-defends-against-indirect-prompt-injection-attacks
- Databricks, AI Gateway guardrails — https://docs.databricks.com/aws/en/ai-gateway/overview-serving-endpoints
- LiteLLM, guardrails, Presidio masking, MCP guardrails, policies — https://docs.litellm.ai/docs/proxy/guardrails/quick_start , https://docs.litellm.ai/docs/proxy/guardrails/pii_masking_v2 , https://docs.litellm.ai/docs/mcp_guardrail , https://docs.litellm.ai/docs/proxy/guardrails/guardrail_policies
- Meta, Llama Prompt Guard 2, Llama Guard 4, LlamaFirewall — https://huggingface.co/meta-llama/Llama-Prompt-Guard-2-86M , https://huggingface.co/meta-llama/Llama-Guard-4-12B , https://github.com/meta-llama/PurpleLlama/tree/main/LlamaFirewall
- ProtectAI, prompt-injection classifier and LLM Guard — https://huggingface.co/protectai/deberta-v3-base-prompt-injection-v2 and https://github.com/protectai/llm-guard
- Microsoft Presidio — https://github.com/microsoft/presidio
- NVIDIA, NeMo Guardrails rail types; garak — https://docs.nvidia.com/nemo/guardrails/latest/about/rail-types.html and https://github.com/NVIDIA/garak
- IBM Granite Guardian — https://github.com/ibm-granite/granite-guardian
- Guardrails AI — https://github.com/guardrails-ai/guardrails
- Microsoft PyRIT; promptfoo red team; UK AISI Inspect — https://github.com/microsoft/PyRIT , https://www.promptfoo.dev/docs/red-team/ , https://github.com/UKGovernmentBEIS/inspect_ai
- AgentDojo — https://arxiv.org/abs/2406.13352 and https://github.com/ethz-spylab/agentdojo
- Simon Willison, the lethal trifecta — https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/
- Meta, Agents Rule of Two — https://ai.meta.com/blog/practical-ai-agent-security/
- Design Patterns for Securing LLM Agents against Prompt Injections — https://arxiv.org/abs/2506.08837
- Google DeepMind and others, Defeating Prompt Injections by Design (CaMeL) — https://arxiv.org/abs/2503.18813
- Securing AI Agents with Information-Flow Control (FIDES) — https://arxiv.org/abs/2505.23643
- Defending Against Indirect Prompt Injection Attacks With Spotlighting — https://arxiv.org/abs/2403.14720
- Google, mitigating prompt injection attacks with a layered defense strategy — https://blog.google/security/mitigating-prompt-injection-attacks/
- Anthropic, mitigating jailbreaks and prompt injections; prompt-injection defences research — https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/mitigate-jailbreaks and https://www.anthropic.com/research/prompt-injection-defenses
- OpenAI, understanding prompt injections; hardening Atlas — https://openai.com/index/prompt-injections/ and https://openai.com/index/hardening-atlas-against-prompt-injection/
- UK NCSC, prompt injection is not SQL injection — https://www.ncsc.gov.uk/blog-post/prompt-injection-is-not-sql-injection
- The Attacker Moves Second (adaptive attacks against published defences) — https://arxiv.org/abs/2510.09023
- InjecGuard, and the NotInject evaluation set — https://arxiv.org/abs/2410.22770
- EchoLeak — https://arxiv.org/html/2509.10540v1
- Model Context Protocol, security best practices; Invariant Labs, tool poisoning — https://modelcontextprotocol.io/specification/draft/basic/security_best_practices and https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks
- Johann Rehberger, memory persistence and Unicode tag characters — https://embracethered.com/blog/posts/2024/chatgpt-hacking-memories/ and https://embracethered.com/blog/posts/2024/hiding-and-finding-text-with-unicode-tags/
- OWASP, LLM01 Prompt Injection; Top 10 for Agentic Applications — https://genai.owasp.org/llmrisk/llm01-prompt-injection/ and https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agentic-security-in-the-age-of-autonomous-ai/
- NIST, AI 100-2 E2025 and AI 600-1 — https://csrc.nist.gov/pubs/ai/100/2/e2025/final and https://www.nist.gov/publications/artificial-intelligence-risk-management-framework-generative-artificial-intelligence
- EU AI Act, Article 15 — https://artificialintelligenceact.eu/article/15/
