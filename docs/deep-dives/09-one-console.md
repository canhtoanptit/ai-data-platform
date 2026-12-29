# Deep dive 09 — One console: where the people around the assistant do their work

Eight deep dives designed what the platform does. Each of them ended by naming someone who must do
something: an approver who decides, an expert who reviews, a second administrator who confirms, an owner
who reads a figure, an auditor who asks for evidence, a reviewer who signs off a release. This one asks
where those people do it. It counts the people and their tasks, compares the design with the consoles of
the commercial platforms and of the open-source systems the platform is built from, with current practice
for browser applications, with what is known about people who oversee automated systems, and with what the
law and the accessibility standards ask. It lays out the alternatives for every sub-step and records what
changed in the design as a result.

- **Reviewed:** 2026-12-25, against vendor documentation, project documentation, licence files, two
  internet standards, security disclosures, design-system guidance, research papers, and the text of
  regulations as far as it could be reached (sources at the end). Pages were read on that day, many through
  a tool that summarises. Twenty-two items the decisions rest on — the standard's wording on where
  tokens belong, what each open-source console allows in its free edition, licences, the vendors' own
  descriptions — were then checked a second time against the page itself. Eighteen were confirmed, several
  of them narrower than first recorded (for example Keycloak's `max_age` sentence, which sits in one
  section of the guide, and Grafana's basic roles, which are five, not three). Two were confirmed in part:
  Microsoft's "control plane" wording is on the product page and not on the Learn page, and of the two
  Microsoft approval features only one is marked preview. One was contradicted in part: the Backstage
  "10 % average" is "many companies stuck", not a measured average. One was mixed: the low-code
  builders' limits are confirmed at the level of the plan, and ToolJet's only for its cloud plans. All are
  stated here as they were found. Where a claim was seen
  only in a summary or a secondary source it is marked *reported*, and the last section lists what could
  not be confirmed.
- **Scope:** English only. Every task a person performs around the assistant — asking, confirming,
  approving, reviewing, owning a use case, administering a tenant, auditing, releasing, operating — and
  the screen, the sign-in and the notice each needs. What the platform decides was designed in deep dives
  01 to 08 and is not reopened, with one exception: what a reviewer of answers is shown before giving a
  verdict (deep dive 08), which this review changes.
- **Decision record:** [ADR-026](../decisions/ADR-026-one-console.md), amending
  [ADR-025](../decisions/ADR-025-quality-operating-model.md).
- **Authoritative design after this review:** [01 §1.1, §3.2 and §9](../platform/01-architecture.md),
  [02 §3.3, §5.8, §5.10, §5.11, §6, §12.3, §13.6, §15, §16.2, §17.3, §19, §21.1 and §21.3](../platform/02-contracts.md),
  [03 §8 and §11](../platform/03-data-model.md),
  [04 §2.1, §2.3, §2.4, §4.3, §4.7, §5.3, §9.6, §9.9 and §12](../platform/04-security-governance.md),
  [05 §1](../platform/05-runtime-design.md),
  [06 §6.7, §7 and §8](../platform/06-observability-evaluation.md),
  [07 §2 to §7](../platform/07-deployment-operations.md),
  [08 §2 and §9](../platform/08-domain-pack-sdk.md),
  [usecases/01](../usecases/01-sample-pack.md) and [usecases/02 §1, §11 and §13](../usecases/02-collections-pack.md).
- **Work packages affected:** the new milestone [M11](../implementation/M11-console.md) — WP-11.1 to
  WP-11.8 — and WP-0.1, WP-0.2, WP-2.1, WP-5.1, WP-5.7, WP-6.10, WP-7.2, WP-7.3, WP-7.9, WP-7.10, WP-8.2,
  WP-9.6, WP-9.7, WP-10.2 and WP-10.4.

---

## 1. Findings in brief

The platform had an interface for nearly everything and a screen for almost nothing. The screens it did
have were specified inside one use case, and several of its controls depended on a person typing their
own name on a command line.

| # | Finding | Why it matters | What changed |
|---|---|---|---|
| 1 | The platform's own screens — the assistant, approvals, review of answers, guard findings — were specified inside the collections use case's portal | A second use case would build them again. The safeguards inside them would be tested once per use case, or not at all | One console that belongs to the platform. The use case's portal keeps only what the use case alone has (§3.2, §3.14) |
| 2 | Of eight kinds of person with work to do, four had no screen for it: the tenant's administrators, including the second person who confirms a change; the auditor; the use case's owner; and the operator who reviews a release. The expert had a screen for answers and for documents held by screening, and none for the questions the assistant did not understand | A control that nobody can reach is a control on paper. A change waiting for a second person lapsed after three days without anyone being told | A page for each task, and a first page that lists what waits for the person signed in (§3.1, §3.11, §3.12) |
| 3 | Several decisions were commands: approving a changed baseline, exporting reviewed answers, the evidence an auditor asks for. A command line runs with the deployment's credentials, and the name in its `--actor` is typed | The audit trail recorded a claim, not a person. And people who are not engineers were expected to run them | What a person decides is an endpoint under their own sign-in; the command remains for machines and emergencies (§3.4) |
| 4 | Of the consoles of the subsystems read, none is documented as ready for a tenant's own people in its free edition; three could be configured towards it, each with its own copy of who may see what | "Use the tools' own screens" would have put several tenants' data behind access rules the platform does not control | Those consoles are linked, for operators and for whoever the deployment allows, and never embedded (§3.2, §3.12) |
| 5 | The one specified application kept sign-in tokens in the browser. The standard published this year calls that "not recommended" for business applications and a server-side holder "strongly recommended" | The console renders text a model wrote. A script that got into such a page could take the tokens with it | A small server holds the tokens; the browser holds a cookie that script cannot read (§3.5) |
| 6 | Nothing was decided about the page itself: what it may load, whether it may be framed, how long a session lasts, how signing out works | Disclosed leaks from assistants of this kind went through rendered links and images; in three of those read, a policy that allowed a vendor's own domain or proxy was bypassed | One renderer for all text the platform did not write; a policy that allows the console's own origin and nothing else; session limits; sign-out that reaches the identity provider and back (§3.5, §3.6) |
| 7 | Which actions need a recent sign-in was stated two ways, and the portal met the refusal only after the person had filled the form, then replayed their decision | Inconsistent enforcement; and a replayed decision is a decision nobody looked at twice | One table in the interface's contract; the console asks before the form and replays nothing (§3.5) |
| 8 | Only approvals produced a notification | Held changes, documents kept out by screening, the weekly review and releases waiting for a reviewer all depended on someone remembering to look | Three kinds of notice and one alert. Each carries a link and no content; nothing is decided from a message (§3.7) |
| 9 | A reviewer of answers saw why an item was in the queue — the judge failed it, the user disliked it — before giving a verdict | The quality figure and each judge's measured worth are computed from those verdicts. A reviewer who has been told the judge's view is not an independent measure of the judge | The reviewer judges first; the reasons, the rating and the judges' results are withheld until the verdict is final, or until the reviewer asks to see them, after which the verdict cannot change (§3.8) |
| 10 | The use case's owner was accountable for the quality figure and had no permission to read it | The weekly review of deep dive 08 could not be chaired by the person it names | A permission for figures without content, `platform.insights.read`, and a Quality page (§3.10) |
| 11 | The interface lacked what a screen needs: a list of releases waiting, evaluation runs, each judge's validation, model profiles, a way to find a request, a list of sources its owner may read | Each of these existed in a table, a metric or a command, and nowhere a person could look | Endpoints for each, available to every client (§3.4) |
| 12 | No requirement of any kind on whether people can use the screens | The reviewers and approvers are employees who cannot choose another tool | Accessibility to WCAG 2.2 level AA is a condition of release, tested on the finished pages (§3.13) |
| 13 | The pack layout named a file for "portal contributions" that was never defined | An undefined extension point gets filled by whoever needs it first | Removed. A use case adds capabilities, not pages (§3.14) |
| 14 | Three decision records deferred a question "until a console exists": letting curators edit examples, synonyms and verified queries live | The condition is now met and the question would otherwise stay open | Answered: still no. They are a pack's content and travel by release (§3.16) |

Three things the review confirmed and left alone: the public interface, with its permission checks, as the
only authority — the console adds none; the rules of 02 §5.10 for what any channel may do with a result,
which the console now implements once; and notifications that link and never carry content.

---

## 2. What leading platforms do

All facts below are as of 25 December 2026. "Read" means the page text was processed in this work; where a fetch tool returned a digest and not the raw page, the evidence note says so. Items seen only in search summaries are marked "reported, not read". Nothing here is legal advice.

### 2.1 What was compared

Nine commercial platforms were compared for the surfaces they give to reviewers, approvers, owners and administrators. Eight open-source or source-available subsystems were compared for what their own consoles allow in the free edition. Standards, browser documentation and disclosed security incidents were read for the browser side. Design-practice sources and oversight studies were read for the human side.

| Group | Why it was looked at | How well it could be read |
|---|---|---|
| Databricks, Snowflake, Microsoft, Glean | Consoles for agents, review and monitoring | Read on the page; key claims re-checked against the raw pages (Databricks, Snowflake, Microsoft, Glean) |
| Google, AWS, Salesforce, ServiceNow, IBM | Same question | Partly: some pages read through a digest, several blocked or returned nothing (Salesforce developer docs, ServiceNow product page, Amazon Q Business admin page); some items from search summaries |
| Keycloak, Grafana, Temporal, LiteLLM, Cube, Langfuse, Opik, MLflow | The subsystems the platform is built from | Read on the page for licence, sign-in and paid-edition limits; framing and deep-link behaviour mostly not read |
| Backstage, Appsmith, Budibase, ToolJet, Refine, react-admin, Streamlit, Django admin, Label Studio, Argilla, Chainlit and others | Ways to build one console | Read on the page for licence and edition limits (Backstage, Refine, react-admin, Appsmith, Budibase, ToolJet, Label Studio, Argilla, Chainlit); the rest through a digest |
| RFC 10017, RFC 9470, Keycloak documentation, OWASP ASVS 5.0 and LLM Top 10, MDN, Chrome | Tokens, cookies, framing, output handling | RFCs and Keycloak read on the raw page; ASVS read from the master branch (tag not confirmed); RFC 9700 and the OWASP CSRF guidance not read |
| Disclosures of leaks through rendered model output | What a console that renders answers must defend against | Read on the discloser's page for four cases; one case read as an academic paper only; others in search summaries |
| CNCF, Google SRE book, Team Topologies, GOV.UK, Carbon, Cloudscape, Linear, GitHub, Teleport, Slack, Microsoft | Console design practice and approving from chat | Read through a digest, with short quotes |
| Oversight studies and guidance (Goddard, Buçinca, Poly, Ancker, Akhawe and Felt, Anthropic, DORA, NIST and others) | Evidence on rubber-stamping and review tools | Full text for some, abstract only for others, as marked in 2.6 |
| EU AI Act, Digital Omnibus, WCAG 2.2, accessibility law | What binds a console and what it must meet | AI Act text read in a reproduction, not on EUR-Lex; the amending regulation read only through law-firm summaries and the Parliament's first-reading text; EUR-Lex was blocked |

### 2.2 The commercial platforms

| Vendor | Surfaces and who each is for | Review by non-engineers | Where an approver acts | Who may see content | What the business owner gets | Lifecycle gate shown in the UI |
|---|---|---|---|---|---|---|
| Databricks | Workspace (Review App, Genie, MLflow Traces tab) for builders, experts and managers; account console for account administrators | Review App: experts label traces or chat with the agent. Reviewers need account provisioning, a workspace entitlement, a Databricks SQL entitlement and CAN_EDIT on the experiment; the Chat UI also needs CAN_QUERY on the serving endpoint and does not support agents on Databricks Apps | None found | Genie: "Data access is always evaluated using each end user's own Unity Catalog permissions". Private conversations: managers see prompts but not the full conversation (digest) | Genie Monitor tab (Q&A filterable by time, rating, user, status) and a weekly digest (digest) | Genie Agent readiness: at least five benchmark questions and the latest full run at least 80 % correct. Shown as guidance on how close the agent is to being ready to share; no statement found that sharing is blocked until Ready |
| Snowflake | Snowsight Observability pane for Cortex Agents; CoWork (renamed from Snowflake Intelligence in June 2026, reported not read on the vendor's page); Trust Center for security | None found; feedback is stored as events, no reviewer screen read | None found | A named privilege, READ UNREDACTED AI OBSERVABILITY EVENTS TABLE, gates full tool inputs and outputs, conversation text and feedback text. Without it a role reads metadata (tool names, token use, latency, model, error severity). MONITOR on the agent is also needed | Observability pane (threads, feedback, versions), metadata level unless the privilege is granted | None found |
| Microsoft | Agent 365 (registry and agent map in the Microsoft 365 admin centre); Copilot Studio Monitor; Foundry; Entra, Purview and Defender as separate products | Foundry: reviewers use the agent Preview chat web app and a Feedback control, with Foundry User on the project plus Reader on the account (preview items, digest) | Multistage approvals in agent flows (preview): Teams approvals app, Outlook or Power Automate portal. Request for information: Outlook only, within the tenant; no preview banner on the current article, no general-availability statement found | Copilot Studio transcripts need Analytics Viewer plus Bot Transcript Viewer; session detail kept 28 days. Foundry traces need a Log Analytics reader role and "can capture sensitive information" (digest) | Copilot Studio Monitor: users, outcomes, satisfaction, themes, cost (digest) | Agent 365 overview, as read in digest: "review and approve agents before you publish them" |
| Google | Gemini Enterprise Agent Platform console (registry, gateway, policies, audit logs), Gemini Enterprise admin, Workspace admin, Studio for business users (renamed from Vertex AI in April 2026, reported) | None found | Agent gallery: users "Request access", an administrator reviews; this governs access to an agent, not actions | Agent Runtime tracing leaves out prompts and responses unless content capture is switched on; Data Access audit logs are off by default (digest) | Gemini Enterprise analytics: not confirmed | The governance recipe "doesn't describe a formal approval workflow for agents" (digest) |
| AWS | AgentCore console (Overview, Sessions, Traces, Spans); Bedrock human-evaluation worker portal; AWS Quick (formerly Amazon Quick Suite) | Bedrock model evaluation: work team of up to 50 workers in a worker portal; builder must notify workers of later jobs. No human-review screen for AgentCore evaluations found | None found. Registry curator approval of agents (draft, pending, approved): reported, not read | Content visibility and permissions on the AgentCore pages: not stated | Same data as the CloudWatch generative AI observability page | Registry approval: reported, not read |
| Salesforce | Agentforce Studio and Observability; Testing Center | Testing Center is run by builders (2024 press release) | Not confirmed | Session traces stored in Data 360 (vendor news page) | Agent Analytics and Health Monitoring, described as "single mission control" (vendor marketing) | Quality gates in the command line that block deployment: reported, not read |
| ServiceNow | AI Control Tower (renamed Super Intelligence Control Tower, reported); AI Agent Studio | None found | AI Steward approves AI systems, MCP servers and models; these controls are "off by default". This is approval of assets, not of runtime actions | Not stated in pages read | Agent Studio analytics dashboard (thin page) | Asset approval as above |
| Glean | One admin console with delegated roles (Agent Creator, Agent Moderator, Departmental Agent Moderator) | None found; votes by users | Moderators review and publish a staged agent version (publish approval modes are configurable) | Insights > Agents does not show individual feedback and offers "masked trace-linked diagnostics"; conversation text not described | Insights > Agents: adoption, runs by outcome, vote trend | Publish approval by moderators |
| IBM | watsonx.governance with a common dashboard | Roles include validator and risk officer | Risk officer approval of use cases | Audit not described | AI use case inventory (factsheets) | Approval workflows (OpenPages) |

What matters in this table:

- Several consoles sit behind one registry or one view. Microsoft's Learn page says Agent 365 gives "one view of the agents in your organization" and that IT, security and business teams "see the same information, each in the tools they already use". The Learn page does not use the words "control plane"; the product page does ("The Control Plane for Agents"). Entra, Purview and Defender are listed as separate products. Google's overview, read in a digest, names administrators of the Gemini platform console, of Gemini Enterprise and of Google Workspace, as well as developers and business users.
- Reviewers are people with platform identities. Databricks and Microsoft grant review through workspace or project entitlements; no separate per-seat licence appears in the pages read. AWS is the exception of those read: Bedrock workers use a portal reached by a URL the builder sends.
- Content is gated apart from metadata at several of the vendors read. Snowflake names a privilege for it; Copilot Studio needs a second role for transcripts; Google leaves content capture and Data Access audit logs off by default; Foundry warns that tracing "can capture sensitive information".
- An approver of runtime actions in a vendor console was found only at Microsoft (preview, in Teams, Outlook or the Power Automate portal). ServiceNow (and, as reported and not read, the AWS registry) approve assets, not actions.
- Business owners get a monitoring page per agent in at least Databricks, Snowflake, Microsoft, Glean and Salesforce; what they may see of conversation content differs and is often not stated.
- Lifecycle gates in a UI were read at Databricks (benchmark threshold, as a guide), Glean (publish approval) and ServiceNow (asset approval). Microsoft's wording is from a digest. Others are reported, not read.
- Renames are frequent: Snowflake Intelligence to CoWork, Genie "space" to Genie Agent, Azure AI Foundry to Microsoft Foundry, Vertex AI to Gemini Enterprise Agent Platform, Amazon Quick Suite to AWS Quick. Several of these are from search summaries.
- Databricks documentation moved: the older review-app URL now serves a short page, and "Reviews", which route items to reviewers one at a time, are recommended for new workflows over labelling sessions.

Implication: of the vendors read, review and monitoring are separate screens from administration, and at several of them content visibility is its own permission; a console for non-engineers has precedent for the first and for the second, and little precedent was found for approving runtime actions.

### 2.3 The consoles of the open-source stack

| Tool | Licence | Sign-in with an outside identity provider in the free edition | Can a tenant's person be confined to their tenant | Framing and embedding | Held for a paid edition |
|---|---|---|---|---|---|
| Keycloak 26.8.4 (21 Dec 2026) | Apache-2.0 | It is the identity provider; admin console is per realm | Per realm; fine-grained admin permissions v2 listed as supported. Release notes (as returned by the fetch tool, to re-check) report delegated-admin fixes in 26.8.1 and 26.8.4 | Reported, not read: realm headers set X-Frame-Options and a content security policy | None seen; no commercial edition seen |
| Grafana 13.4.1 (22 Dec 2026) | AGPL-3.0 | OAuth and auth-proxy sign-in documented; role mapping settings not marked Enterprise on the page, edition not stated | Organisations isolate dashboards, folders and data sources; users and configuration are shared. Free edition has basic roles (Grafana administrator, Organisation administrator, Editor, Viewer, None) | `allow_embedding` default false, so X-Frame-Options: deny is sent. `cookie_samesite` default lax, and OAuth or SAML sign-in needs lax (digest) | Fixed and custom roles (RBAC) are Enterprise and Cloud; team sync via OAuth marked Enterprise |
| Temporal (Web UI and server) | MIT | Yes, OIDC for the Web UI; it "controls who can access the Web UI, not authorization against the Temporal Service" | Claims of the form `<namespace>:<permission>` exist, but the UI needs `temporal-system:read`, which lets the person read every namespace unless a custom authoriser is written. With no authoriser configured, the server's default "allows every API request"; a built-in role-based `default` authoriser exists but takes effect only when configured | No statement found | Cloud account features; none seen for self-hosted |
| LiteLLM proxy | MIT except the `enterprise/` directory | SSO free up to 5 users from v1.76.0; beyond that an enterprise licence | Teams, keys and budgets exist as objects; what a team member sees in the UI was not read. "Org and team admins" are listed as Enterprise | Not documented on pages read | SSO and SCIM, audit logs, org and team admins, per-team logging, IP allow-lists. The Admin UI page footer lists spend tracking and guardrails as Enterprise while the Enterprise page lists spend tracking as open source |
| Cube Core | Apache-2.0 (repository default) | No UI sign-in: the Playground runs only in development mode, "an authentication bypass" | Access control is in the API (security context, row-level policies), not in a UI | Not applicable | Explore, Workbooks and saved explorations are Cube Cloud (digest) |
| Langfuse | MIT except `ee` folders | Yes, SSO including enterprise providers, enforcement and organisation-level roles | One organisation per tenant is the free route. Without project-level roles an organisation role applies across its projects | No documentation found | Project-level roles, data retention, server-side masking, audit logs, SCIM, management APIs |
| Opik | Apache-2.0 | No: self-hosted gives all features "without user management features" | None; the open-source REST API took no authentication headers | Not found | Single sign-on and workspace administration: reported, not read |
| MLflow 3.19.0 (21 Dec 2026) | Apache-2.0 | By a community plugin (mlflow-oidc-auth) or a reverse proxy; basic authentication with per-object permissions is built in | Permissions on experiments, models, scorers and (from 3.17.0, reported) traces; default READ for everyone; workspaces in 3.13.0 release notes, stability not confirmed | `--x-frame-options` default SAMEORIGIN: reported, not read | None read; the Role-Based Access Control page returned 403 and was not checked |

Keycloak's admin and account consoles are built on PatternFly 6 (read in the repository's package files, not in the documentation); PatternFly's React library is MIT-licensed.

Of the tools read, none is documented as ready to give a tenant's person a confined view with no further work. Langfuse (organisation per tenant), Grafana (organisation per tenant) and MLflow (permissions) have a documented mechanism that could be configured for it; Temporal's stock UI reads across namespaces; Keycloak's admin console is the identity system itself; LiteLLM's tenant scoping was not read; Cube's Playground is not for production; Opik's open-source edition has no sign-in. Whether any of the first three is safe for a tenant's people was not tested. The other subsystems checked (Dagster, Airbyte, Flowise, Coder, OpenMetadata) were read mostly in search summaries and are left out of the table.

Options for building one console, with what was read:

| Option | What was read | One-line verdict from the evidence |
|---|---|---|
| Backstage | "An open source framework for building developer portals" (Backstage's own page). Spotify's adoption page says about 50 % of Spotifiers use it monthly and a central team "owns your Backstage deployment and treats it like a product". Plugins for Dagster, Airbyte, OpenMetadata, Langfuse and MLflow were not found on the first, truncated page of the directory | Built for developers and run by a central team; a fit for non-engineers is not shown by anything read |
| Grafana as a shell | Free edition has basic roles only (see table). Canvas button elements "support triggering basic, unauthenticated API calls" and the canvas element is being moved to a plugin (removal of the core plugin planned for 14.0). Shared public dashboards are read-only | Reading views are supported; a governed write was not found |
| Low-code builders | Appsmith free plan: up to 5 users on cloud, Google SSO, three standard roles; OIDC and SAML pages carry an Enterprise badge; audit logs in Business. Budibase Community: unlimited users, standard SSO and RBAC; audit logs and enforceable SSO not in Community. ToolJet: SSO and audit logs not in the Free, Basic and Pro cloud plans; the self-hosted Community column was not visible | Sign-in and audit features are paywalled to varying degrees; ToolJet's self-hosted limits are not read |
| Admin frameworks | Refine is MIT. react-admin is MIT; its Enterprise Edition (private modules, from 145 EUR a month) holds Role Based Access Control and Audit Log. Django admin's own documentation: "limited to an organization's internal management tool. It's not intended for building your entire front end around" | Headless and MIT at the core; you build each screen, and react-admin's RBAC and audit are paid |
| Python-native kits | Streamlit: `st.login()` OIDC, "supports authentication, but not authorization", no roles. NiceGUI and Reflex: no role or audit features read | Authentication without authorisation in the one read in detail |
| Annotation tools | Label Studio: SSO is Enterprise only; basic roles in Starter Cloud and Enterprise; customisable permissions Enterprise only. Argilla: not archived, but "we won't be adding new features going forward"; last release v2.8.0, 11 March 2025. Chainlit: repository "archived by the owner on Oct 15, 2026", and community-maintained since 1 May 2025 | Free-edition limits (Label Studio) and maintenance status (Argilla, Chainlit) are documented |

Implication: the free editions read mostly lack either outside sign-in, tenant scoping or both, so reuse of their screens for a tenant's own people rests on configuration and proxying that the pages read do not describe in full.

### 2.4 Browser practice for a console

**Tokens.** RFC 10017, "OAuth 2.0 for Browser-Based Applications", is published (Best Current Practice, BCP 212, August 2026; Parecki, De Ryck, Waite). Its reference list also gives "BCP 212" for RFC 8252; the BCP index was not checked. A backend for frontend (BFF) is a server component that holds the tokens and gives the browser only a session cookie. The RFC covers three architectures. The ranking is not one sentence but three, in the summaries of each architecture:

- BFF (6.1.4.3): "This architecture is strongly recommended for business applications, sensitive applications, and applications that handle personal data."
- Token-mediating backend (6.2.4.4): its security properties "lie somewhere between using a BFF and running a browser-only application"; "Only when the use cases or system requirements would prevent the use of a proxying BFF should the token-mediating backend be considered over a full BFF."
- Browser-based client holding tokens (6.3.4.3): "This architecture is not recommended for business applications, sensitive applications, and applications that handle personal data."

On storage, the RFC says local storage is "easier to access from malicious JavaScript than more isolated storage areas, such as a Web Worker", and that even isolated storage "does not prevent the attacker from running a new flow to obtain a fresh set of tokens". Cookies written by JavaScript are "NOT RECOMMENDED". The service-worker pattern "is not recommended". For BFF cookies, the RFC (read in part) requires Secure and HttpOnly and recommends SameSite=Strict, with cross-site request forgery to be handled.

**Step-up.** Step-up means asking for a stronger or fresher sign-in before a sensitive action. RFC 9470 adds the error value `insufficient_user_authentication` for a resource server to challenge a client, with `acr_values` (acceptable authentication context classes) and `max_age` (allowable seconds since the last active authentication). A client "SHOULD parse" these and use them in a new authorisation request. Keycloak supports step-up by mapping context class values to numeric levels and requesting them through the `claims` parameter (feature `step-up-authentication:v1`, supported). Its documented `max_age` or `prompt=login` re-authentication sentence sits in the required-action section, where a longer `max_age` "is not supported"; step-up is "only available for browser-based flows". Keycloak supports DPoP (proof of possession for tokens) officially from 26.4 and passkeys from 26.4 (not enabled by default). Back-channel logout is documented, thinly.

**Cookies and framing in 2026 browsers.** Chrome's October 2025 statement says it "will maintain our current approach to offering users third-party cookie choice"; no 2026 reversal was found. Safari and Firefox block or partition third-party cookies by default (MDN). The Storage Access API needs a user gesture, and Safari grants lapse after 30 days unused. CHIPS (the `Partitioned` cookie attribute) works per top-level site. Trusted Types, a browser control on script-injection sinks, is in Chrome 83, Firefox 148 and Safari 26.0 (caniuse data). Grafana's own settings tie its cookie to lax for OAuth sign-in and deny framing by default. ASVS 5.0.0 (from the master branch; tag not confirmed) lists `frame-ancestors` on every response as 3.4.6 (level 2). That an embedded tool in an iframe therefore needs relaxed framing and same-site cookies is an inference from these sources, not a statement in them.

**Leaks through rendered model output.** The disclosures read on the discloser's own page:

- ChatGPT, Johann Rehberger, 16 May 2023: data sent out through image markdown; he was told "image markdown injection is a feature" and no change was planned then.
- Google Bard, Rehberger, 3 November 2023: markdown image to a googleusercontent.com endpoint passed the content security policy (CSP, a header listing what a page may load); reported 19 September, fixed 19 October 2023.
- Slack AI, PromptArmor, 20 August 2024: a markdown link carrying an API key; Slack first said "This is intended behavior".
- GitHub Copilot Chat, "CamoLeak", Legit Security, 30 September 2025: pre-signed image-proxy URLs used as a channel past CSP; fixed by disabling image rendering in Copilot Chat.
- Microsoft 365 Copilot, "EchoLeak", CVE-2025-32711: read as an academic paper's abstract (reference-style markdown to avoid link redaction, auto-fetched images, a Teams proxy allowed by CSP); Microsoft and Aim Security pages were not read, and the server-side fix is reported, not read.
- Reported, not read: Copilot Chat of June 2024 and the Checkmarx note on Gemini.

In three of the cases read (Bard, CamoLeak and, from its abstract, EchoLeak), a CSP that allowed the vendor's own proxy or domains was bypassed; no CSP bypass is described in the other two as read. OWASP LLM05:2025 says to treat the model "as any other user", to "encode model output", and to "employ strict Content Security Policies".

**OWASP ASVS 5.0 (numbers read from the master branch; the release tag was not confirmed).**

- 1.3.1 (L1): sanitise untrusted HTML with a well-known library. 1.3.5 (L2): sanitise or disable user-supplied Markdown.
- 3.2.2 (L1): render text with safe DOM methods. 3.4.3 (L2): CSP with `object-src 'none'` and `base-uri 'none'`. 3.4.6 (L2): `frame-ancestors` on every response.
- 3.3.1 to 3.3.5: cookie attributes, including the `__Host-` prefix, Secure, SameSite and HttpOnly.
- 7.4.5: administrators can end sessions. 7.5.1 (L2): full re-authentication before changing sensitive account attributes. 7.5.3 (L3): an additional factor before highly sensitive transactions.
- Chapter 6 has no step-up requirement, and chapter 8 (authorisation) was not read for step-up items. The OWASP LLM Top 10 entry is LLM05:2025, Improper Output Handling.

Implication: a console that renders answers and holds sign-in state has published standards for where tokens live and how output is rendered; RFC 10017 strongly recommends a server-side holder for business applications and does not recommend a browser-only one for them.

### 2.5 Console design practice

**Single pane of glass.** For: the CNCF Platforms white paper says a platform "should offer its capabilities through consistent interfaces" and lists "web portals" as one capability domain beside APIs and command lines. Against: the Google SRE book says blending monitoring with profiling, log analysis and other tools produces "overly complex and fragile systems" and prefers distinct systems with simple integration points such as web APIs. Team Topologies says most internal platforms "become bloated monstrosities". The CNCF maturity model's top level for interfaces is "transparently integrated into the tools and processes that teams already use", not replacement of them. A claim attributed to Charity Majors (single pane of glass as an older-generation goal) and a Grafana homepage phrase were not read and are reported only.

**Developer portals and Backstage adoption.** Backstage describes itself as "an open source framework for building developer portals". Two figures circulate. The primary statement of both is one sponsored article (The New Stack, 5 September 2023, by Jennifer Riggins, sponsored by Humanitec, interviewing Helen Greul of Spotify): that Greul "reckons 99%" of Spotify's development team adopted Backstage after about a year, which is one person's estimate; and that she "admitted that many other companies ... are stuck trying to get past the 10% adoption rate", which is a statement about "many companies stuck", not a measured average. No Spotify post or talk carrying either figure was found. A TechTarget article of 7 November 2023, read through a digest, says Spotify officials "estimated that the average Backstage adoption rate is 10%" without naming a speaker; this wording differs from the New Stack text and is not reconciled here. Thoughtworks Radar moved Backstage to Adopt in October 2022; the entry is not on the current edition. Gartner, quoted by a vendor (Cortex), says organisations misconstrue Backstage "as a ready-to-use portal that requires no additional work".

**Task-based design.** Greg Young's argument is that a CRUD screen makes the user "deduce" intent while a task screen (for example "deactivate", asking why) captures it. The GOV.UK task list is for "long, complex services" and not for fixed-order ones. Carbon hides an element when the user lacks permission and disables it when the block is temporary (a reason beside a disabled control was seen only in search summaries of other sites); its empty-state pattern lists "a permissions issue" as a type. Cloudscape reserves additional confirmation for "high severity deletions". GCP's Policy Troubleshooter (first sentence read) helps work out whether a principal can access a resource; whether such explanations are safe for end users was not covered.

**Queues.** GitHub's inbox removes an item on "Done" and re-adds it on a new review request. Linear's triage offers Accept, Decline with comment, Duplicate and Snooze (returning on new activity), with a rota. Both give items an explicit exit.

**Notifications and approving from chat.** Teleport's documentation says a native Slack review is "bound to a Slack identity", it will "bypass Teleport authentication (and MFA for admin actions ...)", and "Security-critical Teleport deployments should follow the regular Slack plugin guide", which notifies in Slack and reviews in the web interface after authentication. Slack's signing secret lets an app verify that "requests from Slack are authentic"; the page does not say how to authorise the person, so mapping a Slack user to an approver is left to the app. Microsoft's actionable messages need SPF/DKIM or signed cards, and action requests carry a Microsoft-signed token whose `sub` is the acting user. Adaptive Cards can refresh to show who approved and when. Azure PIM emails a direct link to the request and requires a justification. GitHub environment reviews and AWS Systems Manager Change Manager approve in their consoles (Change Manager is closed to new customers from 7 November 2025). A National Cyber Security Centre paper on link clicking was not read.

**Measuring.** DORA defines change lead time (commit to production) and does not define approval lead time. The GOV.UK four measures (cost per transaction, satisfaction, completion rate, take-up) and Google's HEART framework are search-level only; the HEART paper's text could not be extracted. The CNCF model's lowest level has usage and satisfaction gathered "in custom ways, if at all". No source read defines queue-age or time-to-first-action measures. Break-glass access has no outcome evidence found.

Implication: the sources read lean towards linking to existing tools over absorbing them, giving queue items exits, and keeping the act of approval inside an authenticated product page (Microsoft's Teams and Outlook cards, which rely on a Microsoft-signed identity, are the exception read).

### 2.6 Oversight, the law and accessibility

**(a) Design measures and the evidence behind them.** Most controlled studies use online crowd workers on toy tasks; the one expert randomised trial read has one task and a planted lean.

| Design measure | Strength | Source, numbers, kind of study |
|---|---|---|
| Decide first, then see the assistant's verdict | Some | Buçinca et al., CSCW 2021: online experiment, N = 199; "cognitive forcing" designs reduced following wrong AI advice against simple explainable-AI designs, did not eliminate it, and were rated least favourably. Anthropic, 27 October 2026: randomised trial, 61 recruited and 50 analysed analysts, one task, agent given a random lean; analysts followed it 86 % of the time; analysts who had stated a view first switched away from it 60 % of the time when the agent disagreed and 6 % when it agreed. This measures anchoring; it does not test blind-first review as an intervention |
| Show information, not a verdict | Some | Goddard et al., JAMIA 2012: systematic review, 74 studies of 13,821 retrieved; in a pooled analysis of four studies, wrong advice made the wrong decision 26 % more likely (risk ratio 1.26, 95 % interval 1.11 to 1.44). The abstract names "provision of information versus recommendation" as a mitigator; the authors call the evidence indirect |
| Explanations beside an answer | Some, mixed | Bansal et al., CHI 2021 (abstract): explanations did not raise team gains and raised acceptance "whether or not they were correct". Vasconcelos et al., CSCW 2023 (abstract): five studies, N = 731; overreliance falls when checking is cheaper than trusting |
| Named, recorded accountability | Some (weak) | Skitka, Mosier and Burdick, 1996 conference abstract: accountable participants were less likely to show automation bias in a simulated cockpit. Journal papers not read |
| Ask rarely; never repeat the request | Some | Ancker et al., 2017: 112 clinicians, observational; acceptance fell 30 % for each extra reminder per encounter and 10 % for each five-point rise in repeated reminders. Akhawe and Felt, 2013: over 25 million warning impressions; continue-through about a tenth of Firefox malware and phishing warnings, a quarter of Chrome's, a third of Firefox SSL warnings, 70.2 % of Chrome SSL warnings. Felt et al., 2012: 17 % paid attention to permissions at install (survey n = 308, lab n = 25) |
| Reading override rates | Some | Poly et al., 2020: review of 23 articles; average alert override 46.2 % to 96.2 %; 29.4 % to 100 % of overrides judged appropriate; commonest reasons "will monitor" and "patients have tolerated before". A high override rate says something about alert quality |
| Approval fatigue with agents | Some (vendor data) | Anthropic, 25 March 2026: "in practice users accept 93% of them anyway" (of permission prompts), no method given. Anthropic, 18 February 2026: full auto-approve in about 20 % of sessions for new users and over 40 % with experience; interrupts 5 % of turns for new users against about 9 % for experienced users; part is product default |
| Show effects, not commands | Some | Zhong et al., SOSP 2026: 290 public reports of agent file misuse; proposes staging changes and showing effects. Salerno et al., 2026 (abstract): 18 interviews and 115 survey respondents; recommends easier review of consequential actions and clear reversibility |
| Reviewers cannot self-assess | Some | Green and Chen, CSCW 2019: online experiment; participants could not judge accuracy, did not calibrate reliance and were biased in all conditions. Rosbach et al., 2026 (abstract): 28 pathology experts, 7 % automation-bias rate; time pressure raised severity and anchoring, not frequency |
| Reason required; typed confirmation | Little; none found for typed confirmation | In the clinical data above (Poly 2020) the commonest stated reasons were stock phrases. Typed confirmation is practice only (Cloudscape reserves additional confirmation for high-severity deletions) |
| Known-answer (gold) items to measure reviewers | Some in crowdsourcing; none found for reviewers of model answers | Snow et al., 2008, crowdsourced annotation: pools labels and models each annotator's bias; not itself a test of known-answer items |
| Session length and batch size | Practice only | Husain: bounded sessions ("Trace 45 of 100") |
| Two reviewers and an agreement statistic | Practice only | Yan cites human kappa of 0.2 to 0.3. The research notes' own arithmetic (not a study): 30 items, 0.85 observed and 0.5 chance agreement give kappa 0.70 with an interval of about plus or minus 0.26 |
| An external approver adds assurance | None found | DORA: external approval "have a negative impact on software delivery performance" and no evidence was found that formal external review lowers change-fail rates. Four-eyes review: no effectiveness study found |
| Rotating reviewers | None found | Husain recommends a single domain expert for small teams |
| Reviewers may add or edit failure categories | Some | Shankar et al., UIST 2024: small qualitative study; "criteria drift", criteria cannot be fully set before grading |
| Binary verdict, free-text note, hotkeys, filters, collapsed detail | Practice only | Husain field guide and FAQ; Yan; no outcome data (Husain's "10x faster" is an assertion) |

Green's 2022 review of 41 policies requiring human oversight of government algorithms argues that oversight often cannot be performed and gives "a false sense of security" (abstract; argument, not an effect size). Parasuraman and Manzey (2010) and Skitka (1999) are not used above because only secondary summaries were obtained.

**(b) The EU AI Act.** Article 14(4) of Regulation (EU) 2024/1689 (read in a reproduction, not on EUR-Lex) says that for a high-risk system the people assigned oversight are to be enabled, as appropriate and proportionate: (a) to understand the system's capacities and limitations and monitor its operation, including anomalies and unexpected performance; (b) "to remain aware of the possible tendency of automatically relying or over-relying on the output produced by a high-risk AI system (automation bias), in particular for high-risk AI systems used to provide information or recommendations for decisions to be taken by natural persons"; (c) to interpret the output correctly; (d) to decide not to use the system or to disregard, override or reverse its output; (e) to intervene or interrupt it through a "stop" button or similar procedure that brings it to a safe halt. Automation bias is the tendency to over-rely on an automated output. Article 14(3) ties measures to "the risks, level of autonomy and context of use"; 14(5) asks two-person verification only for certain remote biometric identification. Article 26(2) tells a deployer of a high-risk system to assign oversight to people with competence, training and authority; 26(6) sets log keeping of at least six months.

Dates are as reported by named law firms and the Parliament's text; the Official Journal could not be read. Cuatrecasas (July 2026) reports Regulation (EU) 2026/1744 of 8 July 2026, published on 24 July 2026, in force 27 July 2026 (the third day after publication). Orrick (July 2026) summarises the same regulation; DLA Piper was written before publication. Reported dates: Annex III high-risk obligations move from 2 August 2026 to 2 December 2027; Annex I (product-embedded) to 2 August 2028; public authorities to 2 August 2030 (Cuatrecasas only); a transitional period to 2 December 2026 for content labelling by systems placed on the market before 2 August 2026 (DLA Piper is inconsistent between 2026 and 2027 on this point). The text of the amending regulation was not read, so whether Articles 13, 14 and 26 changed is unconfirmed; neither summary reports changes.

What binds a deployer of a system that is not high-risk: Articles 13(3)(d), 14 and 26 apply to high-risk systems only. Binding on any deployer, as reported: Article 4 on AI literacy, amended to "take measures to support the promotion of AI literacy", not requiring "any specific level of literacy of any particular person" (Cuatrecasas, Orrick), applying since 2 February 2025 under the original timetable; the Article 5 prohibitions; Article 50 transparency duties where the system is of a covered type. Earlier-dated law-firm notes disagreed on whether Article 4 would be softened. Article 14 is then a benchmark, not a duty. Whether a given use case is high-risk needs a lawyer; a collections use case might touch Annex III 5(b) (creditworthiness), which is reasoning in the notes and not checked.

**(c) Accessibility.** WCAG 2.2 (read at the W3C's published guidelines) adds, at level A or AA: 2.4.11 Focus Not Obscured (Minimum), 2.5.7 Dragging Movements, 2.5.8 Target Size (Minimum), 3.2.6 Consistent Help, 3.3.7 Redundant Entry and 3.3.8 Accessible Authentication (Minimum); at AAA: 2.4.12, 2.4.13 and 3.3.9. Criterion 4.1.1 Parsing is "Obsolete and removed". WCAG 3 is a working draft (search summary).

Which laws reach an internal console: the European Accessibility Act (Directive 2019/882, applicable from 28 June 2025) covers listed services "provided to consumers"; EUR-Lex was blocked, so the scope text is from secondary sources, which say business-only services are generally outside it, and the notes record one dissenting commentator (unverified). The Directive also lists computers and operating systems as products. The notes' reading is that an internal enterprise console is not a listed consumer service; this is inference, not legal advice. For public-body customers, the Web Accessibility Directive and procurement rules are named but not read. EN 301 549 v4.1.1 (WCAG 2.2 A and AA) was published on 2 September 2026 according to Deque and a dwt.com law-firm article; it is not yet cited in the Official Journal, and the expected citation date moved from 30 November 2026 to 22 January 2027 (Deque). The US Department of Justice rule under ADA Title II uses WCAG 2.1 AA, with compliance on 26 April 2027 for entities of 50,000 or more people and 26 April 2028 for smaller ones, and applies to state and local governments (ada.gov). Employer duties under disability or employment law, and Section 508, are reasoned or search-level and not read.

Component libraries: PatternFly (MIT for patternfly-react) says it is "committed" to testing and "strive[s]" for WCAG 2.2 AA, and has no conformance statement or VPAT on that page; Red Hat's page says its components "are manually and automatically tested to meet WCAG 2.2 Level AA". Carbon follows the IBM Accessibility Checklist and strives for WCAG 2.1 AA contrast, with no VPAT. React Aria and Radix follow WAI-ARIA authoring practices and name their test tools, with no conformance report. shadcn/ui says "accessible components" only. Cloudscape says "We strive" and gives no level. Fluent, MUI and Ant Design statements were not found or were not read. Published conformance reports for these libraries were searched for and none was found.

Implication: the law read asks for oversight abilities only of high-risk systems, and the libraries read give aims and tested patterns, so conformance of an assembled console is shown only by its own audit.

### 2.7 What they have in common — and what none was found to give

Seen at several of those compared (a list of what was read, not a survey):

- Agent inventory with an owner and a lifecycle state: Microsoft (registry, owner for orphaned agents), Google (Agent Registry), ServiceNow (approval of assets), IBM (use case inventory), Glean (roles and publish approval), AWS (registry curation, reported).
- Content held back from people who may see metadata: Snowflake (privilege), Microsoft (Copilot Studio transcripts, Foundry tracing), Google (content capture off by default), Glean (masked diagnostics).
- A monitoring page per agent for its owner: Databricks (Genie Monitor), Snowflake, Microsoft (Copilot Studio Monitor), Glean, Salesforce. ServiceNow and AWS have dashboards that were read only thinly, and whether they are for an owner was not established.
- Access to data evaluated under the end user's own permissions: Databricks Genie, Snowflake CoWork (inherits roles, row access, column security).
- Reviewers using platform identities and entitlements, not an anonymous link: Databricks, Microsoft Foundry; AWS workers use a portal.
- In approval products outside AI, a message that notifies and links, with the decision taken after authenticating in the product: Teleport (for security-critical deployments), Azure PIM, GitHub environments, AWS Change Manager.
- Subsystem editions that hold back tenant scoping, audit logs or SSO for a paid tier: Grafana, LiteLLM, Langfuse, Label Studio, Appsmith, Budibase, ToolJet (its cloud plans), react-admin.
- In three of the leak disclosures read (Bard, CamoLeak, EchoLeak), an allowed proxy or domain was part of the bypass; the fix read in one case (CamoLeak) was to stop rendering images.

Not found in what was read:

- A vendor console page showing a human approving a runtime agent action, other than Microsoft's preview (Databricks, Snowflake, Google, AWS, Salesforce and ServiceNow: not found).
- A vendor page describing a reviewer queue with known-answer items or reviewer agreement measures.
- A page stating that a business owner sees conversation text, with the rules for tenants, at any vendor.
- A controlled study of experts reviewing weekly samples of model answers, or of the added value of a second approver.
- Evidence that session limits, typed reasons or reviewer rotation improve review quality.
- A free-edition console among the stack's subsystems that is documented as ready for a tenant's own people.
- A published conformance report for any component library searched.
- A Spotify post or talk carrying either Backstage adoption figure.
- A source defining queue-age or time-to-first-action measures for an approval queue.
- Primary vendor evidence for the items marked reported, not read in 2.2.

---

## 3. The step in detail

### 3.1 Who works where

Fourteen roles and about twenty named responsibilities appear in the design. They reduce to eight kinds of
person, each with a small number of things to do. The console is organised around those, not around the
platform's tables.

| Person | What they come to do | Area of the console | How often |
|---|---|---|---|
| Anyone | Ask; see their own conversations; confirm what they asked for | **Ask** | Daily |
| Approver | Decide a request routed to them; see what they decided | **Approvals** | When told |
| Domain expert | Judge sampled answers; label questions the assistant did not understand; decide on documents that screening kept out | **Review** — Answers, Questions, Documents | Weekly, about an hour per capability |
| Security reviewer | Say whether what the guards found was right | **Review** — Findings | Weekly |
| Use case's owner | Read the quality figure against its objective, the failures, how much of the sample was reviewed, what an answer costs | **Quality** | Weekly |
| Tenant administrator, access administrator | Grant and remove; change settings; confirm a colleague's change; lock an account; settle a write whose outcome is unknown | **Access**, **Settings**, **Changes**, **Outcomes** | When needed; a waiting change within three days |
| Auditor, control owner | Search the trail; read the evidence reports; read one request | **Audit**, **Requests** | Quarterly, and on a question |
| Operator, release reviewer, engineer | Review and activate a release; approve a baseline; see models, evaluation runs, judges and tenants; go on to the specialist tools | **Operations** | Per release; on an incident |

The first page for everyone is **My work**: one line per queue the person can act on, with how many items
wait and how old the oldest is. It is one call, `GET /v1/me/work` (02 §5.8), which counts each queue with
the same function and the same filters as the list behind it — so it can show nothing the list would not —
and which opens and marks nothing. Guard findings are not on it: they are a log that is sampled, not a
queue that is emptied.

An area a person can never use is absent from the navigation. A control they could use but cannot use now
— the review is switched off, a second person is needed, the request is their own — is shown disabled,
with the reason in words. That is the distinction Carbon's guidance draws between hidden and disabled (§2.5), and it is only
possible in a layer that knows the platform's rules.

| Alternative | Why not |
|---|---|
| Navigation by resource (tenants, bindings, runs, traces) | It follows how the platform is built, not how these people work. A screen of records makes the user work out the task; a screen for the task states it (§2.5) |
| A page per role | People hold several roles; the same queue would appear on three pages |
| A dashboard as the home page | A figure invites reading; a queue invites doing. The weekly loop of deep dive 08 fails when the queue is not emptied |
| Two applications: one for people who ask, one for people who administer | It is how several vendors ship (§2.2), each surface a product of its own. Here it would double the sign-in, the renderer and the tests for the sake of a split the navigation already makes: a person who only asks sees *Ask* and nothing else |

### 3.2 One console — and why it is the platform's own

There are three ways to give these people one screen.

**Reuse the consoles the subsystems already have.** In what was read, none is documented as ready to be
handed to a tenant's own people (§2.3). Temporal's server allows every request until an authoriser is
configured, and the role its interface needs to load reads every namespace unless a custom one is written; LiteLLM's is the operator's, with single sign-on
free only up to five users; Cube's playground runs only in development mode; Opik's open-source edition
has no sign-in of its own; Keycloak's administration console is the identity system itself. Three —
Grafana, Langfuse and MLflow — have a mechanism that could be configured for it, an organisation or a set
of permissions per tenant. But that is a second and a third copy of who may see what, kept in step by
hand, in tools that know nothing of the platform's own rules: which reviewer may read which answer, which
document a person may open, which change needs a second person. And an authenticated application shown
inside another's frame now works against the browser: two of the three engines block or partition the
cookies it would need by default, and the baseline for a console is to refuse framing on every response (§2.4, ASVS 3.4.6).

**A portal framework as the shell.** Backstage describes itself as a framework for building developer
portals, and its adoption guide says a central team owns the deployment and treats it as a product;
nothing read shows it fitting people who are not engineers (§2.3, §2.5). Grafana's free edition gives reading views and basic
roles; a governed, signed-in decision was not found there. The low-code builders hold single sign-on or
audit for paid editions, to varying degrees, and a page built in one would act through a credential of
its own — a second authority beside the platform's. Each of these would still need every page written.

**The platform's own console, over its own interface.** This is what is specified. The platform already
has a complete, permission-checked interface; most of the people who need screens are not engineers; the
pages are few, and they are tasks. So the console is a first-party web application — directory `console/`,
service `aep-console` — and the subsystems' consoles stay what their own access models make them: tools
for the operator, **linked** from the console with the identifier in hand, never embedded, and shown to
the people the deployment says may use them (§3.12).

What "one" honestly means, then: one place for the work of every person in a tenant, and for the
operator's work on the platform; one sign-in; one navigation; and links that carry the context to a
specialist tool when an engineer has to go deeper. It does not mean the other tools disappear. A single
screen that absorbs everything is what the Google SRE book warns against for monitoring tools, and
Microsoft, which presents Agent 365 as a control plane, lists Entra, Purview and Defender as separate
products (§2.2, §2.5).

| Alternative | Why not |
|---|---|
| Keep the screens in each use case's portal | The collections portal carried Approvals, Review and Guard findings. A second use case would build them again, and the safeguards inside them — a verdict given before the judge's is shown, turns that are withheld, a recent sign-in before a decision — would be tested once per use case or not at all |
| The engineering workbench as the console | It holds traces for development and staging. Review of production answers was moved out of it for cause (deep dive 08 §3.2) |
| No console: the interface and the command line | The domain expert, the approver, the second administrator and the auditor do not work at a terminal, and a command line cannot say who typed (§3.4) |

**What it is built with.** React and TypeScript, with PatternFly as the component library — the library
the identity provider's own consoles are built on, under the MIT licence (§2.3) — and types generated
from the platform's interface description. In front of the interface sits a small server of the
console's own (§3.5).

| Alternative | Why not |
|---|---|
| Pages rendered on a Python server, with little script | Fewer parts, and one language for the team. The answer that arrives as a stream, a review queue worked from the keyboard and the existing portal's React components and tests weigh the other way. A sound choice for a team with no front-end skills; the interface and every rule below would be the same |
| An administration framework (Refine, react-admin) | They generate lists and forms over records. These pages are tasks, and authority stays with the platform, so the access-control and audit modules — paid, in one of them — are not what is missing |
| A Python kit for data applications | The one read in detail authenticates and does not authorise (§2.3). Useful for a prototype of a page, not for the place where permissions are granted |

### 3.3 It adds no authority

The console is a channel like any other (02 §5.10): a registered client that calls the public interface
with the signed-in person's own token. Three rules keep it that way.

- **Nothing is console-only.** Every page is a view of endpoints in 02 §6 that any client may call. The
  interface gained endpoints because of this review (§3.4), and gained them for everyone.
- **The console's server cannot reach around the interface.** It does not import the platform's code and
  holds no database credential and no service credential — only its own sign-in client's secret, a key
  for its session store, and the sessions, which live in a Valkey instance of its own, not the platform's:
  a taken-over console cannot read or poison the platform's caches and rate-limit counters. Taken over, it yields the sessions of the people then signed
  in, which is serious, and nothing the platform would not have given those people (04 §9.9).
- **Hiding is a courtesy.** Navigation is built from `GET /v1/me`; every refusal is still the platform's.
  Each page has a test in which the interface refuses and the page says so plainly, with the reason and
  who can grant what is missing.

### 3.4 Decisions leave the command line

The design has fifty-five `aep` commands. Most are rightly commands: migrations, jobs, building and
validating a pack, a pipeline's evaluation run. But the command line runs with the deployment's own
credentials, and its `--actor` is whatever the person at the keyboard typed (04 §5.3). Several commands
nevertheless carried a person's decision, or were the only way for someone who is not an engineer to read
what they are accountable for. Those become endpoints under the person's own sign-in. The commands stay,
as callers of the same functions, for pipelines and for when the interface cannot be used.

| Was a command | Whose it really is | Now also |
|---|---|---|
| `aep eval approve-baseline` | The release reviewer accepting a changed baseline | `POST /v1/admin/evaluations/runs/{run_id}/baseline` — signed in, with a recent sign-in, and refused to the release's submitter by identity, not by a typed name; and the release's own approval is refused to a reviewer who approved one of its baselines. The record says which way a baseline was approved |
| `aep quality export` | The expert turning verdicts into test cases | `GET /v1/admin/quality/export` — the items the caller has judged, as themselves |
| `aep quality evidence` | The auditor, quarterly | `GET /v1/admin/reports/quality-evidence` — for `platform.audit.read`, not for the owner's `platform.insights.read` |
| `aep approvals report`, `aep approvals check` | The control owner | `GET /v1/admin/reports/approvals` — its per-approver section only for `platform.audit.read` |
| `aep cost report` | The use case's owner | `GET /v1/admin/reports/cost` |
| `aep guards report` | The security owner | `GET /v1/admin/reports/guards` |
| `aep knowledge check` | A source's owner | `GET /v1/admin/knowledge/sources/{source_id}/check`; and the list of sources, which needed a permission only a pipeline holds, opens to `platform.knowledge.review` |
| `aep eval list`, `aep eval compare` | The release reviewer | `GET /v1/admin/evaluations/runs`, one run, and a comparison of two |
| — (nothing) | The release reviewer, finding what waits | `GET /v1/registry/releases`, and one release with everything the review step asks for |
| — (metrics only) | The platform team | `GET /v1/admin/evaluators`, `GET /v1/admin/models/profiles` |

What stays a command, on purpose: anything a pipeline runs; jobs; migrations; `aep models pin`, which is a
step of a gateway deployment; purging a tenant, which already needs two signed-in operators before the
command will run; `aep support open` and the other emergency paths of 04 §5.3. The rule is one sentence:
**what a person decides is an endpoint under their own sign-in; what a machine does is a command.**

Four things the interface returned too little of are filled in the same change (02 §5.8, §5.11, §6): the
caller's own description, which now gives the tenant's name, whether they are an operator, when they
signed in and which reviews are switched on; a search over requests that returns no text, so that a
record can be found without already knowing its id; the fields that let a guard finding name its
document; and a stated shape and an export for audit events. Smaller additions fill what a page turned
out to need: the packs enabled for a tenant with the state of each capability's switch, the intents a
question can be labelled with, an operator's view of the changes that wait for an operator, and the title
of the intent a request was understood as.

Not everything was given an endpoint. The state of the isolation check, of the audit chain and of the
scheduled jobs exists only as metrics, and stays there: it is the operator's, and the operator's tool for
it is Grafana, one link away.

### 3.5 Signing in

**Tokens stay on the server.** The collections portal held its tokens in the page's memory. The current
best practice for browser applications calls a browser client that holds tokens "not recommended for
business applications, sensitive applications, and applications that handle personal data", and a backend
for the front end "strongly recommended" for them (RFC 10017, §2.4). The console shows text a model
wrote, grants permissions and approves actions, so it has one: a small server that is a confidential
client of the identity provider, completes the sign-in itself and keeps the tokens in its session store,
encrypted, in a Valkey instance that only the console uses. The browser holds one cookie, `__Host-aep_console`, which script cannot read, which is sent
only over TLS and only to this host. A script injected into a page could then act while the page is
open; it could not carry a token away.

- **Cross-site requests.** The session cookie is `SameSite=Strict`, as the RFC recommends. A link opened
  from a notification therefore arrives without it — which is harmless, because the first thing served is
  the application's static shell, and the shell's own calls carry the cookie. Every call that changes
  anything must also carry the session's `X-AEP-CSRF` value and an `Origin` that is the console's own. No
  `GET` changes anything. The return from the identity provider is a cross-site navigation, so the short
  sign-in transaction has a cookie of its own.
- **How long.** A session ends after 30 minutes of the person's inactivity and after 8 hours at most (both are
  settings). A call a timer makes — the *My work* refresh, any other polling — carries a header that says so and
  does not extend the session, and neither does the page's own check of whether it is still signed in; a page
  left open and untouched is signed out. The header is no security
  boundary: the limit protects an unattended browser, not against a script. Signing out ends the session at the identity provider as well; a sign-out or a disabled
  account there ends it here, through the provider's back-channel logout. The platform's own checks are
  unchanged underneath: a locked account is refused within 30 seconds whatever the console believes
  (04 §3.7).
- **Which tenant.** A person in two organisations signs in to one at a time. Every page shows the
  tenant's name; an operator's says so.
- **Return addresses.** After sign-in the console returns only to a path of its own.

**A recent sign-in, asked for before the form.** The platform already refuses some calls unless the
person signed in recently, with the standard challenge (RFC 9470, §2.4). The earlier portal met that
refusal after the person had read the request and ticked the boxes; it sent them away to sign in and
replayed the decision when they came back. The console asks first: a page that leads to such a call shows
*Confirm it is you* while the sign-in is too old, and only then the form. Nothing is replayed.

Which calls need it was stated two ways in the design. It is now one table (02 §6):

| A recent sign-in is needed for | Not for |
|---|---|
| Deciding an approval, where its own rule says so (02 §13.3) | Reading, with the one exception on the left |
| Every administrative change, and confirming a colleague's | A reviewer's verdict on an answer |
| Settling a write whose outcome is unknown | A label on a question |
| Letting a screened document into the index, or keeping it out | A verdict on a guard finding |
| A release's transition; approving a baseline | Asking why someone can or cannot use a capability |
| Reading what a model was shown | Asking, confirming one's own request, rating an answer; exporting verdicts or audit events (the same data can be paged through the lists, so a rule on the export alone would be for show; each export is one audit event) |

| Alternative | Why not |
|---|---|
| Tokens in the browser, bound to a key the browser holds (DPoP) | It stops a stolen token being used elsewhere. It does not stop a script in the page from using it there, and it leaves the refresh token in the browser. It stays what it was: hardening for a client that has no server (WP-10.4) |
| The session endpoints inside the platform's own service | The platform would then accept a cookie as well as a token, and every endpoint would need cross-site defences. One small server that turns a cookie into a token keeps the platform's interface token-only |
| A long session, for convenience | The people using it approve and grant. Thirty minutes of inactivity is the price |
| Refusing decisions from any client that has no server | The token names its client, so the platform could. It is not done: tests, the development client and a use case's own channel would each need an exception. Left open (§9) |

### 3.6 Showing text the platform did not write

Most of what the console shows was written by a user, a document or a model. Products of this kind have
leaked data through exactly that: a model is induced to write a link or an image address that contains
what it has read, and the screen fetches it. In the disclosures read, a content security policy that
allowed the vendor's own proxy or domains did not prevent it in three of the cases read, and the one fix
read in detail was to stop rendering images (§2.4). The channel rules of 02 §5.10 already forbid the pattern; the console is where
they are implemented, once.

- **One renderer.** The three fields that may hold formatting are rendered as Markdown with raw HTML and
  images turned off. Everything else — a table cell, a citation, an argument, an approver's comment, a
  document's title — is plain text. No component in the console builds HTML from a string; a lint rule
  and a test keep it so.
- **Nothing is fetched to show a result.** No image, no preview, no unfurling. A link opens only on a
  click, in a new context, with its host shown beside it.
- **The page is locked down.** A content security policy — a response header listing what a page may
  load — allows scripts, styles, images, fonts and connections only from the console's own origin or embedded in its own files,
  with no exception for a proxy; it requires Trusted Types, the browser's control on the
  places script can be injected; and it refuses framing. A violation is reported and counted, and any
  count above zero from a signed-in session is a ticket: with a policy this strict, a violation is a defect or an attack.
- **What the platform removed is said.** Where a guard took out a link or a passage, the answer says so.

### 3.7 Queues that get emptied

A queue is emptied when people know something waits, can reach it in one step, and can finish it.

- **Being told.** Only approvals produced a notification. A change waiting for its second person lapsed
  after three days with nothing sent but an operator's ticket at two; a document held by screening waited
  for an owner who had to think to look. Three kinds of notice are added (02 §13.6): a change is waiting;
  a source has documents held; and, once a day, how many answers wait for review. A change held for a second person tells the people who could confirm it in that tenant, an operator's `pack_enable` included (the tenant's access administrators); only a purge, which no tenant permission confirms, tells nobody, and operators find it in their own view of changes. A notice holds a title,
  a count and a link — never the text of a request, a document or a change. Operators are told as they
  are told everything else, by an alert: one is added for a release that has waited two days for review.
- **Reaching it.** Every item has a stable address — `/approvals/{id}`, `/changes/{id}`,
  `/review/answers/{id}`, `/requests/{id}`, `/operations/releases/{id}` — which a notice, a ticket or a
  colleague can pass on. An address holds an identifier and never content; whoever opens it must still be
  allowed.
- **Deciding it in the console.** Nothing is decided from a message. A signed button in a chat tool proves that
  the chat service sent the click; who the person is, and whether they are entitled, is left to whoever
  builds the integration, and the click sits outside the recent sign-in the decision needs. Of the
  approval products read, Teleport (for security-critical deployments), Azure PIM, GitHub environments and
  Change Manager send the approver to their own authenticated screen; Microsoft's Teams and Outlook
  cards are the exception. Teleport's documentation says outright that its native Slack review bypasses
  its authentication and its second factor for admin actions, and tells security-critical deployments to
  use the other way (§2.5).
- **A way out for every item.** Each queue's items can be set down as well as decided, through what the
  interface already has: an answer that cannot be judged is dismissed with a note; a question is
  dismissed; an approval is rejected with a reason, and escalates and lapses by itself. The console gives
  these the same weight as the favourable decision.

| Alternative | Why not |
|---|---|
| Approve from the message | Above. Revisit with a channel that can carry a signed-in decision and its recent sign-in |
| A message per review item, or repeated reminders | In one observational study of 112 clinicians, acceptance of reminders fell by 30 % with each additional reminder in the same encounter (§2.6). One message per approval, one reminder, then escalation; one digest a day for review |

### 3.8 Screens for people who oversee

An approval or a review is worth its delay only if the person actually decides. The evidence on what
helps is uneven, and most of it comes from other fields; the table says which measures rest on evidence
and which are this design's own choice (§2.6).

| Measure | Where | Standing |
|---|---|---|
| Show what will happen, in the terms of the system it happens in, and where each value came from — not a command, not a recommendation | Approvals | Some evidence, indirect: a review of decision-support studies found, in a pooled analysis of four, wrong advice made a wrong decision about a quarter more likely, and named information in place of a recommendation as a mitigator. Also the rule of deep dive 05 |
| **Judge first.** A reviewer is not told why an item is in the queue, how the user rated the answer or what a judging model concluded until their own verdict is final — after 24 hours, with all the verdicts the item needs, or when they ask to see it, which ends their chance to change it | Review of answers | Some evidence, indirect. In one randomised trial, analysts who had stated a view moved off it 60 % of the time when an assistant disagreed and 6 % when it agreed; in an online experiment, "cognitive forcing" designs (one of which has people decide before seeing the model's view) reduced over-reliance, without removing it, and were rated least favourably. Neither tested this measure on reviewers of answers |
| No explanation written by a model beside the thing to be judged | Approvals, Review | Some evidence, mixed: explanations raised acceptance whether or not the advice was right |
| Ask rarely; never ask twice for the same thing | Routing by risk (deep dive 05); one reminder | Some evidence, from clinical reminders and browser warnings |
| Nothing selected in advance; no decision on a single key except a reviewer's verdict; no "approve all" | Approvals, Changes, Releases | The design's own choice |
| Pass, fail or unsure on one key; the whole request on one screen with detail folded; a count of what is left | Review of answers | The practice of people who build such tools. Not measured |
| The share of decisions made within seconds of opening is counted and shown | The approvals report; the quality summary | Exists since deep dives 05 and 08. A signal, not a measurement |
| A typed reason for approving; planted items with a known answer; a limit on a sitting; rotating reviewers | — | Not adopted. No evidence was found for experts reviewing answers; in the one clinical study read, the commonest reasons recorded for overriding were stock phrases. A reason is asked only to reject or to set down |

The second row changes the review of deep dive 08. There, the queue showed each item's reasons — *the
judge failed it*, *the user disliked it* — and the record carried the user's rating and the judges'
results. But the quality figure, and each judge's measured agreement with experts, are computed from
these verdicts. A reviewer who has been told what the judge said is no longer an independent measurement
of the judge. So the list and the item now withhold all of it until the reviewer's own verdict is final:
after 24 hours, when the item has all the verdicts it needs, or when the reviewer presses *Show why this was in
my queue*, which says "After this you cannot change your verdict". The response to the verdict call does not carry
it; the reviewer asks, and a verdict can be corrected only while its author knows nothing more than when they
judged (02 §5.11). The list's order mixes the strata, so an item's place says nothing certain about why it is
there, and items the system dismissed are not listed. Two limits are stated: the record shows what happened to the
request, and a person who holds both `platform.quality.review` and `platform.requests.inspect` can read the signals
in the inspector's record, so the two should not be bound to the same people.

Two limits are stated, not hidden. The second approver under dual control cannot be made blind: a
record still open after one decision carries that decision. And nothing found measures what a second
approver adds — DORA's page on change approval reports that no evidence was found that a more formal,
external review process goes with lower change-failure rates (§2.6). The second person is there because the control
requires one; whether it does anything is watched in the approvals report, not assumed.

The law's list of what a person overseeing a high-risk system must be enabled to do is used here as a
checklist, whether or not a use case is high-risk (§2.6). **Understand** what the system can and cannot
do: each capability has a card with what its manifest states and, for those allowed, its failure modes
and its current figure. **Stay aware of over-reliance:** the measures above. **Decline or reverse:**
reject, set down, undo where the action declares one. **Stop:** the tenant's switch for a capability is
one step from the page that shows it going wrong, for the person who holds that permission — and, like every administrative change, it asks for a recent sign-in.

### 3.9 One request, and what a model was shown

The request record (02 §5.11) is the page an engineer or an auditor opens on a question. Before it, a
search — by time, capability, status, conversation — returns identifiers and labels and never text, so
that looking for a request is not a way of reading requests; a search for one person's requests is
itself recorded. The record page shows the path and the evidence. What a model was shown is not on it:
that is behind one control, *Show what the model was shown*, which needs its own permission and a recent
sign-in, says "This is recorded" before the click, and is an audit event every time. Several of the commercial
platforms read gate content apart from metadata in the same way, one of them by a named privilege (§2.2).

### 3.10 The owner's page

The use case's owner is accountable for a figure they had no permission to read. A new permission,
`platform.insights.read`, opens the figures that hold no content: the quality summary, usage, and three reports (approvals without its per-approver section,
cost and guards). The quality-evidence report is the auditor's, under `platform.audit.read`. It is not sensitive, because nothing it opens contains what
anyone asked or was told.

The **Quality** page shows, per capability: the four-week figure with its interval against the
objective, and the state in words; failures by mode, with their titles; how much of the sample was
reviewed, how many items had no eligible reviewer, how many expired; what each judging model has been
measured to be worth; what an answer costs. Every share is drawn with its interval and never as a bare
percentage; a week that is not closed, or not complete, says so.

The figures come from the platform's interface, not from the monitoring stack. Grafana remains the
operator's: its dashboards hold every tenant's series, and confining an owner to one tenant there would
mean an organisation and a filtered data source per tenant, kept in step by hand (§2.3).

### 3.11 Administration with a second person

Granting, settings and locks had endpoints and no screen, and the second-person rule of deep dive 07 —
the control everything sensitive rests on — was the least visible thing in the design.

- **Access** opens on what nobody has decided — the first section of the access report — and then shows
  who can do what, by person and by permission. A grant or a removal is proposed there, and the page says
  before it is sent whether it will take effect at once or wait for a second person.
- **Changes** lists what waits: for me, and mine. The confirmer sees what the platform shows of the
  change — its summary and its effect — and confirms after a recent sign-in. The requester cannot confirm
  their own, and the button says why.
- **Settings** groups the tenant's settings by what they govern and, like Access, asks the platform
  before a change is sent whether it will take effect at once or wait for a second person. Neither page
  keeps a copy of the rules that decide that: the interface gained a way to ask (02 §21.3). The same page
  lists the tenant's packs and each capability's switch — who switched it off, when and why.
- **Outcomes** lists writes whose result is unknown, for the administrator who must look in the other
  system and say which it was.
- **Why not?** For another person, the access administrator has the explanation the platform already
  computes (04 §4.8), on the page where the grant is made.

### 3.12 The operator's pages, and the other consoles

**Releases.** A reviewer finds what waits and opens one page with what the review step asks for
(08 §9): the validation report with each warning; the gating runs with their gates, the interval on each
share and the cases that changed against the baseline; every baseline approved since the pack's last
active release, with who approved it, by which route, and what it removed; the containment report; and
what the release changes — capabilities, permissions, outside hosts, default grants — against the
release now active. The reviewer ticks each warning accepted and each baseline seen, and the page
composes the comment the platform requires and sends the trust tier the review grants. The platform still checks that comment; the page only makes
the review possible to do. Whoever approved one of the listed baselines through the interface is not the one who signs the release off: the platform refuses it, and the page, told by the release's `cannot_review`, disables the action and says why.

**State an operator reads.** Evaluation runs and the comparison of two; each judge's measured rates and
whether it is still valid for the model now pinned; model profiles with what each is pinned to and when
it retires; tenants and their status.

**The other consoles.** The console links to them. Which, and for whom, is a file of the deployment
(`deploy/console/links.yaml`), so a team that runs other tools adds them without a release.

| Tool | Whose | What the console does |
|---|---|---|
| Keycloak's administration console | The identity team, the operator | Link. People and groups are administered there; the platform reads what it asserts |
| Grafana | The operator, the engineer on call | Link to a dashboard, and to one trace by its id |
| Temporal | The operator, engineers | Link to one workflow by its id |
| LiteLLM | The operator | Link. Keys, budgets, routing |
| The engineering workbench (Langfuse, Opik or MLflow) | Engineers, in development and staging | Link, where one is connected |
| Cube | The pack's developer | None in production: its playground is a development tool |
| A catalogue, an orchestrator or an ingestion tool the team already runs (OpenMetadata, Dagster, Airbyte) | Data engineers | An entry in the links file. They feed the data the assistant reads and are not part of answering a request |

Whose a link is, the deployment decides. Where one organisation runs everything, the engineers who may
inspect a request may also be let into the trace store. Where several tenants share a deployment, the
trace store holds every tenant's traces, and its link belongs to the operator alone.

### 3.13 Usable by everyone it is for

The console is used by people who did not choose it and cannot avoid it. WCAG 2.2 at level AA is a
condition of release, not an aim: every page passes an automated check in the pipeline and has a test
that completes its task from the keyboard alone; a state is never shown by colour alone. The component
library says it aims at that level and tests for it, and publishes no conformance report — none was
found for any library searched (§2.6) — so no library's claim is taken as the console's. The finished pages are what is
tested, and an audit by a specialist before production is listed among the things to do (§6).

Whether a law requires it depends on who uses the console and where. On what was read, the European
rules for products and services are aimed at what is offered to consumers, and the American rule read at
public bodies; an internal console is probably outside both, and that is an inference, not advice (§2.6).
It is specified because the reviewers and approvers are employees, and because customers may ask.

### 3.14 What a use case adds

A use case adds no page to the console. The pages are the platform's; a capability appears in them the
moment its pack is enabled, with the title, the description, the failure modes and the objective its
manifests already carry. What only the use case has stays in the use case's own application — for
collections, staging a file to load — and the links file points to it.

The collections portal therefore loses its Assistant, Approvals, Review and Guard-findings pages, which
are the console's **Ask**, **Approvals** and **Review**. A use case that needs the assistant inside its
own application still builds a channel against the interface, under the same rules (02 §5.10). The pack
layout had a file for "portal contributions" that was never defined; it is removed.

| Alternative | Why not |
|---|---|
| Pages contributed by a pack, as code | A pack's code would run in the page where permissions are granted and actions approved. Trust tiers exist to keep pack code away from exactly that (08 §10) |
| Pages contributed by a pack, declared in a file | Plausible, and no vendor page describing it was found. One use case is not enough to know what is common. Left open (§9) |

### 3.15 Measuring it

The console is measured by whether the work gets done: the age of the oldest item in each queue, the
share of sampled answers reviewed, changes that lapsed unconfirmed, the time from first reading an
approval to deciding it. The platform already counts all four. No published definition of such measures
for an approval queue was found (§2.5); these are the design's own. The console adds only what is its
own: sessions, sign-ins by outcome, recent sign-ins asked for, violations of the page's policy, and how
long the interface took to answer it. It is not in the path of a request: when it is down, asking through
any other channel, every job and every command go on working (07 §2).

### 3.16 What is deliberately not here

- **Embedding.** No other console is shown inside this one.
- **Editing examples, synonyms and verified queries live.** Two earlier decisions said *revisit when a
  console exists*. One exists now, and the answer is still no: those are a pack's content and reach
  production through a release with its gates. The console shows the queues and exports what the expert
  decided; a person commits the change.
- **Deciding from a chat tool or an e-mail.**
- **A dashboard builder.** The owner's figures are fixed pages; exploration is Grafana's and the
  workbench's, for engineers.
- **Pages contributed by a pack.**
- **Administration narrower than a tenant**, and a reviewer of one pack only. Still a non-goal (01 §9);
  the pack's review permission covers the case that mattered (deep dive 08).
- **A mobile layout, and the console's own text in other languages.**

---

## 4. Before and after

| | Before | After |
|---|---|---|
| Where the platform's screens live | In the collections use case's portal | In the platform's console; a use case's portal holds only its own pages |
| The first page | A chat box | What waits for the person signed in, by queue, with the age of the oldest item |
| A second administrator | Had an endpoint; was told nothing; the change lapsed in three days | Is told, follows a link, confirms after a recent sign-in |
| Approving a changed baseline | A command, with a typed name | An endpoint under a sign-in, refused to the release's submitter, and the release's own approval refused to whoever approved one of its baselines; the record says which route was used |
| A release reviewer | Asked which release waits; assembled the evidence by hand from commands | A list of what waits and one page with the evidence; the page composes the comment the platform checks |
| The use case's owner | No permission to read the figure | A permission for figures without content, and a Quality page |
| An auditor's evidence | Commands run by an operator on their behalf | Reports and an export under the auditor's own sign-in; the quality-evidence report needs `platform.audit.read`, not the owner's permission |
| Sign-in tokens | In the browser's memory | On the console's server; the browser holds a cookie script cannot read |
| The page's defences | The channel rules, implemented per page | One renderer; a policy allowing the console's own origin only; no framing either way; violations counted |
| A recent sign-in | Two statements of when; asked for after the form, decision replayed | One table; asked for before the form; nothing replayed |
| Notifications | Approvals only | Also a held change, documents held by screening, a daily count of answers to review; an alert for a release that waits |
| A reviewer of answers | Saw why the item was flagged, the user's rating and the judge's result first | Judges first; sees them when the verdict is final, or by asking, after which it cannot be changed |
| Other consoles | Each on its own address, for whoever knew it | Linked from the console, with the identifier, for those the deployment allows |
| Accessibility | Not mentioned | WCAG 2.2 level AA as a condition of release |
| What a pack adds to the screens | An undefined file | Nothing: its capabilities appear from their manifests |

---

## 5. Who must be involved

A console is a product with users. Backstage's adoption guide says a portal needs a central team that
owns it as a product, and the reports read on adoption elsewhere are an estimate and a vendor's quotation,
not studies (§2.5).

| Role | Is accountable for | Does |
|---|---|---|
| **Owner of the console**, on the platform team | That the people it is for can do their work in it | Owns the navigation, the wording and the measures of §3.15; decides what is *not* added |
| **One person of each kind it serves** — an approver, a domain expert, a tenant administrator, an auditor, a release reviewer, the use case's owner | Saying whether their page lets them do their task | An hour each on the real page with real data before release, and again after the first month. The use case's domain expert is needed here as much as anywhere: only they can say whether an answer's evidence is laid out so that it can be judged |
| **Security owner** | The page's policy, the session limits, who may see which link | Reviews the renderer and the response headers; reads the count of policy violations; approves the links file |
| **Identity team** | The sign-in | Registers the client; sets the session lifetime at the identity provider; decides what a recent sign-in consists of — for administrators, a second factor |
| **Accessibility specialist** | An independent check | An audit of the finished pages before production; the automated checks cannot find everything |
| **Operator** | That it runs | Deploys it; keeps the links file; watches its health like any other service |
| **Pack developer** | Nothing new | A pack's titles, descriptions, summaries, consequences and failure modes are what the console shows. They were already the pack's; they are now read by more people |

---

## 6. Putting it into service

1. **Build the interface changes first** (WP-11.1, WP-11.2). The endpoints are worth having without any
   screen: an auditor's evidence and a baseline's approval stop depending on a typed name the day they
   exist.
2. **Register the client and decide the sign-in** with the identity team: session lifetimes, and what a
   recent sign-in must consist of. The platform checks how old the sign-in is, not how it was made (§9).
3. **Write the links file** for the deployment: which other consoles exist, and who may be sent to each.
4. **Point notifications at the console** — the tenant's link base — and connect the webhook to mail or
   chat. The message only links.
5. **Walk each kind of user through their page** with real data, one hour each, before anyone depends on
   it. Write down what they could not find; change wording and order, not rules.
6. **Have the pages audited for accessibility** by someone who does that for a living, and publish what
   was tested and what was not.
7. **Grant what the pages need**: the owner's permission to the owner; the reviewers' — by two people,
   since it is sensitive — to the named reviewers.
8. **Move the procedures**: wherever a runbook says to run a command that carries a person's decision, it
   says to use the page, and names the command as the fallback.
9. **For the first month, read the measures weekly**: the age of the oldest item in each queue, changes
   that lapsed, the share of the sample reviewed. A queue that is not being emptied is the finding.

---

## 7. Worked example: collections

**Monday.** The senior analyst who reviews metric answers receives the morning's notice: fourteen answers
to review, and a link. The console's first page shows the same count and that the oldest has waited five
days. She opens the first. She sees the question, the conversation before it, the answer and its
evidence — the typed query, its interpretation, the rows. She does not see why it was chosen. She presses
`f`, picks the failure "wrong period", and writes what the answer should have been. The page still shows
nothing more. Then she presses *Show why this was in my queue*, which warns that her verdict can no longer be
changed, and the page shows what it had withheld: the item was flagged because the user asked again; the
judging model had passed it. That disagreement is counted against the judge's measured rate, and her verdict
is final.

**Tuesday.** A data steward stages a file in the collections portal — the one page that use case keeps —
and asks for the load. The approver gets a notice with a link to `/approvals/apr_…` in the console. She
reads what the load will do and the rows, columns and checksum given as evidence, ticks the statements
the pack requires, and approves. Had the action been of the highest risk tier, or the run touched by
untrusted content, the page would first have asked her to confirm it is her — before showing the form,
not after. The portal's ingest page shows the load complete.

**Wednesday.** The access administrator proposes granting `collections.quality.review` to a second
analyst. The page says, before he sends it: *this permission is sensitive; the change will wait for a
second person.* The tenant administrator is told, follows the link to `/changes/chg_…`, sees who asked,
what it grants and to how many people, and confirms. Before this review, that change would have lapsed on
Saturday unless someone had thought to ask.

**Thursday.** The head of collections opens **Quality**. Metric answers: 101 of 116 reviewed answers
passed over four closed weeks — 87 %, and anywhere from 80 % to 92 % — against an objective of 90 %. The
state reads *at risk*: below the objective, while the upper end of the interval is not. The leading
failure is "wrong period", nine of fifteen. Ninety-four per cent of the sample was reviewed. She holds the
permission to read these figures and no permission to read an answer, and the page offers her none.

**Friday.** The pack's developer submits a release that fixes the period handling. The release reviewer
finds it under *waiting for me* and opens it: one coverage warning; three cases turned to pass and none
to fail; one baseline approved since the last release, by a signed-in colleague, removing one case that
no longer describes the product; she was not the one who approved it. She ticks the warning accepted and the baseline seen; the page composes
the comment; she approves after a recent sign-in.

**At the quarter's end** the auditor opens **Audit**, reads the evidence report and prints it. Nobody
ran a command on his behalf.

---

## 8. Failure modes

| What goes wrong | How it shows | What limits it |
|---|---|---|
| The console's server is taken over | — | It holds sessions, in a Valkey instance of its own, and nothing else: no database, no service credential, and no way to read or poison the platform's caches and rate-limit counters. The attacker has what the people signed in could do, for as long as their sessions last: thirty minutes idle, eight hours at most. A decision still needs that person's recent sign-in at the identity provider. Every act is in the trail under the person's name |
| A script gets into a page | A policy violation counted; or nothing, if it found a way through | No component builds HTML from text; the policy allows the console's origin only, with no proxy exception; Trusted Types. There is no token in the browser to take. The script could act while the page is open — which is why decisions ask for a recent sign-in |
| Something becomes possible only through the console | An endpoint under the console's own server that is not the platform's | The server forwards and adds nothing; it holds no credential with which it could do more |
| A look-alike console collects sign-ins | People are sent to a false address | Sign-in happens at the identity provider, which is where phishing-resistant methods belong; a notice never asks for a decision or a password; the link base is one setting per tenant |
| People stop reading the notices | Queues ageing | The first page shows the age of the oldest item; the owner sees the share of the sample reviewed; the ticket at fourteen days already exists. One digest a day, not a message per item |
| Approvers decide without reading | Decisions within seconds of opening | Counted per capability and approver since deep dive 05; nothing pre-selected, nothing in bulk; approvals asked for rarely |
| The second approver follows the first | — | A stated limit: the first decision is on the record they open. Watched in the approvals report |
| A reviewer guesses why an item is there | The order of the list | The order mixes the strata: every random item falls in the first third of the range with about a third of the flagged ones, so a place says nothing certain. The judge's result and the user's rating are not shown |
| A person holds both `platform.quality.review` and `platform.requests.inspect` | They can read the signals in the inspector's record | Stated, not hidden: the two permissions should not be bound to the same people (04 §9.6) |
| The console and the interface drift apart | A page shows an empty field | Types are generated from the interface's description; the pipeline fails when they differ |
| The console is down | Its health check; people cannot open their queues | It is not in the path of a request. Other channels, jobs and commands go on; a decision that cannot wait is made against the interface directly, or by the emergency commands of 04 §5.3 |
| The console's own session store is lost | Everyone is signed out of the console | They sign in again. Nothing else is kept there, and the platform's Valkey is not affected |
| A link sends someone to a tool they should not use | — | The other tool still asks them to sign in and applies its own rules; the links file names a permission per link and is the security owner's to approve |
| A share is shown without its interval, or a week that is not closed is shown as final | — | One component draws every share; a page cannot show the number without it. Tested |
| The console regresses for keyboard or screen-reader users | The pipeline's check fails | The check runs on every page on every change; the task-from-the-keyboard test is part of each page |
| The console grows into everything | Requests for dashboards, editors, embedded tools | A page is added for a task a person has, over an endpoint that exists. The list of §3.16 is the answer to the rest, and the console's owner is the one who gives it |

---

## 9. Left open

1. **Pages a pack declares.** No use for one was found that a capability's manifest and the links file do
   not cover. A second use case will show whether that holds.
2. **Deciding from a chat tool**, with a signed-in decision and its recent sign-in carried by the channel.
   One vendor has it in preview (§2.2); one access product read, Teleport, advises against the simple form (§2.5).
3. **How a recent sign-in was made.** The platform checks its age and not its method. Requiring a second
   factor or a passkey for administrative decisions is the identity provider's configuration today; the
   standard for the challenge can also name a required method, and the platform could ask for one.
4. **Refusing decisions from a client that has no server.** Possible, not done (§3.5).
5. **Administration narrower than a tenant** — an administrator of one pack, a reviewer of one source.
6. **Rendering pages on the server**, for a team without front-end skills. Every rule here would hold.
7. **What cannot be done on paper:** the sessions with real users of §5, and the accessibility audit.
8. **How the console itself is used** — which pages, how long. Nothing is collected beyond the measures
   of §3.15.
9. **The identity provider and `max_age`.** The design depends on the provider asking for a fresh sign-in
   when the request names a maximum age. That is standard behaviour, but the passage of the provider's
   documentation that mentions it sits in another context (§2.4), so it is an acceptance test of the
   console's server and not an assumption.
10. **Legal confirmation** of three things: whether the use case is high-risk under the EU AI Act; the
    Act's current dates, which are given here as law firms reported them; and whether accessibility law
    reaches the console where it is deployed.
11. **Not confirmed in this review**, and therefore not relied on — see the list after the sources.

---

## Sources

### Commercial platforms
- Databricks, "Label existing traces" (MLflow 3 GenAI human feedback), https://docs.databricks.com/aws/en/mlflow3/genai/human-feedback/expert-feedback/label-existing-traces (read 25 Dec 2026).
- Databricks, "Human feedback" overview, https://docs.databricks.com/aws/en/mlflow3/genai/human-feedback/ (read).
- Databricks, "Live app testing" (Review App Chat UI), https://docs.databricks.com/aws/en/mlflow3/genai/human-feedback/expert-feedback/live-app-testing (read).
- Databricks, Review App (older URL, now a short page), https://docs.databricks.com/aws/en/generative-ai/agent-evaluation/review-app (read).
- Databricks, "Set up a Genie Agent", https://docs.databricks.com/aws/en/genie/set-up (read).
- Databricks, "Monitor Genie", https://docs.databricks.com/aws/en/genie/monitor (read in summary only).
- Databricks, MLflow tracing, https://docs.databricks.com/aws/en/mlflow3/genai/tracing/ (read in summary only).
- Databricks, AI Gateway, https://docs.databricks.com/aws/en/ai-gateway/overview-serving-endpoints (read in summary only).
- Databricks, audit logs, https://docs.databricks.com/aws/en/admin/account-settings/audit-logs (read in summary only, partial).
- Snowflake, "Monitor Cortex Agents", https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-agents-monitor (read).
- Snowflake, AI_OBSERVABILITY_EVENTS reference, https://docs.snowflake.com/en/sql-reference/local/ai_observability_events (read).
- Snowflake, AI Observability, https://docs.snowflake.com/en/user-guide/snowflake-cortex/ai-observability (read in summary only).
- Snowflake, CoWork (formerly Snowflake Intelligence), https://docs.snowflake.com/en/user-guide/snowflake-cortex/snowflake-intelligence (read in summary only).
- Snowflake, Trust Center, https://docs.snowflake.com/en/user-guide/trust-center/overview (read in summary only).
- CIO, article on Snowflake renaming, https://www.cio.com/article/4179715 (as reported, not read; search summary).
- IT Brief Australia, Snowflake renames AI tools, https://itbrief.com.au/story/snowflake-renames-ai-tools-amid-broader-platform-push (as reported, not read).
- Microsoft, "Microsoft Agent 365 overview" (updated 9 Dec 2026), https://learn.microsoft.com/en-us/microsoft-agent-365/overview (read).
- Microsoft, "Microsoft Agent 365" product page, https://www.microsoft.com/en-us/microsoft-agent-365 (read).
- Microsoft, "Multistage and AI approvals in agent flows (preview)", https://learn.microsoft.com/en-us/microsoft-copilot-studio/flows-advanced-approvals (read).
- Microsoft, "Request information from human review in agent flows", https://learn.microsoft.com/en-us/microsoft-copilot-studio/flows-request-for-information (read).
- Microsoft, Copilot Studio analytics overview, https://learn.microsoft.com/en-us/microsoft-copilot-studio/analytics-overview (read in summary only).
- Microsoft, Foundry human evaluation, https://learn.microsoft.com/en-ca/azure/foundry/observability/how-to/human-evaluation (read in summary only; preview items).
- Microsoft, Foundry agent tracing concepts, https://learn.microsoft.com/en-us/azure/foundry/observability/concepts/trace-agent-concept (read in summary only).
- Microsoft, Purview and AI, https://learn.microsoft.com/en-us/purview/ai-microsoft-purview (read in summary only).
- Google, Agents overview (Gemini Enterprise Agent Platform), https://docs.cloud.google.com/gemini-enterprise-agent-platform/agents/overview (read in summary only).
- Google, "Get started governing agents", https://docs.cloud.google.com/gemini/platform/govern/recipes/get-started-governing-agents (read in summary only).
- Google, Agent Runtime tracing, https://docs.cloud.google.com/agent-builder/agent-engine/manage/tracing (read in summary only).
- Google, Gemini Enterprise agent gallery, https://docs.cloud.google.com/gemini/enterprise/docs/agent-gallery (read in summary only).
- Google, Looker conversational analytics setup, https://docs.cloud.google.com/looker/docs/conversational-analytics-looker-setup (as reported, not read).
- AWS, AgentCore observability, https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability.html and https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-view.html (read in summary only).
- AWS, AgentCore evaluations, https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/evaluations.html (read in summary only).
- AWS, Bedrock human worker evaluations, https://docs.aws.amazon.com/bedrock/latest/userguide/human-worker-evaluations.html (read in summary only).
- AWS, AgentCore registry curating, https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/registry-curating.html (as reported, not read).
- AWS, "What is AWS Quick", https://docs.aws.amazon.com/quicksuite/latest/userguide/what-is.html (read in summary only); agent administration, https://docs.aws.amazon.com/quick/latest/userguide/share-manage-agents.html (as reported, not read).
- Salesforce, Agentforce Observability, https://www.salesforce.com/agentforce/observability/ (read in summary only).
- Salesforce, Agentforce Studio observability announcement, https://www.salesforce.com/news/stories/agentforce-studio-observability-tools-announcement/ (read in summary only).
- Salesforce, Agentforce Testing Center announcement, 20 Nov 2024, https://www.salesforce.com/news/press-releases/2024/11/20/agentforce-testing-center-announcement/ (read in summary only).
- Salesforce, Testing Center blog, https://www.salesforce.com/ap/blog/agentforce-testing-center/ (as reported, not read).
- ServiceNow, AI Control Tower approvals, https://www.servicenow.com/docs/r/intelligent-experiences/ai-control-tower/explore-approvals.html (read in summary only).
- ServiceNow, AI Agent Studio, https://www.servicenow.com/docs/r/intelligent-experiences/ai-agent-studio.html (read in summary only).
- Glean, "Agent access", https://docs.glean.com/administration/managing-agents/agent-access (read).
- Glean, Insights for agents, https://docs.glean.com/administration/insights/agents (read in summary only).
- IBM, watsonx governing AI, https://www.ibm.com/docs/en/watsonx/saas?topic=governing-ai (read in summary only).

### Open-source consoles and frameworks
- Keycloak project, server administration guide, https://www.keycloak.org/docs/latest/server_admin/index.html (read).
- Keycloak project, supported and preview features, https://www.keycloak.org/server/features (read).
- Keycloak project, "DPoP support in 26.4", 2025, https://www.keycloak.org/2025/10/dpop-support-26-4 (read).
- Keycloak project, "Passkeys support in 26.4", 2025, https://www.keycloak.org/2025/09/passkeys-support-26-4 (read).
- Keycloak project, releases (26.8.4, 21 Dec 2026), https://github.com/keycloak/keycloak/releases (read; CVE details as returned by the fetch tool, not re-checked).
- Keycloak, admin and account console package files, https://raw.githubusercontent.com/keycloak/keycloak/main/js/apps/admin-ui/package.json and https://raw.githubusercontent.com/keycloak/keycloak/main/js/apps/account-ui/package.json (read).
- Keycloak, licence, https://github.com/keycloak/keycloak/blob/main/LICENSE.txt (read in summary only).
- Keycloak clickjacking guidance (Red Hat build), https://docs.redhat.com/en/documentation/red_hat_build_of_keycloak/26.0/html/server_administration_guide/mitigating_security_threats (as reported, not read).
- PatternFly, accessibility overview, https://www.patternfly.org/accessibility/overview (read); patternfly-react licence, https://raw.githubusercontent.com/patternfly/patternfly-react/main/LICENSE (read).
- Grafana Labs, configure Grafana, https://grafana.com/docs/grafana/latest/setup-grafana/configure-grafana/ (read).
- Grafana Labs, access control (RBAC), https://grafana.com/docs/grafana/latest/administration/roles-and-permissions/access-control/ (read).
- Grafana Labs, organisation management, https://grafana.com/docs/grafana/latest/administration/organization-management/ (read in summary only).
- Grafana Labs, generic OAuth and auth proxy, https://grafana.com/docs/grafana/latest/setup-grafana/configure-security/configure-authentication/generic-oauth/ (read in summary only).
- Grafana Labs, canvas visualisation, https://grafana.com/docs/grafana/latest/panels-visualizations/visualizations/canvas/ (read in summary only).
- Grafana Labs, shared dashboards, https://grafana.com/docs/grafana/latest/dashboards/share-dashboards-panels/shared-dashboards/ (read in summary only).
- Grafana Labs, repository licence (AGPL-3.0) and releases (13.4.1, 22 Dec 2026), https://raw.githubusercontent.com/grafana/grafana/main/LICENSE and https://github.com/grafana/grafana/releases (read).
- Grafana Labs, Scenes repository, https://github.com/grafana/scenes (read in summary only).
- Temporal Technologies, Web UI configuration, https://docs.temporal.io/references/web-ui-configuration (read).
- Temporal Technologies, self-hosted security guide, https://docs.temporal.io/self-hosted-guide/security (read).
- Temporal Technologies, licences, https://raw.githubusercontent.com/temporalio/temporal/main/LICENSE and https://raw.githubusercontent.com/temporalio/ui/main/LICENSE (read).
- LiteLLM (BerriAI), admin UI SSO, https://docs.litellm.ai/docs/proxy/admin_ui_sso (read).
- LiteLLM (BerriAI), enterprise, https://docs.litellm.ai/docs/enterprise (read).
- LiteLLM (BerriAI), licence, https://github.com/BerriAI/litellm/blob/main/LICENSE (read in summary only).
- Cube, Playground, https://docs.cube.dev/docs/explore-analyze/playground (read).
- Cube, access control, https://docs.cube.dev/docs/data-modeling/access-control (read in summary only).
- Langfuse, self-host pricing, https://langfuse.com/pricing-self-host (read).
- Langfuse, licence key, https://langfuse.com/self-hosting/license-key (read).
- Langfuse, role-based access control, https://langfuse.com/docs/administration/rbac (read).
- Langfuse, authentication and SSO, https://langfuse.com/self-hosting/security/authentication-and-sso (read).
- Comet, Opik self-hosting overview, https://www.comet.com/docs/opik/self-host/overview (read); REST API overview, https://www.comet.com/docs/opik/reference/rest-api/overview (read in summary only).
- MLflow, basic HTTP authentication, https://mlflow.org/docs/latest/self-hosting/security/basic-http-auth/ (read).
- MLflow, single sign-on, https://mlflow.org/docs/latest/self-hosting/security/sso/ (read).
- MLflow, releases (3.19.0, 21 Dec 2026), https://mlflow.org/releases (read).
- MLflow, network security, https://mlflow.org/docs/latest/self-hosting/security/network/ (as reported, not read).
- Backstage, "What is Backstage", https://backstage.io/docs/overview/what-is-backstage (read).
- Backstage, "Adopting Backstage", https://backstage.io/docs/overview/adopting (read in summary only).
- Backstage, plugin directory, https://backstage.io/plugins (read in summary only; first page truncated).
- Appsmith, pricing, https://www.appsmith.com/pricing ; OpenID Connect and SAML documentation, https://docs.appsmith.com/getting-started/setup/instance-configuration/authentication/openid-connect-oidc (read).
- Budibase, pricing, https://budibase.com/pricing/ (read).
- ToolJet, pricing, https://www.tooljet.com/pricing (read; self-hosted Community column not visible).
- Refine, licence, https://raw.githubusercontent.com/refinedev/refine/main/LICENSE (read).
- Marmelab, react-admin licence, https://raw.githubusercontent.com/marmelab/react-admin/master/LICENSE.md ; Enterprise Edition, https://react-admin-ee.marmelab.com/ (read).
- Streamlit, authentication, https://docs.streamlit.io/develop/concepts/connections/authentication (read in summary only).
- Django Software Foundation, Django admin reference, https://docs.djangoproject.com/en/stable/ref/contrib/admin/ (read in summary only).
- HumanSignal, Label Studio edition comparison, https://docs.humansignal.com/guide/label_studio_compare (read).
- Argilla, repository, https://github.com/argilla-io/argilla (read).
- Chainlit, repository, https://github.com/Chainlit/chainlit (read).

### Standards and browser practice
- A. Parecki, P. De Ryck, D. Waite (IETF), RFC 10017, "OAuth 2.0 for Browser-Based Applications" (BCP 212, August 2026), https://www.rfc-editor.org/rfc/rfc10017.html (read; the sections for the BFF and service workers read in full text, the rest in part).
- IETF, RFC 9470, "OAuth 2.0 Step Up Authentication Challenge Protocol", https://www.rfc-editor.org/rfc/rfc9470.html (read).
- OWASP, Application Security Verification Standard 5.0.0 (May 2025), https://raw.githubusercontent.com/OWASP/ASVS/master/5.0/en/ (read from master branch; tag not confirmed).
- OWASP, LLM05:2025 Improper Output Handling, https://genai.owasp.org/llmrisk/llm052025-improper-output-handling/ (read).
- Johann Rehberger, ChatGPT data exfiltration via markdown injection, 16 May 2023, https://embracethered.com/blog/posts/2023/chatgpt-webpilot-data-exfil-via-markdown-injection/ (read).
- Johann Rehberger, Google Bard data exfiltration, 3 Nov 2023, https://embracethered.com/blog/posts/2023/google-bard-data-exfiltration/ (read).
- PromptArmor, data exfiltration from Slack AI, 20 Aug 2024, https://promptarmor.substack.com/p/data-exfiltration-from-slack-ai-via (read).
- Legit Security, "CamoLeak", 30 Sep 2025, https://www.legitsecurity.com/blog/camoleak-critical-github-copilot-vulnerability-leaks-private-source-code (read).
- Academic paper on EchoLeak (CVE-2025-32711), https://arxiv.org/abs/2509.10540 (abstract read).
- Simon Willison, GitHub Copilot Chat prompt injection, 16 Jun 2024, https://www.simonwillison.net/2024/Jun/16/github-copilot-chat-prompt-injection (as reported, not read).
- Checkmarx, markdown injection in Copilot Chat and Gemini, https://checkmarx.com/zero-post/exploiting-markdown-injection-in-ai-agents-microsoft-copilot-chat-and-google-gemini/ (as reported, not read).
- Google Privacy Sandbox, "Update on plans for Privacy Sandbox technologies", 17 Oct 2025, https://privacysandbox.google.com/blog/update-on-plans-for-privacy-sandbox-technologies (read).
- MDN, third-party cookies, https://developer.mozilla.org/en-US/docs/Web/Privacy/Guides/Third-party_cookies ; Storage Access API, https://developer.mozilla.org/en-US/docs/Web/API/Storage_Access_API (read).
- caniuse data, Trusted Types, https://raw.githubusercontent.com/Fyrd/caniuse/main/features-json/trusted-types.json (read).

### Console design practice
- CNCF TAG App Delivery, Platforms white paper (2023), https://tag-app-delivery.cncf.io/whitepapers/platforms/ (read in summary only).
- CNCF TAG App Delivery, Platform Engineering Maturity Model (2023), https://tag-app-delivery.cncf.io/whitepapers/platform-eng-maturity-model/ (read in summary only).
- Google, Site Reliability Engineering, "Monitoring Distributed Systems" (2016), https://sre.google/sre-book/monitoring-distributed-systems/ (read in summary only).
- Team Topologies, key concepts (Thinnest Viable Platform), https://teamtopologies.com/key-concepts (read in summary only).
- Charity Majors, Honeycomb, "Is It Already Time To Version Observability?", https://honeycomb.io/blog/time-to-version-observability-signs-point-to-yes (as reported, not read).
- Thoughtworks Technology Radar, Backstage, https://www.thoughtworks.com/radar/platforms/backstage (read; entry not on the current edition).
- Jennifer Riggins, The New Stack, "How Spotify Achieved a Voluntary 99% Internal Platform Adoption Rate", 5 Sep 2023 (sponsored by Humanitec), https://thenewstack.io/how-spotify-achieved-a-voluntary-99-internal-platform-adoption-rate/ (read through a text proxy; the site refused direct fetches).
- TechTarget, "Behind the scenes: Spotify Backstage a work in progress", 7 Nov 2023, https://www.techtarget.com/searchITOperations/news/366558592/Behind-the-scenes-Spotify-Backstage-a-work-in-progress (read in summary only).
- Cortex, post quoting Gartner's 2025 Market Guide for Internal Developer Portals, https://www.cortex.io/post/cortex-recognized-again-as-a-representative-vendor-in-the-2025-gartner-market-guide-for-internal-developer-portals (read; vendor quoting Gartner).
- Greg Young, "Task Based UI", https://cqrs.wordpress.com/documents/task-based-ui/ (read in summary only).
- GOV.UK Design System, task list, https://design-system.service.gov.uk/components/task-list/ (read).
- Carbon Design System, empty states and disabled states patterns, https://carbondesignsystem.com/patterns/empty-states-pattern/ and https://carbondesignsystem.com/patterns/disabled-states/ (read).
- Cloudscape, delete with additional confirmation, https://cloudscape.design/patterns/resource-management/delete/delete-with-additional-confirmation/ (read).
- GitHub Docs, managing notifications from your inbox, https://docs.github.com/en/account-and-profile/managing-subscriptions-and-notifications-on-github/viewing-and-triaging-notifications/managing-notifications-from-your-inbox (read).
- Linear, Triage, https://linear.app/docs/triage (read).
- Google Cloud, Policy Troubleshooter, https://docs.cloud.google.com/iam/docs/troubleshooting-access (first sentence read only).
- Teleport, Slack access-request review, https://goteleport.com/docs/identity-governance/access-requests/plugins/slack-review/ (read).
- Slack, verifying requests from Slack, https://docs.slack.dev/authentication/verifying-requests-from-slack ; handling user interaction, https://docs.slack.dev/interactivity/handling-user-interaction (read).
- Microsoft, Outlook actionable messages security requirements (updated 11 Jun 2026), https://learn.microsoft.com/en-us/outlook/actionable-messages/security-requirements (read).
- Microsoft, Adaptive Cards Universal Action Model (2023), https://learn.microsoft.com/en-us/adaptive-cards/authoring-cards/universal-action-model (read).
- Microsoft, Entra PIM approval workflow for resource roles (17 Nov 2026), https://learn.microsoft.com/en-us/entra/id-governance/privileged-identity-management/pim-resource-roles-approval-workflow (read).
- GitHub Docs, reviewing deployments, https://docs.github.com/en/actions/managing-workflow-runs-and-deployments/managing-deployments/reviewing-deployments (read).
- AWS, Systems Manager Change Manager, https://docs.aws.amazon.com/systems-manager/latest/userguide/change-manager.html (read).
- DORA, metrics guide (updated 5 Jan 2026), https://dora.dev/guides/dora-metrics/ (read).
- GOV.UK Service Manual, measuring success, https://www.gov.uk/service-manual/measuring-success (as reported, not read).
- Rodden, Hutchinson, Fu, Google HEART (CHI 2010), https://research.google.com/pubs/archive/36299.pdf (as reported, not read; text could not be extracted).
- UK National Cyber Security Centre paper on link clicking, https://www.ncsc.gov.uk/sites/default/files/2026-08/ (as reported, not read; full address not recorded).

### Oversight evidence
- Skitka, Mosier, Burdick, "The ameliorating effects of accountability on automation bias", IEEE HUICS 1996, https://doi.org/10.1109/huics.1996.549504 (abstract read).
- Goddard, Roudsari, Wyatt, JAMIA 19(1), 2012, https://pmc.ncbi.nlm.nih.gov/articles/PMC3240751/ (read).
- Buçinca, Malaya, Gajos, "To trust or to think", CSCW 2021, https://arxiv.org/abs/2102.09692 (read).
- Bansal and others, "Does the whole exceed its parts?", CHI 2021, https://arxiv.org/abs/2006.14779 (abstract read).
- Vasconcelos and others, CSCW 2023, https://arxiv.org/abs/2212.06823 (abstract read).
- Green and Chen, CSCW 2019, https://www.benzevgreen.com/wp-content/uploads/2019/09/19-cscw.pdf (read).
- Green, Computer Law and Security Review 45, 2022, https://arxiv.org/abs/2109.05067 (abstract read).
- Anthropic, "How AI agents shape experts' judgment calls", 27 Oct 2026, https://www.anthropic.com/research/agents-judgment-calls (read).
- Anthropic, "How we built Claude Code auto mode", 25 Mar 2026, https://www.anthropic.com/engineering/claude-code-auto-mode (read).
- Anthropic, "Measuring AI agent autonomy in practice", 18 Feb 2026, https://www.anthropic.com/research/measuring-agent-autonomy (read).
- Snow and others, crowdsourced annotation, 2008 (read; address not recorded; used only for the known-answer row).
- Zhong and others, "Don't Let AI Agents YOLO Your Files", SOSP 2026, https://arxiv.org/pdf/2604.13536 (read).
- Salerno and others, "Let the Agent Do It?", 2026, https://arxiv.org/pdf/2610.06047 (abstract read).
- Rosbach and others, "Stuck on Suggestions", 2026, arXiv 2603.11821 (abstract read).
- Poly and others, JMIR Medical Informatics 8(7), 2020, https://pmc.ncbi.nlm.nih.gov/articles/PMC7400042/ (read).
- Ancker and others, BMC Medical Informatics and Decision Making 17, 2017, https://pmc.ncbi.nlm.nih.gov/articles/PMC5387195/ (read).
- Akhawe and Felt, "Alice in Warningland", USENIX Security 2013, https://www.usenix.org/system/files/conference/usenixsecurity13/sec13-paper_akhawe.pdf (read).
- Felt and others, Android permissions, UC Berkeley EECS-2012-26, https://www2.eecs.berkeley.edu/Pubs/TechRpts/2012/EECS-2012-26.pdf (read).
- Alahmadi, Axon, Martinovic, "99% False Positives", USENIX Security 2022, https://www.usenix.org/conference/usenixsecurity22/presentation/alahmadi (abstract read; not used in the section).
- DORA, "Streamlining change approval", https://dora.dev/capabilities/streamlining-change-approval/ (read).
- Hamel Husain, field guide, https://hamel.dev/blog/posts/field-guide/ ; evals FAQ, https://hamel.dev/blog/posts/evals-faq/ (read).
- Shankar and others, "Who Validates the Validators?", UIST 2024, https://arxiv.org/pdf/2404.12272 (read).
- Eugene Yan, "Product Evals in Three Simple Steps", https://eugeneyan.com/writing/product-evals/ (read).
- Microsoft Research, Guidelines for Human-AI Interaction, https://www.microsoft.com/en-us/research/articles/guidelines-for-human-ai-interaction/ (read in summary only; not used in the section).
- Google PAIR, People + AI Guidebook, https://pair.withgoogle.com/chapter/explainability-trust/ (read in summary only; not used in the section).
- NIST, AI RMF 1.0 (AI 100-1), https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.100-1.pdf and AI 600-1 (July 2024), https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.600-1.pdf (read; not used in the section).

### Law and accessibility
- Regulation (EU) 2024/1689, Article 14 and related articles, reproduction at https://artificialintelligenceact.eu/article/14/ (read; EUR-Lex was blocked).
- Cuatrecasas, Legal Flash on the AI omnibus regulation (July 2026), https://www.cuatrecasas.com/resources/ai-omnibus-regulation-eng-txt-6a6c91679b13e331880996.pdf (read; reports Regulation (EU) 2026/1744, Official Journal 24 July 2026, not read in the Journal).
- Orrick, "EU AI Act Update: Digital Omnibus Finalizes 8 Compliance Changes" (July 2026), https://www.orrick.com/en/Insights/2026/07/EU-AI-Act-Update-Digital-Omnibus-Finalizes-8-Compliance-Changes (read).
- DLA Piper, "Digital omnibus on AI" (written before publication), https://www.dlapiper.com/insights/publications/law-in-tech/2026/digital-omnibus-on-ai (read).
- Gibson Dunn, "EU AI Act omnibus agreement", https://www.gibsondunn.com/eu-ai-act-omnibus-agreement-postponed-high-risk-deadlines-and-other-key-changes/ (read; written about the provisional deal, before adoption).
- European Parliament, first-reading position P10_TA(2026)0198, 16 June 2026, https://data.europarl.europa.eu/distribution/doc/TA-10-2026-0198_en.pdf (read).
- Official Journal, OJ:L_202601744, https://eur-lex.europa.eu/legal-content/EN/TXT/PDF/?uri=OJ:L_202601744 (as reported by Cuatrecasas, not read).
- W3C, WCAG 2.2 guidelines, https://w3c.github.io/wcag/guidelines/22/ (read).
- W3C, WCAG 3.0 working draft, https://www.w3.org/TR/2026/WD-wcag-3.0-20260303/ (as reported, not read).
- Directive (EU) 2019/882 (European Accessibility Act), https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX:32019L0882 (blocked or only partly read; notes disagree).
- accessible.org, EAA scope, https://accessible.org/eaa-scope-products-services/ (read in part, secondary); iubenda, EAA B2B guide, https://www.iubenda.com/en/help/181280-european-accessibility-act-b2b-guide (as reported, vendor guide).
- Deque, "EN 301 549 v4.1.1 is final", https://www.deque.com/blog/en-301-549-v4-1-1-is-final-what-changed-what-it-means-and-what-you-should-do/ (read); Davis Wright Tremaine, https://www.dwt.com/insights/2026/09/european-accessibility-act-ict-standards-update (read).
- European Commission, Web Accessibility Directive standards and harmonisation, https://digital-strategy.ec.europa.eu/en/policies/web-accessibility-directive-standards-and-harmonisation (read; stale on WCAG 2.2).
- US Department of Justice, ADA Title II web rule, https://www.ada.gov/resources/2024-03-08-web-rule/ (read).
- Adobe, React Aria quality and accessibility, https://react-aria.adobe.com/quality#accessibility (read).
- Radix, primitives accessibility overview, https://www.radix-ui.com/primitives/docs/overview/accessibility (read).
- shadcn/ui documentation, https://ui.shadcn.com/docs (read).
- Red Hat, digital accessibility, https://www.redhat.com/en/about/digital-accessibility (read).
- Carbon Design System, accessibility overview, https://carbondesignsystem.com/guidelines/accessibility/overview/ (read).
- Cloudscape, accessibility principles, https://cloudscape.design/foundation/core-principles/accessibility/ (read).

---

## Not confirmed in this review

- RFC 10017 and RFC 8252 both appear with BCP 212 on the rfc-editor pages; the BCP index was not checked.
- RFC 9700 (OAuth Security BCP) was not read; any statement from it is absent from section 2.
- OWASP CSRF guidance, Fetch Metadata and `__Host-` handling beyond ASVS 3.3.x were not read.
- OWASP ASVS 5.0 numbers were read from the master branch; the release tag was not confirmed. Chapter 8 was not read for step-up items.
- Keycloak: the embedding and frame-header defaults are from search summaries; the clickjacking section could not be read. The 26.8.x delegated-admin fixes and CVE identifiers are as returned by a fetch tool, not re-checked. The docs do not say PatternFly; only the repository package files do.
- Keycloak step-up: the `max_age` and `prompt=login` re-authentication sentence is from the required-action section; no general statement for client logins is in the admin guide.
- Grafana: the edition of Generic OAuth role mapping is not stated on the page; data-source permissions, deep links, HTTP API and white-label theming were not read.
- Temporal and Langfuse and Opik: no framing or embedding statement was found. Opik's Enterprise gating (SSO, administration) is from a search summary.
- LiteLLM: what a team member sees in the Admin UI was not read; the Admin UI footer and the Enterprise page disagree on whether spend tracking and guardrails are Enterprise.
- MLflow: the Role-Based Access Control page returned 403; whether workspaces are stable in open source and the `--x-frame-options` default are unconfirmed; trace-level permissions from 3.17.0 are from release notes read through a digest.
- ToolJet: the self-hosted Community edition's SSO and audit-log gating was not visible. Appsmith's Community Edition limits are inferred from plan and documentation badges, not one sentence.
- Backstage: plugins for Dagster, Airbyte, OpenMetadata, Langfuse and MLflow were not found on the truncated first page of the directory; they may exist.
- Backstage adoption: no Spotify post or talk with the 99 % or 10 % figures was found. The TechTarget wording ("Spotify officials estimated that the average Backstage adoption rate is 10%") differs from the New Stack wording ("many other companies ... stuck") and is not reconciled. The Backstage docs' "about 50 % monthly" and the New Stack 99 % have different denominators.
- Gartner statements are known only through a vendor's quotation; Gartner's own pages returned 403. Charity Majors's and Grafana's single-pane-of-glass statements were not read.
- Databricks: invitation mechanics for reviewers, review queues (page returned 404), who may see content by default in the Traces tab, and audit-log roles were not found.
- Snowflake: the rename to CoWork (June 2026) is from search summaries; approvals, publish and rollback were not found.
- Microsoft: general availability of "request for information" is not stated on the pages read; whether Foundry tracing records content by default is from a search summary only; the "Request for information" connector's launch is described as a preview in a blog.
- Google: Gemini Enterprise analytics and admin console details, the Looker conversational analytics setup, and the Vertex AI renames are unconfirmed or search-level.
- AWS: registry curator approval states and AWS Quick administrator controls are from search summaries; permissions on AgentCore content were not stated; the Amazon Q Business admin page returned nothing.
- Salesforce: the Command Center rename, command-line quality gates, versioning, rollback, approvals and any reviewer screen are unconfirmed; developer documentation returned 403.
- ServiceNow: AI Passport, shadow-AI detection and Steward audit logs are search-level; the rename is search-level; supervised-mode approvals and publishing were not covered.
- IBM: audit behaviour and watsonx Orchestrate administration were not confirmed.
- Parasuraman and Manzey (2010) and Skitka and others (1999, 2000): only secondary summaries; omitted from the evidence table.
- Anthropic's "93 %" approval figure has no method in the post; the "97 %", "13.6 %", "861 staged attacks" and "one in three" figures were not found in primary sources and are not used.
- The Anthropic randomised trial has one task and a planted lean; it measures anchoring and does not test blind-first review.
- Studies listed in the research notes as unverified (Teplitskiy, Schickora, PERFORMS, Greszki, Landis and Koch bands, Tufano, Anderson, radiology fatigue, Ipeirotis) are not in the evidence table. The kappa interval is the notes' own arithmetic.
- Which EU AI Act dates are final: the Official Journal text of Regulation (EU) 2026/1744 was not read; dates are from Cuatrecasas, Orrick and DLA Piper and the Parliament's first-reading text. DLA Piper is internally inconsistent on the Article 50(2) date. Whether Articles 13, 14 and 26 were changed is unconfirmed. The Article 14 text is from a reproduction.
- Article 4: Gibson Dunn (before adoption) said it would be softened, while two other law-firm notes, seen only in search summaries, said the Parliament release was silent; the later Cuatrecasas and Orrick summaries report the amended wording.
- Article 50 timing, Article 95 codes and the application of GDPR Article 22 were not re-read for the section.
- Whether a given use case (for example collections) is high-risk, including Annex III 5(b), needs a lawyer.
- The European Accessibility Act scope: EUR-Lex was blocked in one pass and reported as partly read in another; the scope text is from secondary sources. One commentator claiming large-organisation intranets are in scope was not verified.
- EN 301 549 v4.1.1: its publication date comes from Deque and a law-firm article; the Official Journal citation date (moved from 30 November 2026 to 22 January 2027 per Deque) was not found.
- Section 508 status, employer duties under disability law, and WCAG 3.0 timing are search-level or reasoned.
- Component libraries: Fluent, MUI and Ant Design accessibility statements were not found or not read; licences for Carbon, MUI, Ant and shadcn were not read; the core patternfly/patternfly licence was not read.
- Browser versions for CHIPS and the Storage Access API were not obtained; Chrome's third-party cookie position is as of October 2025 with no later change found.
- Leak cases: the later ChatGPT mitigation, Slack's patch and the Microsoft, Aim and NVD pages for EchoLeak were not read; the EchoLeak fix and the Copilot Chat (June 2024) case are reported only.
- GOV.UK's four mandatory measures, Google HEART and the NCSC paper are search-level or unread; no source defining approval-queue measures was found.
- Salerno and others, Rosbach and others and Dhanorkar and others were read as abstracts only.
