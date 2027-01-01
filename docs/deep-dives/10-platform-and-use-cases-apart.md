# Deep dive 10 — The platform and its use cases apart, and the developer's way in

Nine deep dives designed what the platform does and who works around it. This one asks two questions that
come before anyone builds a second use case or lets a third party write one. The first is where the line runs
between the platform and what is built on it: at run time, in the repository, and in how a use case reaches a
running platform. The second is how a developer, a pipeline and a coding agent get in: through a generated
description of the interface, generated clients, a command line that signs a person in, and the platform's
capabilities offered over MCP. It compares the design with how the platforms it is measured against keep
their product apart from what runs on it and deliver the latter, with how API-first products treat their
interface description, with how command lines sign people in, and with what agent-facing products did in 2026.
It lays out the alternatives for each sub-step and records what changed in the design as a result.

- **Reviewed:** 2027-01-01, against vendor documentation, project repositories, two internet standards, one
  internet draft (by search result only), Python packaging and Docker Compose documentation, and the
  repository's own files. Pages were read on that day, most of them through a tool that answers questions
  about a page and does not return it; where that tool said a page did not state something, the claim is
  in the last section and not in the argument. Items seen only in search summaries are marked *reported*.
  No claim about a product rests on memory.
- **Scope:** English only. The platform's local runtime and the repository's layout; how a use case is
  delivered and reaches its systems; how `aep.sdk` is packaged; the interface description and the clients,
  command line and MCP server that sit on it. What the platform decides was designed in deep dives 01 to 09
  and is not reopened. The separate-repository end state is recorded, not scheduled.
- **Round 2 (2027-01-01):** two independent readers reviewed this work, one for the design and its evidence and one as the implementer; every finding was decided and is written through this document, ADR-027, ADR-028 and the documents below. The changes are in §3.3 (the loops, what a release does not carry, who may start the checks), §3.4 (two host settings; the network is not a control), §3.6 (what the compatibility check sees; the committed base), §3.8 (the server-side rules for a command-line token), §3.10 (the switch between consoles), §6 and §9.
- **Decision records:** [ADR-027](../decisions/ADR-027-platform-and-use-cases-apart.md) (apart),
  [ADR-028](../decisions/ADR-028-interface-description-clients-and-command-line.md) (the way in). ADR-027
  amends [ADR-014](../decisions/ADR-014-repository-layout.md); ADR-028 builds on
  [ADR-017](../decisions/ADR-017-mcp-posture.md) and [ADR-026](../decisions/ADR-026-one-console.md).
- **Authoritative design after this review:** [01 §1.1, §3.2, §7.1](../platform/01-architecture.md),
  [02 §1 and §6](../platform/02-contracts.md),
  [04 §2.1, §5.3 and §12](../platform/04-security-governance.md),
  [07 §2, §3.1, §4, §6.3 and §7](../platform/07-deployment-operations.md),
  [08 §2, §11 and §14](../platform/08-domain-pack-sdk.md),
  [usecases/02](../usecases/02-collections-pack.md).
- **Work packages affected:** new WP-4.6, WP-8.4 and WP-8.5 (seventy-five in all); changed WP-8.1, WP-9.1,
  WP-9.3 to WP-9.7, WP-11.3 and the commands of WP-5.2, WP-5.7, WP-6.x and M11 that name the compose
  invocation; WP-10.1 gets one added test; WP-5.2, WP-7.1 and WP-10.3 gain the linked consoles' sign-in (§3.10).

---

## 1. Findings in brief

The platform was built as a separate thing in code and as the same thing in everything else. The first use
case was planned inside the platform's tree, started by the platform's compose file, tested by the platform's
suite and reading the platform's own Postgres. The interface had a description that only a running
development process could produce, and no client; the one command line ran with the deployment's credentials.

| # | Finding | Why it matters | What changed |
|---|---|---|---|
| 1 | The platform's local stack is `deploy/compose/aep.yml` merged over the root `docker-compose.yml`, which belongs to an older demonstration application. The platform's databases (`aep`, `aep_test`, `keycloak`, `litellm`) live in that application's Postgres container and volume, and the root `.env` feeds both | The platform cannot be started, tested or deleted without the other application; a developer who changes `POSTGRES_PORT` for one changes it for the other; the platform's CI builds its database service from the other's credentials | The platform's compose file becomes a project of its own with its own Postgres; host port 5440; variables renamed so the shared `.env` cannot collide (§3.2, WP-4.6) |
| 2 | The first use case (M9) was planned as `domain_packs/collections_pack/`, autoloaded by the platform's compose file, tested from the platform's test suite, and calling the demonstration application's `api:8000` and `cube:4000` by names of a network it shares with the platform | A use case built that way cannot be handed to anyone: the way it arrives in production (a release through the registry) is never the way it arrives in development (an autoloaded directory) | The use case lives in `usecases/collections/` with its own compose fragment, tests and pipeline; it reaches a platform as a release and its systems by names its manifest lists (§3.3, §3.4) |
| 3 | The rule "a pack imports only `aep.sdk`" is mechanical, but `aep.sdk` is a sub-package of the platform's one distribution: a pack's own environment needs the whole platform installed to run its unit tests | The pack's real dependency is a web framework, an ORM and a database driver, and a third party cannot install that to write a manifest | `aep-sdk` is built as its own wheel from the same source tree (§3.5, WP-8.4) |
| 4 | The interface description is served only in development and test, produced in process by the console's type-generation step, and not kept anywhere | Nothing states what the interface is, so nothing can say that a change broke it; the console and every future client are written against "whatever the code does today" | The description is a committed, versioned file; CI fails on drift and on a breaking change with no version decision (§3.6, WP-8.4) |
| 5 | There is no client library. A script, a pipeline or a coding agent writes its own calls, its own retries, its own idempotency key and its own reading of the progress stream | Every caller repeats the same mistakes at the edges a generator cannot see: a POST retried without its key, an error body parsed by status code, a stream that is not resumed | Python and TypeScript clients generated from the description, each with a thin hand-written layer for those edges (§3.7, WP-8.4) |
| 6 | The `aep` command runs inside the deployment with the deployment's credentials, and its `--actor` is a name typed at the keyboard (04 §5.3). Nothing signs a person in from a terminal and calls the public interface | A developer's or an operator's day has to be done either in the console, or with a tool that is not an identity. The commands of the pack author's loop — validate, submit, follow the review — run as nobody in particular | A second executable, `aepctl`, built on the Python client, signing a person in with the device authorization grant (§3.8, WP-8.5) |
| 7 | Two steps of delivering a release have no public endpoint: starting the candidate evaluation a release needs (`aep eval run --release`) and its containment check (`aep guards containment --release`). Both are operator commands that run inside the deployment | A use case team that is not the platform team can submit a release and cannot make it activatable; "delivered like any third party's" is not true until they can | Two endpoints under `/v1/registry/releases/{release_id}/` and one to read a release's check runs, **accepted** and written into WP-8.1, with rules for who may call them, in which states, one at a time, at what cost and which run counts (§3.3) |
| 8 | The bundle builder (`build_bundle`) is planned inside the platform's registry module | A client that builds a bundle must produce the same bytes as the platform that later re-hashes it | It moves into `aep.sdk`, with no platform dependency (§3.5) |
| 9 | The `cube` service, the `cube_reader` role and the marts grant are in the platform's compose file and init script | They are the collections use case's systems | They move to the use case's compose fragment and its setup (§3.3) |
| 10 | The northbound MCP server (WP-10.1) is planned, and nothing places it beside the other ways in | A generated interface description invites a generated MCP server, which would offer every administration endpoint as a tool | It is built from the capability registry, and a test says so (§3.9) |

Three things the review confirmed and left alone: the public interface, with its permission checks, as the
only authority — none of the ways in adds any; the console (ADR-026) as the place where a person decides,
with a recent sign-in; and MCP as an adapter and never the internal abstraction (ADR-017).

### 1.1 The owner's own questions

The design started from three questions; the answers in short, with the evidence in §2 and the step in §3.

- **"Do we need a CLI?"** Yes, for one job: a developer's or an operator's day at a terminal, and a pipeline's
  unattended calls, under the person's own sign-in. Of the platforms whose command line was read — Airflow (`airflowctl`), Astronomer, Temporal, Databricks, Snowflake, LangGraph and Google's `agents-cli` — every one ships one; for Dagster, Kubernetes (`kubectl`) and AgentCore it was not read (§2.2). The existing
  `aep` command is the wrong tool for it, because it is the deployment's own and carries a typed name. So
  there are two executables, kept apart on purpose (§3.8).
- **"Do we need an SDK generated from the control plane's endpoints?"** Yes, and two: Python and TypeScript.
  Generation is what Databricks, Stripe and Kubernetes publish for their users (§2.3), and what the console
  needs in any case. The generated part is not enough by itself, so each client has a small written layer (§3.7).
- **"What is the latest trend of agentic platforms?"** Three observations, each with its evidence and its
  limits in §2.5: MCP and A2A now sit under one foundation (A2A's own page was read; the foundation's announcement was **reported, not read**); vendors that generate SDKs now generate MCP
  servers and command lines from the same description (vendor pages **read**); and "control plane" has become a product category (**reported, not read**: search summaries only).
  The design follows the first, borrows the second where it fits a small team, and is the third.
- **The experience problem — "the user has to switch between the open-source flow and the unified console
  flow".** Three answers, in §3.10. (1) Everyone who is not an operator or an engineer never leaves the console: nothing a person who asks,
  approves, reviews, owns or administers needs is in another tool's console (09), and the console's pages are built only on `/v1`. (2) The platform's own other surfaces — `aepctl`, the client, MCP — use one interface
  and one identity. (3) For the operator and the engineer, the console links to the tools' own consoles by id (09 §3.12) and, **where the tool's free edition allows it, one sign-in**: the tool signs in against the same realm; where it does not, the link says a second sign-in follows.
  What stays separate is the tools' own consoles and a data engineer's work in dbt and Airflow. The design says so and does not pretend otherwise.

---

## 2. What leading platforms do

All facts below are as of 1 January 2027. "Read" means the page text was processed in this work; where the
tool returned an answer about the page and not the page, and the answer said the page did not carry a fact,
the fact is not claimed. Items seen only in search summaries are marked *reported, not read*. Nothing here is legal advice.

### 2.1 What was compared

| Group | Why it was looked at | How well it could be read |
|---|---|---|
| Dagster, Airflow (with Astronomer's CLI), Temporal | Open-source platforms that run other people's code: how they keep the product and user code apart and how user code is delivered | Read on the page for Dagster's architecture, Airflow's bundles, Temporal's workers and CLI; the Astro CLI overview and login pages read but thin; Dagster's code-location page carried no architecture text |
| Databricks, Snowflake | Commercial platforms with a command line, generated SDKs and a packaging format for what runs on them | Databricks bundles, SDK list, sign-in page and the Python SDK's repository read; Snowflake CLI and Native Apps pages read |
| Kubernetes | The reference for a published, versioned interface description and generated clients | API concepts page read to its first 100 000 characters; client-library list read; the Python client's repository read |
| LangGraph (CLI), Amazon Bedrock AgentCore, Google's Agent Development Kit | Agent platforms: how an agent is packaged, deployed and called | LangGraph CLI and AgentCore overview read; ADK's front page read; AgentCore's starter-toolkit page was a redirect with no content |
| Stripe, GitHub, Microsoft (Kiota), oasdiff | API-first treatment of the description | Stripe's and GitHub's repositories, Kiota's overview and oasdiff's repository read |
| openapi-generator, openapi-python-client, openapi-typescript and openapi-fetch, Hey API, Kiota, Speakeasy, Fern, Stainless | Generators, open and commercial | Read on the page for each except Stainless (its documentation address redirects to Anthropic's announcement of acquiring it) |
| RFC 8628; gh, az, gcloud, Databricks, Astro, airflowctl | How command lines sign people in | RFC read; each vendor page read |
| MCP's architecture page, A2A's front page, search summaries for the Linux Foundation's foundation, for command lines against MCP, and for "control plane" | The agent-facing turn | First two read; the rest *reported, not read* |
| Python packaging guide, uv, Docker Compose, MDN | What the design rests on mechanically | Read |

### 2.2 How they keep the product and what is built on it apart

| Platform | Where the boundary is | How what is built on it is delivered | Its command line | Read on |
|---|---|---|---|---|
| Dagster (open source) | Three long-running services — the webserver, the daemon and one server per code location; the page says each code location "can only have one replica for its server" and shows user code as a service apart from the webserver and the daemon | A code location is served separately and named in a workspace file that "define[s] how to access and load your code" | — (not read) | Deployment architecture page |
| Airflow 3 | A DAG bundle is "a versioned unit of DAG code", a collection of DAG files and associated files; backends are local directory, Git, S3 and GCS, and only Git "does support versioning" | The bundle is configured into the deployment; a run records the commit it was created with | `airflowctl`: "A command-line tool for interacting with Apache Airflow instances through the Airflow REST API", "without direct access to the Airflow scheduler or webserver"; it "supports authentication using Airflow API tokens" with a keyring recommended, and some of its commands are generated from operation methods (the page does not say from the OpenAPI description) | DAG bundles page; airflowctl README |
| Astronomer (Airflow as a service) | — | Its CLI runs Airflow locally, parses and tests DAGs, and manages workspaces and deployments | `astro login` opens a browser; `--login-link` prints a URL for another device; `--token-login` takes a token for CI, containers and scripts | CLI overview and login pages |
| Temporal | "Worker Processes are external to a Temporal Service": application developers write and run them on their own infrastructure, and the service "does not execute your Workflow or Activity code" | The developer's own deployment of a worker | `temporal`: direct access to a service from a terminal, a development server (`temporal server start-dev`), configurable by environment variables and a TOML file; the page read did not state authentication or a JSON output option | Workers, CLI and setup pages |
| Databricks | Bundles ("Declarative Automation Bundles", formerly Asset Bundles) package "source files, metadata, and resource definitions" as one unit, with tests | `databricks` CLI validates, deploys and runs a bundle against a workspace; the page presents it as source control, review, testing and CI/CD | `databricks auth login` opens the browser; `--use-device-code` is offered for a machine that cannot; tokens are cached under `.databricks/token-cache.json` in the user's home; SDKs exist for Python, JavaScript, Go, Java and R, and the Python SDK says its clients "are generated from specification files that are synchronized from the main platform" and is marked Beta | Bundles, SDK and sign-in pages; SDK repository |
| Snowflake | A Native App is an application package — "data content, application logic, metadata, and setup script" plus a manifest — installed by the consumer, who must "grant privileges required by the application" | A listing (Marketplace or private); versions and patches released, updates rolled out gradually | Snowflake CLI "run[s] SQL, transfer[s] files, and deploy[s] Snowflake workloads"; Native Apps among them; `snow auth login` is marked preview; OIDC with workload identity federation for CI | CLI and Native Apps pages |
| Kubernetes | The API server publishes its own description: "Each Kubernetes cluster publishes the specification of the APIs that the cluster serves", OpenAPI v2 and v3, with v3 "the preferred method" | Officially maintained clients (SIG API Machinery) for C, .NET, Go, Haskell, Java, JavaScript, Perl, Python and Ruby; the Python client follows semantic versioning and a table names the "canonical source for OpenAPI spec" for each version and labels a "generated client's README" | `kubectl` (not read) | API concepts page; client-library list; Python client repository |
| LangGraph | The server "exposes all API endpoints for runs, threads, assistants, etc."; the CLI builds, runs and deploys it | `langgraph.json` declares graphs, dependencies and environment; `langgraph build` makes a Docker image; `langgraph deploy` builds and pushes one | `langgraph dev`, `build`, `up`, `deploy`; a Python SDK package (`langgraph_sdk`) appears on the page; the page names no client SDK of the server | CLI page |
| Amazon Bedrock AgentCore | Modular services — Runtime, Gateway, Identity, Memory, Policy, Registry, Evaluations and others — usable "together or independently", with "any open-source framework"; Runtime works with MCP and A2A | The overview points at "the AgentCore CLI" for getting started; what the CLI does was not read | AgentCore CLI (named, not read); the Gateway turns "APIs, Lambda functions, and existing services" into MCP tools | Overview page |
| Google ADK | Five open-source SDKs — Python, TypeScript, Go, Java, Kotlin | `agents-cli` scaffolds, evaluates and deploys to Agent Runtime, Cloud Run or GKE, "anywhere Docker or Kubernetes runs"; it can send a test request to a deployed agent over A2A | `agents-cli create`, `eval run`, `deploy`, `run` (the `adk` command's reference was not shown) | Front page |

What matters in this table:

- **Every product read keeps its platform and the user's code apart, and delivers the second as a unit the
  platform admits.** Dagster and Temporal run it in a separate process on the developer's side; Airflow, Databricks, Snowflake and LangGraph
  package it (bundle, bundle, application package, image) and install or deploy it through the platform's own
  interface. None asks the user to put it inside the platform's source tree.
- **Every platform read with a public command line has one that talks to its public interface with a
  person's or a machine's token.** Airflow's `airflowctl` works "without direct access to the Airflow scheduler or webserver", which is the same split as
  `aep` and `aepctl` (the page does not say why it was added or mention the command that runs inside the deployment).
- **What the command line does not decide is not stated by any page read**, so the decision to keep
  approvals and reviews out of `aepctl` rests on ADR-026 and 04 §5.3 and not on this table.
- **Renames and previews are frequent**: Databricks Asset Bundles are now "Declarative Automation Bundles"; the
  Databricks Python SDK is Beta; `snow auth login` is a preview; Google's ADK page now shows `agents-cli`.

### 2.3 How API-first products treat the interface description, and the generators

| Product | What it publishes | Stated use | Read on |
|---|---|---|---|
| Stripe | `stripe/openapi`: "OpenAPI specifications for Stripe's API" in JSON and YAML; `/latest/` ("Recommended. Latest GA release"), `/preview/`, a legacy v1-only folder; public `spec3` and SDK `spec3.sdk` variants | "Use these files to generate SDKs or client libraries"; no stability guarantee is stated on the page | Repository |
| GitHub | `github/rest-api-description`: OpenAPI 3.0 in `descriptions`, 3.1 in `descriptions-next`; a bundled and a dereferenced form; "this description is considered **stable** and generally available" | "Kept in sync with the description GitHub uses to validate API requests and to power contract tests"; pull requests to the description are not accepted; client generation is not mentioned | Repository |
| Kubernetes | As §2.2; v3 "a more comprehensive (lossless) representation"; fields such as `default`, `nullable` and `oneOf` are dropped from v2 | The reference for a cluster's own schemas | API concepts page |
| Microsoft Graph | Not confirmed on any page read (the Kiota overview does not name Graph) | — | — |
| oasdiff | `diff`, `breaking` ("only the changes that break existing API clients") and `changelog`; a GitHub Action; a way to list accepted changes in a file; Apache-2.0 | "Run it locally, in CI via the GitHub Action" | Repository |

The generators:

| Generator | What it is | Licence and status as read | Fit |
|---|---|---|---|
| OpenAPI Generator | One tool, very many target languages, server stubs and documentation; run through a Java tool or a pip wrapper | Apache-2.0; generated code "owned by the user"; 27 000 stars, 4 100 open issues, release 7.29.0; template directory supported; the README warns that untrusted specs or templates can cause security problems | Broad; heavy for two languages; the quality of its Python and TypeScript output and its OpenAPI 3.1 coverage were not read |
| `openapi-python-client` | "Generate modern Python clients from OpenAPI 3.0 and 3.1 documents"; output is a package with `client`, `api` and `models`; Ruff formatting | MIT; "still in development and does not support all OpenAPI features"; customisable by Jinja2 templates whose API "is undocumented and unstable" and by a config file | One language, written in Python, runs in the repository |
| `openapi-typescript` with `openapi-fetch` | Types from a description ("runtime-free"), and a 6 kB fetch wrapper ("virtually zero runtime") over them | MIT; supports 3.0 and 3.1; the introduction page says the project "is in maintenance mode" | Two small parts; the types half is what M11 already plans |
| Hey API (`@hey-api/openapi-ts`) | TypeScript SDK, types and schemas, with fetch, Axios, Next.js and other clients and 20+ plugins | Node 22+; "initial development: pin an exact version"; licence and version support not stated on the page read; FastAPI's own documentation names it for TypeScript clients | A fuller generator than the pair above, with a less settled interface |
| Kiota (Microsoft) | "A command line tool for generating an API client to call any OpenAPI-described API"; C#, Go, Java, PHP, Python, Ruby, TypeScript; builds on a core library; can generate a subset of an API | The page read did not give a licence or the stability of the Python and TypeScript generators (the languages page returned 404) | Designed for one description consumed in many languages; its runtime libraries are a further dependency |
| Speakeasy | SDKs, and "SDK or MCP" as artifacts; the CLI runs locally (`speakeasy run`) | The free tier generates "one SDK with up to 50 API methods"; a 14-day trial of the business tier | Commercial; this interface has far more than 50 operations |
| Fern | Nine SDK languages; handles auto-pagination, retries, OAuth token refresh and server-sent events | The page does not say whether the generators are open source, local or hosted, or what they cost | Commercial or unclear |
| Stainless | "SDKs, CLIs, and MCP servers" from an API description; generated every official Anthropic SDK | Acquired by Anthropic, announced 18 May 2026; the announcement does not say what happens to the service for other customers | **Disclosure:** this document's author is a model made by Anthropic. Stainless is rejected below on the criterion stated there (no hosted service, no dependency on a third party's commercial terms), which holds whoever owns it |

The FastAPI documentation says the framework "automatically generates OpenAPI 3.1 specifications, so any tool
you use must support this version", that operation ids are built from the function name, the path and the
method unless `generate_unique_id_function` says otherwise, and that cleaner ids can be made from the first tag and
the function name.

Implication: the leading API products publish their description as a file, label a release of it, and let
clients be generated; the open generators that fit a small team are the language-specific ones; the commercial
ones generate more surfaces (SDK, command line, MCP) and are priced or hosted accordingly.

### 2.4 How command lines sign people in

**The standard.** RFC 8628 defines the device authorization grant for "devices that have limited input
capabilities or lack a suitable browser": the client posts `client_id` (and `scope`) to a device endpoint and receives
`device_code`, `user_code`, `verification_uri`, optionally `verification_uri_complete`, `expires_in` and an
`interval` (5 seconds when absent); it polls the token endpoint and handles `authorization_pending`,
`slow_down` ("the interval MUST be increased by 5 seconds"), `access_denied` and `expired_token`. Its
security section asks servers to rate-limit user-code attempts and warns of **remote phishing**: an attacker
starts the flow on a device they control and tricks a person into approving it; the client should say that the
person is authorising a device, and show the code.

| Tool | How a person signs in | Where tokens are kept | Non-interactive | Read on |
|---|---|---|---|---|
| `gh` | A "web-based browser flow" by default; a one-time device code is copied with `--clipboard` | "The system credential store"; "a plain text file" if none; `--insecure-storage` forces plain text | `--with-token` from standard input; `GH_TOKEN` for "headless" use | `gh auth login` manual |
| `az` | Web Account Manager on Windows; a browser on Linux and macOS; if no browser can be opened it "initiates the device code flow"; `--use-device-code` forces it. Since September 2025 multifactor authentication is required for user identities in the command-line tools | A refresh token is stored; the page does not say where | Service principal or managed identity; passwords on the command line do not work with MFA | Azure CLI sign-in page |
| `gcloud` | A "web-based authorization flow"; `--no-browser` prints a command to run on a machine with a browser; `--no-launch-browser` prints a URL to paste | "The local credential store" (location not stated) | Not stated on the page | `gcloud auth login` reference |
| `databricks` | `auth login` opens a browser; `--use-device-code` for a machine that cannot | `.databricks/token-cache.json` in the home folder; one-hour tokens refreshed automatically | Service principals via the SDK's unified authentication (not read in full) | OAuth sign-in page; SDK repository |
| `astro` | Browser; `--login-link` for another device | Not stated | `--token-login` | Login page |
| `airflowctl` | Airflow API tokens | A keyring, when there is one; otherwise the token is passed to each command | — | README |
| `snow` | `auth login` (preview) or local OAuth; OIDC and workload identity federation for jobs | — | OIDC | CLI page |

What matters: the device grant, or its equivalent ("print a URL for another machine"), is what every tool offers
for a host with no browser, and a browser flow is the default otherwise; the common place for a token is the
operating system's credential store with a plain file as a labelled fallback; every tool has a separate route
for machines. **This platform has a rule that no client of its identity provider accepts the password grant**
(04 §2.1), which is why the design needs a flow that sends a person to the identity provider's own page.
Keycloak documents an endpoint for the device grant, callable "by confidential or public clients"; the
community design document (a search snippet, not read in full) names the switch "OAuth 2.0 Device
Authorization Grant Enabled" and a per-client polling interval that overrides the realm's, default five seconds.
Whether a device-grant token carries `auth_time`, whether the grant can carry `max_age` or `acr_values`, and
whether Keycloak rate-limits user-code attempts were not confirmed (§9).

### 2.5 The agent-facing turn

- **Two protocols under one foundation.** A search summary of the Linux Foundation's announcement (*reported, not
  read*) says it formed the Agentic AI Foundation on 9 December 2025 with MCP, goose and AGENTS.md as founding
  projects, and lists Anthropic, Block, OpenAI, Amazon Web Services, Google, Microsoft and others among its
  members. A2A's own front page (read) says "Neutral governance" under the Linux Foundation and carries the
  headline "A2A joins the Agentic AI Foundation"; the announcement of that step was not read. A2A's page calls MCP and
  A2A complementary: MCP connects an agent to tools, APIs and data; A2A connects it to other agents.
- **MCP itself.** The architecture page read is for protocol version 2026-07-28: stateless, every request
  carries the protocol version and capabilities in `_meta`; `server/discover`; tools, resources and prompts;
  streamable HTTP with OAuth recommended; an opt-in `subscriptions/listen` stream; a Tasks extension for
  long-running requests; roots, sampling and logging deprecated; "progressive tool discovery" for clients that
  federate many servers.
- **One description, several surfaces.** Stainless's announcement says its customers generate "SDKs, CLIs, and MCP
  servers"; Speakeasy's page offers "SDK or MCP" as the artifact; AgentCore's Gateway turns "APIs, Lambda functions, and existing services" into
  MCP tools; Google's `agents-cli` deploys and tests agents from a terminal.
- **What the generated server does to a tool list.** Speakeasy's write-up of fifty production servers: a server
  that offers one tool per operation makes the model "confused as its context window is overwhelmed" at about 200
  tools; GitHub's 500-plus operations are the example; the remedies are to prune the description first, to disable
  operations with a generator key, to write descriptions that say when to use each, and to scope by
  read and write on the server ("GET/HEAD operations to `read` and POST, PUT, DELETE and PATCH to `write`").
  A search summary (*reported, not read*) shows the same advice in several vendor posts and projects, and
  one developer who exposed 207 endpoints unpruned on purpose.
- **Command lines as an agent interface.** Search summaries (*reported, not read*) show a 2026 debate, mostly
  from vendors with a stake: CLIs are composable and cheap in context, MCP is standard and scoped; one post
  reports a split — CLI for the inner development loop, MCP for multi-user and enterprise systems — and
  another reports that Google shipped one command line for Workspace "that also offers an optional MCP mode". No
  controlled comparison was found.
- **"Control plane" as a category.** Search summaries (*reported, not read*): IBM defines an agent control plane as "the
  system that deploys, operates, monitors and governs AI agents across an organization"; Snowflake puts it
  "above those agent runtimes, applying identity, policy, monitoring and lifecycle controls"; Forrester is said to track it as a
  category and to report that 79 % of vendors it surveyed recognise it as one; Futurum published a five-layer
  framework in April 2026. The same summaries say the definitions overlap with each seller's product.

Implication: the fashion is to generate every surface from the description. What is worth taking from it is the
single source; what is not is the default of one tool per operation.

### 2.6 What they have in common — and what none was found to give

Seen at several of those compared (a list of what was read, not a survey):

- A platform that keeps user code apart and admits it as a unit: Dagster, Temporal, Airflow, Databricks, Snowflake, LangGraph.
- A command line on the public interface with a browser sign-in, a device or link variant for a host with no browser, and a token route for CI:
  `gh`, `az`, `gcloud`, `databricks`, `astro`, `airflowctl`.
- A published, versioned description with generated clients: Stripe, GitHub, Kubernetes, Databricks.
- Tokens in the operating system's credential store with a plain file as a named fallback: `gh`, `airflowctl` (keyring), `databricks` (a file).

Not found in what was read:

- A page that states how a compatibility check on the description is run and what counts as breaking at Stripe or GitHub.
- The CLI's treatment of decisions that a platform's console owns: no page read says whether approvals are commands anywhere.
- A vendor page that shows a generated MCP server restricted to a platform's read-only capabilities; Speakeasy's scopes are the nearest.
- Kiota's Python and TypeScript stability, the Python quality and OpenAPI 3.1 coverage of OpenAPI Generator, and the licences of Hey API and Fern.
- How `aepctl`'s sign-in interacts with Keycloak's step-up (§9).
- Primary evidence for the items marked *reported, not read* in §2.5.

### 2.7 What the linked consoles' pages say about signing in

Read on 1 January 2027 for §3.10 (each through a tool that answers questions about a page):

| Tool | What its page says | What it does not say |
|---|---|---|
| Grafana, generic OAuth | "If your OAuth2 provider is not listed, you can use Generic OAuth authentication"; the provider must return OpenID UserInfo-compatible information such as a `sub` claim; `role_attribute_path` (JMESPath, evaluated against the ID token, then UserInfo, then the access token) gives `None`, `Viewer`, `Editor`, `Admin` or `GrafanaAdmin`; with `role_attribute_strict = true` a user with no valid role is denied. Its Keycloak page shows a client `grafana-oauth`, an `auth_url` at the realm's endpoint and a `role_attribute_path` over Keycloak roles | Only team synchronisation is marked "Available in Grafana Enterprise and Grafana Cloud". Neither page says in so many words that the generic or the Keycloak setting is in the open-source edition |
| Temporal web UI | `TEMPORAL_AUTH_ENABLED`, `TEMPORAL_AUTH_TYPE` (only `oidc` is supported), `TEMPORAL_AUTH_PROVIDER_URL`, `TEMPORAL_AUTH_CLIENT_ID`, `TEMPORAL_AUTH_CLIENT_SECRET`, `TEMPORAL_AUTH_CALLBACK_URL`, `TEMPORAL_AUTH_SCOPES`; "the Web UI Server uses only the first provider in the list"; the auth section "controls who can access the Web UI, not authorization against the Temporal Service" | The page does not say which edition |
| Langfuse (self-hosted) | A built-in Keycloak provider (`AUTH_KEYCLOAK_*`) and a custom OAuth provider (`AUTH_CUSTOM_CLIENT_ID`, `…_CLIENT_SECRET`, `…_ISSUER`, `…_NAME`; callback `/api/auth/callback/custom`); its licence page says "All core Langfuse features and APIs are available in the open-source edition without a license key" and lists what an enterprise key adds (project-level roles, audit logs, SCIM and others) | Neither page says whether SSO is open-source; the licence page does not list it among the enterprise additions |
| MLflow | No built-in single sign-on: "by installing a custom plugin or using a reverse proxy"; the plugin `mlflow-oidc-auth` is "community-maintained"; the reverse-proxy route is oauth2-proxy | — |
| LiteLLM, Opik | As deep dive 09 §2: LiteLLM's free edition limits single sign-on to five users; Opik's open-source edition has no user management | (not re-read here) |
| Oasdiff, for §3.6 | `oasdiff breaking --fail-on ERR` "exits with return code 1 when there is an error"; `ERR` is "a definite breaking change", `WARN` "one that cannot be confirmed from the spec"; `--fail-on WARN` fails on either | — |
| Keycloak themes | A theme is a folder of FreeMarker templates, message bundles, styles and a `theme.properties`; types are login, account, admin, email and welcome; a theme is a folder under `themes/` or a JAR in `providers/`; a login theme's messages are under `login/messages/` | The pages read do not mention the device verification or consent pages, so that the device pages take their text from the login theme is **not confirmed** |

Not read, and therefore not claimed: that Keycloak's device grant shows consent, its per-client switch's attribute name, the device code lifespan and polling settings' names, and any rate limit on user codes. The Server Administration Guide's first 400 000 characters carry no section on the device grant; the OIDC layers page documents the device endpoint and says it "can be invoked by confidential or public clients" and says nothing of consent, `max_age` or `auth_time`.

---

## 3. The step in detail

### 3.1 Where the line runs today

Four couplings, each checked in the repository:

| Coupling | Evidence | Consequence |
|---|---|---|
| Compose | `deploy/compose/aep.yml` says "Merged into the root file, never run alone"; its services depend on `postgres` of the root file; `make aep-up` and the tests' URLs assume one server | One stack, two owners |
| Data and `.env` | The platform's four databases are in the demonstration application's `pgdata`; both read the root `.env`, where `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_PORT` are the demonstration application's; `tests/support/db.py` reads them too | A change for one application changes the other |
| The first use case | `domain_packs/collections_pack/`, `AEP_PACKS_AUTOLOAD=sample_pack,collections_pack`, `aep/tests/integration/test_collections_pack.py`, `api:8000` and `cube:4000` | The platform's tree, image, pipeline and tests hold a use case |
| The SDK | `aep.sdk` is in the platform's wheel | A pack cannot be developed against only what it may import |

Code is already apart: import contracts forbid the platform from importing a pack and a pack from importing
anything but `aep.sdk`.

### 3.2 A1 — the platform's runtime stands alone

**Decision.** `deploy/compose/aep.yml` is a compose project of its own (`name: aep`) with its own `postgres`
service (same image line and digest) and volume. It is started alone, with `--project-directory .` so that
relative paths and `.env` resolve from the repository root. Host port of Postgres: 5440, bound to
`127.0.0.1`. The platform's variables are `AEP_PG_SUPERUSER`, `AEP_PG_PASSWORD` and `AEP_PG_PORT`; nothing of the platform reads
a name the demonstration application reads. Every other host port is unchanged and none collides with the
other application's (5432, 8000, 3000, 8081, 4000, 8080). `make aep-up`, `aep-down`, `aep-reset-identity`,
`aep-test-int`, the settings defaults, `.env.example` and the CI workflow use the new file alone. The
demonstration application's compose file is not changed, and neither is any of its make targets: `make stack-up` and
`make stack-down` start and stop that application and nothing else; no platform document lists them as a
prerequisite any more. The databases that exist in the old Postgres are left, and a runbook line says how to remove them.

One correction to the brief's wording: it lists `make stack-up` and `make stack-down` among the targets that
"use it alone". They belong to the demonstration application, whose own documents and users call them, and
the rule of this review is that the application is not changed; they are therefore left as they are and the
platform's are `aep-up` and `aep-down`. Whether the owner wants a platform alias under those names is §9.

| Alternative | Why not |
|---|---|
| Keep the merge; move only the use case | The platform still cannot start, test or be deleted without the other application, and the `.env` collision stays |
| Compose `include:` of the root file | It makes the other application's services part of the platform's model; the dependency the review removes is the dependency `include:` would declare |
| One Postgres server shared deliberately, as infrastructure, with its own compose project both join | A third project to start first, for two stacks that need nothing from each other; the platform's tests clean up through a superuser, which would then be a superuser of the other application's data |
| Rename the demonstration application's variables | Changes a file the review leaves alone, and its documents |
| A profile to switch between merged and standalone | Two ways to start the platform, one of them untested; the review's aim is a single way |
| Separate repositories now | The SDK is not stable (§3.5) and the split cost — versioning, two pipelines, cross-repository change — is paid before anything needs it; it is the end state (A3, §9) |

The new compose file's one addition is a network, `aep-usecases` (§3.4). Its cost is a fresh, empty database on first start
(the seed refills it), which plan rule 7a permits because nothing shared is reset: the old databases stay.

### 3.3 A2 — a use case is delivered like any third party's

**Layout.**

```
usecases/
  collections/
    pack/                   # the pack: pack.yaml, intents/, capabilities/, … (was domain_packs/collections_pack/)
    compose.yml             # the systems the use case needs, merged over the demonstration application's file
    Makefile targets        # collections-up, collections-pipeline-up, collections-down, collections-test, collections-e2e, collections-release, collections-release-dev (in the root Makefile, section "collections")
    pyproject.toml          # dev dependencies: aep-sdk and aepctl; pack tests and end-to-end tests
    tests/unit/             # the pack's tests, with aep.sdk.testing
    tests/e2e/              # against a running platform through aep-client, as a person and as a machine
    README.md
.github/workflows/collections.yml
domain_packs/
  sample_pack/              # the platform's conformance sample, the only pack the platform's compose autoloads
```

The pack's id stays `collections_pack` (02 §2's grammar and every manifest id are unchanged); only the
directory moves. The components the use case changes in the demonstration application — `api/`, `cube/`,
`anz_banking/`, `web/` — stay where they are: they are that application's, and M9's work packages
already say they change "only by the M9 work packages".

**How it reaches a platform.** By the path every third party's pack takes (08 §9 and WP-8.1): the pack directory
is built into a deterministic bundle, submitted through the registry API by a signed-in person or a
pipeline's service identity, validated, evaluated, reviewed and activated, and enabled for a tenant. The
platform's development autoloader stays, for the sample pack only.

**Who submits.** The registry is the deployment's, not a tenant's (04 §4.7): the caller of every registry call is a subject of the operator tenant. A use case team's pipeline is therefore a service client **registered in the operator tenant with the one permission `platform.registry.submit`, by the platform's operator** (04 §3.8). That is what "delivered like a third party's" costs the platform team: one registration per use case team.

**The developer's three loops.** The design said delivery is a release and left the day-to-day loop unsaid. It is three loops, each with its cost:

1. **Inner loop — seconds, no platform.** The pack's own tests with `aep.sdk.testing`; `opa test` for its policies; `aepctl pack validate` against a running platform (the server validates; no release is made).
2. **Try it — about a minute, development only.** `make collections-release-dev` builds the bundle with a development version (`<version>-dev.<n>`, generated: `n` is the UTC build time as digits, `YYYYMMDDHHMMSS`, so it needs no lookup and only grows; semantic versioning orders a pre-release before the release, and numeric identifiers numerically, so a development release never outranks the real one. Because an item version belongs to one release (08 §9), the build stamps the suffix on the pack's version and on every item's version and exact reference in a temporary copy — `aep.sdk.bundle.stamp_dev_version`, WP-8.1 — and never touches the pack's files), submits it, starts the mock evaluation and the containment check, waits for both, and then a **development-only** script moves the release through review and activation as the seeded reviewers. The script refuses unless the platform reports its environment as `dev` (the field `environment` of `GET /v1/me`, 02 §6, added for it; a platform that does not serve it is refused too), and it cannot work elsewhere because the seeded reviewers exist only in the development realm. No loop skips validation, evaluation or the containment check.
3. **Deliver — the real path.** The same commands up to submission; people review and activate in the console.

**What a release does not carry.** Two things a pack has are not delivered by its bundle: its **policy** and its **Python code**.
The pack's Rego reaches the policy engine through the deployment's bundle build (`aep policies build --pack`, `AEP_EXTRA_PACK_DIRS`), and activation checks that the hash of the pack's policy is in the running bundle. Who rebuilds and reloads: in development, `make aep-policies` (the policy engine runs with `--watch` on the build directory and reloads by itself; no service is restarted); in production, the operator's bundle pipeline. The pack's Python reaches the process through the platform image (08 §10.1, B8 below). **A release alone delivers a pack whose policy and code the deployment already holds; a change to either is an operator's change first.**

Three limits are stated, not hidden:

1. **Only a manifest-only pack is delivered by release alone.** A `trusted_in_process` pack ships Python that
   reaches the platform through the image build (WP-8.1: "a pack upload never writes executable code to disk"). The collections pack
   is manifest-only (WP-9.3: "no `pythonPackage`; with the Cube tools declarative, the pack ships no code that runs inside the platform"),
   so it qualifies. A use case with Python tools publishes them as a wheel; the platform's image build takes the wheels to install and their hashes from `deploy/image/pack-wheels.txt` (build argument `AEP_PACK_WHEELS`); at activation the registry compares the installed distribution's name, version and file hashes with what the bundle declares and refuses a mismatch (08 §10.1). While everything is in one repository the platform's pipeline builds that image; a `trusted_in_process` pack runs in the platform's process, which is the strongest coupling there is and the reason such a pack is reviewed as code.
2. **Two steps of a release had no endpoint** (§1, finding 7): starting the candidate evaluation and the
   containment check. Both are `aep` commands that run inside the deployment, and a third party could submit a release and not finish it. **Three endpoints are accepted** and written into WP-8.1 and 02 §6:
   `POST /v1/registry/releases/{release_id}/evaluations`, `POST /v1/registry/releases/{release_id}/containment-checks` and `GET /v1/registry/releases/{release_id}/checks`. They are deliberately
   **not** under `/v1/admin`, because a non-`GET` there needs a recent sign-in (02 §6) and evidence generation is
   not a decision: a pipeline's service identity must be able to call them. Rules:
   - *Who*: a subject of the operator tenant holding `platform.registry.submit` (above).
   - *States*: only a release waiting for its evidence or its review (`validated`, `security_review`, `approved`); otherwise `409 conflict.state`.
   - *One at a time*: one run in flight per release and kind, else `409 conflict.state` naming the running run; the containment check uses one tenant for the whole deployment, so one containment run in the deployment — a start while another release's runs answers `409` with `Retry-After`. Both accept `Idempotency-Key`.
   - *Cost*: `mode: "mock"` costs no model call; `mode: "live"` needs a second permission, `platform.registry.evaluate_live`, which the submit permission does not imply, and is charged to the evaluation budget the harness already uses (06 §6.5); at most `AEP_RELEASE_CHECK_STARTS_PER_DAY` (default 10) starts per release and kind per day, else `429`.
   - *Which run counts*: activation reads, for each suite the release must pass, the **latest completed run for the release's content hash**; a run of a subset of suites says nothing about the others, and a suite with no completed run blocks activation. The review bundle lists **every** run with who started it, so a submitter who runs a live evaluation until it passes is visible to the reviewer; the gate's intervals (deep dive 08) are what make a lucky pass rare.
   - *How it runs and how it is read*: the endpoint writes the run row in status `queued` and returns `202`; one job of the existing job loop claims queued runs (`for update skip locked`) and calls the function the operator's command calls (`aep eval run --release` is WP-8.1's own). Without a process running the job loop the run stays `queued`, and `aepctl … --wait` says so after a stated time; a containment start without the durable engine answers `503 workflow.durable_engine_unavailable` (06 §8.2). A submitter reads the evidence from `GET …/checks`, not from the operator's evaluation pages, which is why WP-9.3 does not wait for WP-11.1.
3. **A pack's policy reaches the policy engine through the platform's bundle build**, for every pack (04 §4.2; activation checks the policy hash against the running bundle). For a pack outside `domain_packs/` the build must be told where it is: `aep policies build --pack DIR` (added to WP-8.1) and, locally, `AEP_EXTRA_PACK_DIRS` in `.env`; in production the platform team's bundle pipeline, a reviewed step before activation. A use case team cannot put a rule into the engine alone, which is the intended separation of duties.

**The use case's own systems.** `usecases/collections/compose.yml` is a fragment merged over the demonstration application's file — that application *is* the collections system —
with `docker compose -f docker-compose.yml -f usecases/collections/compose.yml`. It adds the `cube` service (moved out of the platform's
compose, 07 §2.1) and a one-shot `cube_reader` role and grant in the warehouse it reads (moved out of `init-aep.sh`), and it attaches `api` and `cube` to
the platform's network under aliases (§3.4). It does not change the demonstration application's file. Its project name is the demonstration
application's, so the warehouse volume, and the data in it, are the same.

| Alternative | Why not |
|---|---|
| Keep `domain_packs/<use case>/` and autoload it | The development path differs from the production path in exactly the steps a use case team must get right: validation, evaluation, review, activation |
| A pack directory mounted into the platform's container by the use case's compose | The same, with one more place that names the platform's path |
| The use case's compose included by the platform's | The platform would know which use cases exist; the review's rule is that it does not |
| The pack in its own repository now | §3.2, last row |
| Run the use case's tests from the platform's suite | A use case's failures block the platform's merge, and the reverse |

### 3.4 How a use case's systems are reached

A manifest's tool lists the hosts it calls (`egress.allowedHosts`); the operator admits a host in **two settings**: `AEP_INTERNAL_HOSTS` (the host may be called; 07 §2.3 and 02 §20.8: a host not admitted is outside, and a capability over it must say
`externalCommunication: true`) and `AEP_FIRST_PARTY_HOSTS` (default `api,cube`; the host may be sent the platform's transaction token, which acts for a person — a tool that uses `transaction_token`, or a semantic model's `baseUrl`, must name only such hosts, so with the hosts renamed the collections pack does not validate until both settings hold its names). Admit a host to the second only when the system behind it verifies the token (02 §18). Compose does not forward `.env` into containers, so the platform's compose file passes both settings into `aep-api` and `aep-worker` (and the seed's `aep-migrate`) with today's defaults, and `.env.example` documents both. Locally, the names must also resolve.

**Decision.** The platform's compose file declares a network named `aep-usecases` (`name:` fixed, so no project prefix is added),
and attaches to it `aep-api`, `keycloak` (and `aep-worker` once it exists) — nothing else. A use case's fragment declares
the network `external: true` and attaches its services under aliases that carry the use case's name:
`collections-api` and `collections-cube`. Manifests list `collections-api:8000` and `collections-cube:4000`; the
developer puts both names in `AEP_INTERNAL_HOSTS` and in `AEP_FIRST_PARTY_HOSTS` (in `.env`, read by the platform's compose file), and `make collections-up`
checks that the platform's `aep-api` sees them in both and prints the line to add when it does not. A durable tool call is made from the worker, so the worker joins the network and carries the same two settings (WP-5.2). Keys: the use case's API and Cube fetch the platform's
transaction-token keys from `http://aep-api:8100/v1/.well-known/jwks.json` (02 §6 lists that route) and Keycloak's from
`http://keycloak:8080/realms/aep/protocol/openid-connect/certs`; both names resolve on the shared network. The Compose file reference says of an external network that Compose "doesn't attempt to create these
networks, and returns an error if one doesn't exist", so the platform must be up first, and the `name` is "used as is and is not scoped with the project name".

| Alternative | Why not |
|---|---|
| Publish the use case's ports on the host and have the platform call `host.docker.internal` | Host-dependent (Linux differs), and the names in the manifest would be a development-only spelling |
| The platform joins the use case's network | The platform would need to know every use case's network |
| One flat network both projects always join, created by a make target | A make target that must have run first, invisible in the compose file; the platform creating it is visible and idempotent |
| Every platform service on the shared network | More reachable than needed: Postgres, OPA and the model gateway have no business being resolvable by a use case's containers |
| A hard-coded `AEP_INTERNAL_HOSTS` with the use case's names in the platform's compose file | The platform would list its use cases |

A third offering is a mount for scripted model responses: `mock-llm` reads the fixtures of `domain_packs/` and of one more directory, `AEP_EXTRA_FIXTURES_DIR`, which a use case sets in `.env` to its own pack, so that the platform's compose file never names a use case (WP-4.6).

**The network is a convenience of the local stack, not a control.** True statements only: a container on `aep-usecases` reaches **every port** of `aep-api` and of `keycloak` — the identity provider's administration console, with the development bootstrap password included; any compose project on the host may join a network by its name; two fragments may claim one alias, and the platform would then send a transaction token to whichever answers (so an alias carries the use case's name, and the fragment's own test asserts who answers it); and use cases on the network reach each other. None of it is a boundary. In production the reach between the platform and a use case's systems is the operator's network policy (07 §5), and what protects a use case's system is that it verifies the platform's token. `.env.example` says the development identity provider's administrator password is a development value.

### 3.5 The SDK as its own wheel

**The problem.** `aep.sdk` (about six small modules: `tools`, `contract`, `pack_yaml`, `testing`, and from WP-8.4 `bundle`) imports only
pydantic, PyYAML, httpx and the standard library, but it is installed today only as part of `aep`, whose dependencies
include FastAPI, SQLAlchemy, asyncpg, Alembic and the cryptography library.

**Alternatives.**

| Option | What it is | For | Against |
|---|---|---|---|
| **B. One source tree, two wheels** (chosen) | `aep/src/aep/sdk/` stays where it is. A build step copies it into a temporary tree and builds `aep-sdk` (a wheel with `aep/sdk/**` and no `aep/__init__.py`, so `aep` is a namespace package in an environment that has only the SDK). The platform's wheel is unchanged and still contains the SDK | No code moves; import contracts and every path in the documents stay; can be done in one work package | Two wheels contain the same files: installing both into one environment is unsupported. **A guard stops it, not the documentation**: `aep.sdk.__init__` checks at import, with `importlib.metadata`, that the platform's distribution and `aep-sdk` are not both installed and raises `ImportError` naming both and what to uninstall (`test_two_wheels_in_one_environment_fail_loudly`, which builds both into one throwaway environment); a second test asserts the SDK's file list is a subset of the platform's. Packaging by copy must be tested |
| A. A real split: `sdk/` as a distribution and `aep` as a PEP 420 namespace | The SDK's source moves to `sdk/src/aep/sdk/`; the platform distribution drops `aep/__init__.py` and depends on `aep-sdk` | The clean end state; the one A3 needs | The Python Packaging Guide is explicit that "every distribution that uses the namespace package omits the `__init__.py`", so `aep.__version__` and its five importers move; the import-linter layers and mypy's view of a namespace root must be re-checked; an uv workspace (one lock, editable members) helps development; larger and riskier than the need today |
| C. Rename the import to `aep_sdk` | A separate top-level package | Simple packaging | Every pack, document and the contract "imports only `aep.sdk`" change at once |
| D. Install the platform wheel in a pack's environment | Do nothing | No work | A pack's environment carries a web framework, an ORM and a database driver; the review's finding 3 stays |
| E. Vendor a copy of the SDK into each pack | | No dependency | Drift |

**Decision.** B now, A at the separate-repository step (§9, with what must be true first). `aep-sdk` has its own
version, recorded in the pack's `compatibility` block next to the platform range (08 §14 gets one sentence: the SDK's major is the pack contract's
major). `aep.sdk.bundle.build_bundle` is the one bundle builder; the platform's `extract_bundle` stays in
`aep.registry` and reads the same format. `aep.sdk.testing`'s fixtures work with nothing but the SDK installed. Dependencies:
pydantic, PyYAML, httpx, jsonschema if `contract` needs it — listed by a test that walks the imports.

Until the SDK is published to an index, a use case gets it from a build output: `make aep-sdk-build` writes `dist/sdk/aep_sdk-<version>-py3-none-any.whl`,
and the use case's `pyproject.toml` names that directory as a find-links location. (Whether Hatch can build a wheel from a path outside
its project root was not confirmed; the copy-then-build step is the way that does not depend on the answer.)

### 3.6 B1 — the interface description is a contract

**Decision.** The OpenAPI document is generated from the application by `aep openapi export` (no database, no network: the application is built without its container and
`app.openapi()` is called, as M11 already does for its types), written in canonical form (sorted keys, two-space indent, one trailing newline) to
`aep/openapi/openapi.json`, and committed. Three checks run in CI and in `make`:

1. **Drift.** `aep openapi export --check` fails when the file differs from what the code produces. Every work package that changes an endpoint regenerates the file in the same pull request, like the lock file.
2. **Compatibility.** `oasdiff breaking … --fail-on ERR` between the **committed file `aep/openapi/released.json`** — the description as of the last release, replaced by the release procedure (07 §6.3) in the release's own commit — and the working copy fails on any change
   that is a definite break (`ERR`), unless the change is listed in `aep/openapi/acknowledged.yaml` (each entry has its three fields and names an ADR that exists; a unit test says so) and the
   description's major version was raised. Inside `/v1` that means in practice: no breaking change. Warnings (`WARN`, a change that cannot be confirmed from the description) are printed and do not fail. `--fail-on ERR` is on oasdiff's breaking-changes page, which was read (§2.7). Until the first release there is no `released.json`: the job says so and passes. No git tag and no fetch depth is involved. (Which individual checks oasdiff runs was not stated on the page read; `checks changelog` lists them and WP-8.4 records the list in the report.)
3. **Quality of the description.** Every operation has one tag, a summary and an `operationId` built from the tag and the function name
   (`generate_unique_id_function`, as FastAPI documents), unique and matching `^[a-z][a-z0-9_]*$`; every 4xx and 5xx response names the Problem Details schema
   (`application/problem+json`, RFC 9457, 02 §4.1); every `POST` that accepts it declares `Idempotency-Key`; every list is a `Page`; the route's
   recent-sign-in marker (M11's `route.openapi_extra`) appears as `x-aep-recent-sign-in`.

`info.version` is the *interface* version (semantic; additive change raises the minor), independent of the platform's. The file is
released with each platform release, together with the two clients, the command line and the SDK wheel (07 §6.3). Serving it at run time stays as
it is: off outside development and test. No reason to change it was found; a deployment that wants the file has it as a release artifact, and the
clients are built before anything runs.

**What the compatibility check sees is the shape of requests and responses.** It does not see behaviour, permissions, the event stream's event types or a new refusal. For what it cannot see, `test_route_rules_snapshot` (WP-8.4) compares every operation's permission, its `x-aep-recent-sign-in` and its `x-aep-cli` mark with a committed snapshot, and the event types of 02 §5.4 the same way; a difference fails until the snapshot is regenerated in the same pull request, which makes the change visible in review. The snapshot starts with permissions and gains each mark with the work package that introduces it.

What the description cannot say, and the written layer therefore does: the event stream (`GET /v1/requests/{id}/events` is `text/event-stream`;
the events' shapes are in 02 §5.4 and the client types them by hand), the bundle upload as a stream, and the rules that live in prose — for example
that a machine's `input.text` is `422`.

| Alternative | Why not |
|---|---|
| Serve `/openapi.json` in every environment | Exposes the full surface, including administration, to whoever reaches the port; the file is a release artifact and is the same text |
| Generate in CI only, do not commit | Nothing to diff: compatibility needs two versions side by side |
| Write the description first and generate the code from it | The application is the source of truth for validation, permissions and the Problem shapes; a spec-first flow would be a second source to keep equal, at the cost of the test that keeps it equal |
| A breaking-change check by hand at review | The console and every client depend on it; a reviewer does not see a removed enum value |
| Another diff tool | oasdiff is what was found, read and licensed Apache-2.0, with a GitHub Action; no other was compared |

### 3.7 B2 — clients are generated, not written

**Decision.** Python: **`openapi-python-client`**, exact version pinned. TypeScript: **`openapi-typescript` and
`openapi-fetch`**, exact versions pinned, the pair M11 already uses for types. Both read the committed file; both
output is committed under `clients/python/src/aep_client/_generated/` and `clients/typescript/src/generated/`
and is never edited; a drift check regenerates and compares.

Why these for a small team:

- **They run in the repository.** No hosted service, no account, no free-tier limit (Speakeasy's free tier covers one SDK of up to 50 methods; this interface has far more),
  no question about what a commercial owner does next (Stainless, Fern's unstated terms).
- **Each does one language, with a stated version range that includes 3.1**, which FastAPI's output requires ("any tool you use must support this version").
  OpenAPI Generator's 3.1 coverage and its Python quality were not read; Kiota's Python and TypeScript stability were not read; Kiota's runtime libraries are a
  further dependency. The open generators that were read and fit are the two chosen and Hey API.
- **The Python generator is written in Python with Jinja2 templates**, which a team that writes Python can read and patch; the page warns
  that the template interface is "undocumented and unstable", so the design uses the config file, not template overrides, and writes what the generator
  does badly in a hand-written layer instead of patching it.
- **The TypeScript pair is types plus a 6 kB wrapper with "virtually zero runtime"**: what the console's browser code needs and nothing more. The generator is
  "in maintenance mode" by its own introduction page: the review accepts that because the output is types, whose stability is what the
  console needs, and records it under "revisit" — Hey API is the alternative, pre-1.0 and fuller.

What the generated part does not do, and the written layer therefore does (the same list in both languages; the layer is small, about a dozen modules each):

| Concern | What the layer does |
|---|---|
| Signing in and refreshing | A `TokenSource` interface with: a static token; client credentials for a machine (fetches, caches until a minute before expiry); a refreshing user token (refresh-token rotation written back under a file lock, 04 §2.1 has rotation on); and the device-flow sign-in of RFC 8628 (Python only; the terminal is where it is needed). The TypeScript client has, besides the bearer source, a *session* source for the console's own server: cookie, `X-AEP-CSRF` header, no token in the browser (04 §9.9) |
| `Idempotency-Key` | Created for every `POST` that accepts one and kept across the client's own retries; an explicit key can be given. A `POST` with no key is never retried automatically |
| Errors | The Problem body (02 §4.1) becomes a typed error: `ProblemError` with `status`, `code`, `detail`, `reason`, `request_id`, `trace_id`, `errors`, and a subclass per category (authentication, step-up required — carrying the RFC 9470 challenge's `acr_values` and `max_age` — authorization, not found, conflict, validation, rate limited with `Retry-After`, unavailable). Callers test the `code`, never the text |
| Pagination | One iterator over the list endpoints that follows `next_cursor` until it is null |
| The progress stream | `follow_request(request_id, after=None)`: reads `text/event-stream`, remembers the last `id`, and on a dropped connection reconnects with `Last-Event-ID` — the HTML standard's resume, which 02 §5.4 says the platform honours, and MDN documents for the `id` and `retry` fields — after the `retry` interval; stops after `request.completed` or `request.failed`; unknown event types are passed through typed as unknown. Browser code under cookie authentication may use `EventSource`, which reconnects itself; code with a bearer token cannot set a header on `EventSource` and uses `fetch` with a stream |
| Retries | Idempotent reads on 429, 502, 503, 504 with backoff and `Retry-After`; never on 4xx other than 429 |
| Safety | No token, body or header is logged; the `repr` of a token source is masked |

Generated code is not where the rules live: a rule that changes (the problem codes, the key's length) is changed once in the layer, and the clients remain the
same size when a new endpoint is added, because the generator writes the new method.

| Alternative | Why not |
|---|---|
| Hand-written clients | Well over a hundred operations to keep in step by hand; the drift check exists to end that |
| OpenAPI Generator for both | Its Python and TypeScript output quality and its 3.1 coverage were not read; the tool is the heaviest of those read |
| Kiota | Designed for many languages from one description; the Python and TypeScript generators' stability was not confirmed, and a small team would take on its runtime libraries for two languages |
| A commercial generator | Hosted or priced; the review's criterion is a generator that runs in the repository |
| Generate types only, and write the client (today's plan for M11) | Every client repeats the layer above; the console is the first |
| Hey API for TypeScript | Fuller, and the FastAPI documentation names it; pre-1.0, "pin an exact version", and its licence and OpenAPI 3.1 coverage were not read on the page. Kept as the alternative to move to if the pair above stops being maintained |

M11 changes from "generates TypeScript types" to "consumes the TypeScript client": WP-11.3 has not been built, so there is no earlier `console-types` to alias or delete — M11 uses `make aep-clients`, and the console's `console/web/src/api`
imports `@aep/client` instead of a generated `schema.d.ts` of its own (WP-11.3). The platform's own TypeScript uses one package manager, the one M11 specifies with its supply-chain rules, and `@aep/client` is built with it; the console resolves it by a path dependency, the client is built first, and the console image's build context is the repository root so that the path exists (07 §6.3).

### 3.8 B3 — a client command line, apart from the operator's

**Decision.** A second executable, `aepctl`, in `clients/aepctl/`, a Python package built on `aep-client`. The existing `aep` command is unchanged: the deployment's own tool,
with the deployment's credentials, for jobs and break-glass. The two are kept apart by what they are: `aep` imports the platform and connects to its database and settings; `aepctl`
imports `aep-client` and `aep-sdk` (for `aepctl pack build`, which uses `aep.sdk.bundle`) and nothing else of `aep`, and speaks HTTP. A test (S91) fails if `aepctl` depends on the platform's distribution, imports any `aep.*` module except `aep.sdk`, or reads a database URL. The path sources are in `clients/aepctl/pyproject.toml` and in the use case's `pyproject.toml` (`aep-sdk` from the built wheel, `aep-client` and `aepctl` by path).

**Sign-in.** A person: the device authorization grant against Keycloak, with a new public client `aepctl` (direct access grants off; default scopes as the portal's;
the device grant enabled; consent required, not implicit; device-code lifespan 300 s, polling interval 5 s; added to `AEP_AUTH_ALLOWED_CLIENTS`; 04 §2.1). The command prints the verification address and the code, says that the person is authorising *this terminal* for their own account, and opens the address when a browser can be opened. **That sentence helps the person who started the flow and nobody else, and is not the mitigation.** In remote phishing (RFC 8628 §5.4) the attacker runs `aepctl login` and the victim sees only the identity provider's page. The defences belong to the server:

1. **The identity provider's device page says what is being granted.** The realm's device verification and consent pages carry the platform's text ("You are about to give a command-line program access to your account on <realm display name>. Continue only if you started `aepctl login` yourself, on your own computer, a moment ago."), through the realm's login theme or message bundle (`deploy/keycloak/themes/aep/login/`, mounted by the compose file, WP-8.5), and the end-to-end smoke test reads the rendered page. Whether Keycloak's device pages take their text from the login theme was not confirmed on the pages read (§2.7); WP-8.5's first step is to confirm it on the pinned version, and if they do not, the text goes where they do.
2. **The platform accepts a token issued to `aepctl` only for a person who may use a command line**: the permission `platform.cli.use` (02 §6, 04 §2.3). An ordinary business user tricked into approving a device code has handed over a token the platform refuses (`403 policy.denied`, reason `client.not_permitted`). The roles that develop packs, operate the platform and administer a tenant hold it by default.
3. Rate limiting of user-code entry (RFC 8628 §5.1) stays to settle by a test (§9).

`--org <alias>` names the organization for a person who belongs to several (as
`make aep-token ORG=` does). A machine: client credentials of a service client registered to one tenant (04 §3.8), from `AEPCTL_CLIENT_ID` and `AEPCTL_CLIENT_SECRET`; nothing is stored. A token minted elsewhere: `AEPCTL_ACCESS_TOKEN`, with no refresh.
No password grant anywhere. The client's session settings are eight hours and one hour idle; refresh-token rotation with reuse detection is the realm's own rule for every client (04 §2.1). A test reads all three from the realm file and from the running realm.

**Where tokens live.** The operating system's credential store through the `keyring` library, keyed by profile; if none is available, a refusal that names
`--insecure-storage`, which writes `~/.config/aepctl/credentials.json` with mode `0600` and prints a warning each time it is read — the behaviour `gh` documents, with the plain-text choice explicit. Tokens
are never in a flag, an environment variable set by the tool, a log, a crash report or `--debug` output. A refresh under rotation takes a lock on the credential file and reads the
stored token again once it has the lock, so that two commands running together do not present the same refresh token twice (Keycloak's rotation would otherwise read that as reuse).

**It adds no authority, and "a command-line token cannot decide" is a rule of the platform.** The token is the person's own; the platform's checks, audit and lock apply as to any caller (04 §5.3). A list of commands is not a boundary, and neither is anything else the client does: the token works with any HTTP tool, and `aepctl api POST …` would otherwise reach every decision that needs no recent sign-in (most approval decisions, confirmations, review verdicts, labels, guard-finding verdicts). So the rules are the platform's, for a person's token whose `azp` is `aepctl` (02 §6, "The command line"):

- **A token issued to `aepctl` never satisfies a recent-sign-in requirement**, whatever its `auth_time`. The platform answers `401 auth.step_up_required`, and the client exits 3 and says "this needs the console" with the console's address — not "sign in again". Nothing relies on what Keycloak puts in a device-grant token (§9). Tests: `test_a_fresh_aepctl_token_is_still_not_a_recent_sign_in`, on the platform side in WP-8.5's `aep/tests/security/test_cli_token_rules.py` (the rule is built with WP-8.5's platform change) and on the client side against WP-8.5's fake platform.
- **Every operation that is not a `GET` is refused unless the route is marked `x-aep-cli: true`** (`403 policy.denied`, reason `client.cannot_decide`), checked in one dependency next to the recent-sign-in check. Marked in this release, and nothing else: `POST /v1/requests`, `POST /v1/workflows/{workflow_id}/cancel`, `POST /v1/registry/validate`, `POST /v1/registry/releases`, and the two check-starting endpoints. A platform-side test walks every non-`GET` route and asserts the marked set is exactly that list, so a new decision endpoint is closed to the command line without anyone remembering.
- **A service client is not affected**: its `azp` is its own and it is bounded by the permissions it was registered with; through `aepctl api` it can call what its permissions allow, exactly as through any HTTP client (04 §5.3).

`aepctl api` is then: any `GET` under `/v1`; a non-`GET` only for an operation the committed description marks `x-aep-cli` — otherwise exit 2 with "this is decided in the console" before anything is sent (the server would refuse it anyway). The path is normalised and refused if it contains `..`, `//`, a scheme or a host, or does not start with `/v1/`; `-H` cannot set `Authorization`, `Host`, `Cookie` or `Idempotency-Key`. Each rule has a test in WP-8.5.

**Commands, against the endpoint each calls and the work package that provides it.** Every command takes `--output json|text` (default `text` on a terminal and `json` when standard output is not one), `--profile`, and `--no-input`.

| Command | What it does | Endpoint | Provided by |
|---|---|---|---|
| `aepctl login [--org A] [--insecure-storage]` | Device sign-in; stores the tokens | Keycloak's device and token endpoints | WP-8.5, with the client `aepctl` in the realm |
| `aepctl login --service` | Machine sign-in from the environment | Keycloak's token endpoint | WP-8.5; the client is registered by `PUT /v1/admin/tenants/{tenant_id}/service-clients/{client_id}` (WP-1.5) |
| `aepctl logout` | Deletes the stored tokens and ends the session at Keycloak | Keycloak's end-session endpoint | WP-8.5 |
| `aepctl whoami` | Who the platform sees: subject, tenant, roles, permissions | `GET /v1/me` | WP-1.1 |
| `aepctl work` | What waits for the caller | `GET /v1/me/work` | WP-11.1 |
| `aepctl ask TEXT [-c CONVERSATION] [--async] [--no-follow]` | Asks; follows the events until the request ends or waits for a person | `POST /v1/requests` (`Idempotency-Key`), then `GET /v1/requests/{id}/events` | WP-2.1, WP-3.3, WP-4.2 |
| `aepctl invoke CAPABILITY [--arguments JSON]` | A structured invocation | `POST /v1/requests` with `invoke` | WP-3.3 |
| `aepctl request get ID` · `request events ID [--after EVENT]` | One request; its events, resumable | `GET /v1/requests/{id}` · `…/events` | WP-2.1 · WP-4.2 |
| `aepctl workflow get ID` · `workflow cancel ID --reason …` | A workflow's state; cancellation | `GET /v1/workflows/{id}` · `POST …/cancel` | WP-4.2 |
| `aepctl capabilities list [--q …]` · `capabilities get ID` | What the caller may invoke | `GET /v1/capabilities` · `…/{id}` | WP-1.3 |
| `aepctl pack build DIR -o FILE` | A deterministic bundle, locally | none (the SDK's `build_bundle`) | WP-8.1 (builder), WP-8.4 (in the SDK) |
| `aepctl pack validate DIR` | The server's own validation of the bundle | `POST /v1/registry/validate` | WP-1.3; multipart from WP-8.1 |
| `aepctl release submit BUNDLE [--signature FILE]` | Submits a release | `POST /v1/registry/releases` | WP-8.1 |
| `aepctl release list` · `release get ID [--watch]` | Releases and one release's state, validation report, history and review; `--watch` follows it through `…/checks` | `GET /v1/registry/releases` · `…/{id}` · `…/{id}/checks` | WP-11.1 (the list and the `review` object); WP-1.3 (`get`); WP-8.1 (`checks`) |
| `aepctl eval runs` · `eval get RUN` · `eval compare A B` | Evaluation runs and their comparison | `GET /v1/admin/evaluations/runs`, `…/{run_id}`, `…/compare/{other}` | WP-11.1 (the runs exist as rows and as `aep eval compare` since WP-7.2; the endpoints are M11's) |
| `aepctl eval run --release ID [--mode mock\|live] [--wait]` | Starts the candidate evaluation of a release; `--wait` follows it through `…/checks` | `POST /v1/registry/releases/{release_id}/evaluations`, `GET …/checks` | WP-8.1 (accepted) |
| `aepctl release check ID [--wait]` · `release checks ID` | Starts the containment check of a release; reads every run of both kinds | `POST /v1/registry/releases/{release_id}/containment-checks`, `GET …/checks` | WP-8.1 (accepted) |
| `aepctl api METHOD PATH [-d JSON\|@FILE]` | An authenticated call to any path, for what the commands do not cover | whichever | — |
| `aepctl config …` · `version` · `completion` | Local | none | WP-8.5 |

Flagged: (1) **no endpoint cancels a request** that has no workflow (an inline read) — `request` has `get` and `events` and no `cancel`, and
`workflow cancel` covers what can be cancelled; (2) **no endpoint lists a caller's own requests** (conversations can be listed, 02 §5.5) — `aepctl` has no `request list`; a person who lost a request id
finds it through `conversations` (not wrapped in this release) or, as an auditor, through the console's search; (3) `aepctl work`, `release list` and `eval runs|get|compare` call endpoints that WP-11.1 builds, after WP-8.4 and not necessarily before WP-8.5: the commands are written against the description and tested against a fake platform in WP-8.5, and marked "available when the endpoint is" (on a platform without them the command exits 5 and names the endpoint). The collections delivery reads its evidence through `GET …/checks` (WP-8.1), so **WP-9.3 does not depend on WP-11.1**.

**Not commands in this release, and why.** Deciding an approval, confirming one's own action, a release's transition, a baseline's approval, a held change's decision, a screening or review verdict, access changes, the kill switch, and every tenant-lifecycle step.
They are what the console owns under a recent sign-in (ADR-026 §3 and §6) and what 04 §5.3 already says is "an endpoint under their own sign-in". A command would ask for the decision
without the evidence the console shows next to it (the exact payload and its hash, the acknowledgements, the reviewer's blinding of ADR-026 §9). None of the vendor pages read says whether such decisions are commands. **They are not merely absent from the command table: the platform refuses them for a command-line token** (above), so the claim "a command-line token cannot decide" is enforced where it can be.

**Output for machines and coding agents.** `--output json` writes one JSON document (or one per line for a stream) to standard output, and every message for a person to standard error. Exit codes are stable and
documented; the set is `gh`'s (0, 1, 2 for cancelled, 4 for authentication) widened to what this interface needs:

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Any other failure (including no network) |
| 2 | Usage error |
| 3 | Not signed in, or refused (`401`); for `auth.step_up_required` the message is "this needs the console" with its address, not "sign in again" |
| 4 | Not permitted (`403`, `policy.denied`, `subject.locked`) |
| 5 | Not found (`404`, which is also what another tenant's id gives) |
| 6 | Conflict (`409`, including an idempotency mismatch) |
| 7 | The request finished but not with an answer: `refused`, `failed`, `cancelled`, `expired` |
| 8 | The request is waiting for a person: `waiting_input`, `waiting_confirmation`, `waiting_approval` |
| 9 | The platform or the network is unavailable after the retries (`429`, `5xx`, timeout) |

**Text the platform did not write.** A model's answer can contain terminal control sequences. The client's `safe_text` removes what the platform removes everywhere else (02 §20.2, `sanitize_text`): tag characters, bidirectional overrides and isolates, zero-width characters, variation selectors, and the C0 and C1 controls with the escape introducer among them; and, because this text goes to a terminal, a carriage return is printed as a line feed, so that text cannot overwrite what was printed before it. `aepctl` may not import `aep.common`, so the class table is copied into it and a test in the platform's suite compares the two tables; S92's test asserts each class. Links print as text. `--output json` escapes control characters as JSON does, and is **data for a program: an agent that reads it must treat every string in it as untrusted text, which the platform cannot enforce from the server.** (The platform's rule keeps tab, line feed and carriage return; a terminal also treats a bare carriage return as a way to overwrite a line — not decided here, §9.) This is the command line's form of the rule that one renderer handles such text (02 §5.10, ADR-026 §7).

| Alternative | Why not |
|---|---|
| Extend `aep` with signed-in commands | One executable would run both as the deployment and as the person; a command that could be either is a command whose audit record means nothing (04 §5.3) |
| No command line: `curl` and the client | What `gh`, `az`, `databricks`, `astro` and `airflowctl` each decided otherwise about; a pack author's loop (build, validate, submit, follow) is a dozen calls a day |
| A command line generated from the description | Stainless and the others generate them; the output is one command per operation, which is the `aepctl api` escape hatch without the judgement about what a developer's day is. Revisit if the written commands fall behind |
| Each person's command line signs in with a token pasted from the console | A long-lived bearer pasted into a shell history |
| The authorization-code flow with a local redirect | Needs a browser on the same host; the device grant is the one that works over SSH and in a container, which is where a coding agent and a CI runner are |
| Accepting a decision in a command "with a reason" | §3.8, "Not commands" |

### 3.9 C — the platform as an MCP server, the third way in

WP-10.1 and ADR-017 already plan it: the caller's authorised, read-only capabilities as MCP tools, through `RequestService` with the channel `mcp`, the same policy and audit. It is placed here beside the others:
console for people, `aepctl` for a terminal, the client for code, MCP for agents.

**Why it is built from the capability registry and not generated from the description.** The interface description holds every administration endpoint: the kill switch, tenant purge, access changes and the release transitions. A
server generated from it offers one tool per operation unless pruned, which is exactly the tool explosion Speakeasy's write-up describes and the write-scoped exposure its scopes exist to limit; the prune is a list somebody must keep true as the interface grows.
The registry is already the list of what a caller may invoke, filtered by their permissions and the tenant's enablement, already limited to read-only capabilities of tiers R0–R1 in WP-10.1, and it is what `GET /v1/capabilities`
returns. A generated server would also call the endpoints, and every call would then pass policy twice with two different meanings of "capability". The generator vendors' MCP servers (Speakeasy, Stainless, AgentCore's Gateway) are for exposing an existing API *to agents* as it is, which is the
right tool for a third party's API and the wrong one for this platform's.

**WP-10.1 checked against what this review learned.** No contradiction. Proposals, not edits except the first:

1. *(edited into WP-10.1)* A test that no tool name is an operation of the interface description and that every tool is a capability the caller's `GET /v1/capabilities` returns: `test_tools_are_capabilities_not_endpoints`.
2. The tool list can be long for a tenant with many packs; the MCP page read recommends "progressive tool discovery" for clients that federate servers and the list method paginates. WP-10.1 should state a
   page size, and `tools/list` should honour the caller's `domain` and `q` filters as `GET /v1/capabilities` does.
3. Long-running capabilities: the Tasks extension gives a durable handle; WP-10.1 lists only reads and excludes it. Revisit with the first read that outlasts `AEP_SYNC_TIMEOUT_S`.
4. The audit event's `channel = "mcp"` should also record the MCP client's `clientInfo` (name and version, from `_meta`), as `aepctl` records its `User-Agent` in `client_context`. Small, and the first thing an incident asks.

### 3.10 Three skins, one flow — and what this still does not solve

| Who | Surface | Identity | What it calls |
|---|---|---|---|
| A person at work (ask, approve, review, own, administer, audit, release) | The console | Keycloak, authorization code, server-held tokens | `/v1` through the console's server |
| A developer, an operator, a pipeline at a terminal | `aepctl` | Keycloak, device grant; or a service client | `/v1` with the person's token |
| Code (a script, a service, a test) | `aep-client` (Python), `@aep/client` (TypeScript) | Any `TokenSource` | `/v1` |
| An agent | The MCP server, or `aepctl --output json` | Keycloak, via the MCP authorization flow; or as the person | The capability registry; `/v1` |

One interface, one identity provider, one set of permission and audit rules, and one description from which three of the four are generated. A developer's loop for a pack — edit,
`aepctl pack validate`, `aepctl release submit`, `aepctl release get --watch`, open the console for the reviewer's steps — is one tool and one sign-in, and the second half of it is where
the reviewer already is.

**What the design does about the switch the owner named.**

1. **Who never leaves.** Everyone who is not an operator or an engineer. The rule: nothing a person who asks, approves, reviews, owns or administers needs is in another tool's console (09). The test of it: the console's pages are built only on `/v1` (a test of WP-11.3 fails a page that imports anything else or calls another tool's address).
2. **For the operator and the engineer: a deep link by id (09 §3.12) and one sign-in, where the free edition allows it.** The linked consoles sign in against the same realm, each with its own client and access limited to the operator's roles; where the edition does not allow it, the link says a second sign-in follows. From the pages read (§2.7): **Grafana** — generic OAuth with `role_attribute_path` and `role_attribute_strict`; **Temporal's web UI** — OIDC settings; **Langfuse** — a custom OIDC provider. **MLflow** has no built-in sign-in (a community plugin or a reverse proxy), **LiteLLM** limits it to five users and **Opik** has no user management in its open-source edition: those three stay links with their own sign-in. Where each is configured — `otel-lgtm` in WP-7.1, `temporal` in WP-5.2, the Langfuse stack in WP-10.3, local compose first and WP-10.2 for Kubernetes — and the table, are in 07 §2.7; `deploy/console/links.yaml` carries a field `sign_in: shared | own` that the console shows beside the link, and its description says so. **Not confirmed**: that each edition the platform runs allows it on the pinned version (no page read says in so many words that the setting is free) and how a Keycloak client is limited to the operator's roles; each work package's acceptance signs in to the running tool through the realm, and a tool that does not accept it stays a link with a second sign-in.
3. **`aepctl open` stays out of this release** (§9): the console's `links.yaml` is where links live, and a command that opens a browser adds a surface for a gain the console's deep link already gives.

What remains two flows, said plainly:

- **The subsystems' own consoles** where the edition does not allow one sign-in (MLflow, LiteLLM, Opik, and any of the three above if the pinned version refuses), and their own screens once inside. A command line does not remove that; Temporal's
  own CLI needs its own connection settings, and nothing this review read says it can use a platform's token.
- **The data engineer's flow.** Airflow, dbt and Cube are used through their own interfaces and commands (`make local-build`, the Airflow UI); the platform governs what the *assistant* does with them, not how a data engineer builds a mart. The use case's systems remain a separate flow by design.

That is what the design can honestly claim: no switch for anyone who is not an operator or an engineer, one sign-in for the operator's linked consoles where their editions allow it, and a named list of the tools still outside it.

---

## 4. Before and after

| | Before | After |
|---|---|---|
| Starting the platform | `make stack-up && make aep-up`: the other application's Postgres, API and dashboard first | `make aep-up` |
| The platform's Postgres | Inside the other application's, host port 5432, superuser `platform` | Its own, port 5440 on loopback, superuser `aep_admin` |
| Variables in `.env` | `POSTGRES_*` shared | `AEP_PG_*` for the platform |
| The collections use case | `domain_packs/collections_pack/`, autoloaded, tested by the platform's suite | `usecases/collections/pack/`, delivered as a release, tested in its own folder and pipeline |
| How it reaches its systems | `api:8000`, `cube:4000` on one shared project's network | `collections-api:8000`, `collections-cube:4000` on `aep-usecases`, admitted by `AEP_INTERNAL_HOSTS` and `AEP_FIRST_PARTY_HOSTS` |
| `aep.sdk` | Part of the platform's wheel | Also its own wheel, `aep-sdk`; the bundle builder in it |
| The interface description | Produced in process in development; types generated from it | A committed file, checked for drift and compatibility, released with each version |
| Clients | None | Python and TypeScript, generated, with a written layer |
| Command lines | `aep`, the deployment's, a typed `--actor` | The same, and `aepctl`, a person's or a service's own token |
| Evaluation and containment of a candidate release | Operator commands inside the deployment | Also endpoints a pipeline can call, and one to read the runs (accepted) |
| Northbound MCP | Planned, unplaced | Placed as the third way in, built from the registry, with a test |
| Work packages | 72 | 75: WP-4.6, WP-8.4, WP-8.5 |

---

## 5. Who must be involved

| Role | Their part |
|---|---|
| Platform team | Owns A1, the interface description and its compatibility gate, the SDK wheel and `aepctl`; registers a use case team's service client in the operator tenant |
| Use case team (collections, and any third party) | Owns the use case's folder, compose fragment, tests and pipeline; submits releases; never edits the platform's tree |
| Security | Reviews the device-grant client, where tokens are kept, the terminal-output rule and the `aep-usecases` network's membership |
| Operator | Admits a use case's hosts (`AEP_INTERNAL_HOSTS`, `AEP_FIRST_PARTY_HOSTS`), registers its service client in the operator tenant, rebuilds the policy bundle and the image when a pack's policy or code changes, reviews its releases in the console |
| Data engineering (the demonstration application's owners) | Keeps its compose file, Postgres and variables; confirms `usecases/collections/compose.yml` merges cleanly over it |
| Domain expert | Unaffected: reviews in the console |
| Whoever runs CI | Adds the interface job and the use case's workflow; pins the generators and the diff tool |

---

## 6. Putting it into service

1. **WP-4.6, the last work package of M4.** The M4 exit check runs on the standalone runtime. A developer moves over with the runbook in 07 §7: stop the old platform containers, `make aep-up`, optionally dump and restore, and remove the old copies by hand when satisfied. Nothing else changes for them: the issuer, the tokens and every host port but Postgres are the same.
2. **WP-8.1, with its three added endpoints, then WP-8.4, then WP-8.5,** in M8. The description becomes a contract from WP-8.4 on; every later work package regenerates it.
3. **M9 starts in its new home:** WP-9.1 creates `usecases/collections/` (compose fragment, make targets, workflow); WP-9.3 onwards build the pack there and deliver it by release, reading its evidence through `GET …/checks` (WP-8.1); nothing of WP-11.1 is needed.
4. **M11's WP-11.3 consumes the TypeScript client.**
5. **A3 (separate repositories)** is not scheduled. It needs: the SDK stable through at least one full use case; option A of §3.5 done; an index (internal or public) that serves `aep-sdk`, `aep-client` and `aepctl`; the interface description released as an artifact with a retention policy; and a second use case team that asks for it.

Adoption: the first reader of the committed description is CI; the first user of the client is the console; the first user of `aepctl` is the collections delivery. None needs a training plan; the pack author's loops (§3.3) are in the use case's README.

---

## 7. Worked example: collections

A developer on the collections team changes a verified query in `usecases/collections/pack/semantic/metrics-verified.yaml`.

1. *(the inner loop)* `make collections-test`: the pack's unit tests with `aep.sdk.testing`, in `usecases/collections/tests/unit`, with only `aep-sdk` installed (no platform code in the environment).
2. `aepctl login` once (a code and an address in the terminal; Keycloak's own page; the tokens go to the keychain). `aepctl pack validate usecases/collections/pack` — the server's rules and what is registered now.
3. `aepctl pack build … -o collections.tgz` (byte-identical to what the platform will hash), `aepctl release submit collections.tgz`. `aepctl eval run --release <id> --wait` and `aepctl release check <id> --wait` start the two checks and follow them through `GET …/checks`; `aepctl release get <id> --watch` follows the release to `security_review`. (In development `make collections-release-dev` does 2 to 4 in one go, as the seeded reviewers, and only where the platform says it is `dev`.)
4. The reviewers (`frank`, and the release reviewer of 09) approve and activate in the console, where the release page shows the baselines to name (WP-11.8). The collections owner reads the quality figure there.
5. `make collections-e2e`: `usecases/collections/tests/e2e` uses `aep-client` against the running platform as `alice`, `bob` and `erin` and reads the answers' tables; the tests include the hostile case of usecases/02 §1.2 journey 7 and a cross-tenant id, exactly as before, but through the public interface and not through the platform's fixtures.
6. The platform's CI never sees any of this; `collections.yml` runs 1, 3 (as a pipeline's service identity up to the submit) and 5 against a platform started from a released image.

The same steps work in production with the pack pipeline's service client and the operator's reviewers; only the address and the client credentials differ.

---

## 8. Failure modes

| What could go wrong | What happens | What limits it |
|---|---|---|
| A developer starts both stacks and one holds a port the other wants | The second `up` fails on the port | The ports were chosen not to collide; `test_port_defaults_agree`; the runbook names each |
| A developer's `.env` sets `POSTGRES_PORT` for the demonstration application | The platform is unaffected | Different variable names |
| An old platform container from the shared project still holds 8180 or 8100 | `make aep-up` fails on the port | `aep-legacy-stop`; the runbook |
| The use case's hosts are not in `AEP_INTERNAL_HOSTS` | A tool call is refused as outside, or its capability fails validation (SF27) | `make collections-up` checks the platform's environment and prints the line to add |
| The shared network does not exist because the platform is not up | The use case's `up` fails: Compose "returns an error if one doesn't exist" | `collections-up` starts by saying which command to run |
| Two wheels with the same files are installed in one environment | Files overwritten; an uninstall removes files the other needs | `aep.sdk` refuses to import and names both distributions (`test_two_wheels_in_one_environment_fail_loudly`); tests assert subset and import-only-SDK; the end state removes it |
| A breaking change is merged because it looked additive | A client of the last release fails | The oasdiff gate; an entry in `acknowledged.yaml` requires an ADR number |
| The generated client and the description drift | A method missing or mistyped | `make aep-clients-check` in CI |
| `operationId`s change with a function rename | Generated method names change: a break for every client | `operationId` is in the committed description, so the diff shows it; the oasdiff gate is expected to list a removed id as breaking (the check name was not read) |
| A person approves a device request started by someone else | The attacker holds a token issued to `aepctl` | The identity provider's device page says what is being granted and requires consent; the platform refuses the token unless the subject holds `platform.cli.use`; the token can decide nothing and is never a recent sign-in; the session is bounded; Keycloak's rate limit on codes is not confirmed (§9) |
| Two `aepctl` commands refresh the same token together | The second presents a rotated token | A lock around the refresh and a re-read after it |
| A model's answer carries terminal escape sequences | A hidden line or a window title in a human's terminal | Control characters are removed in text output; JSON escapes them |
| A coding agent calls `aepctl` in a loop | Rate limits (`429`), budgets, and the audit trail attribute it to the person | The client's retries honour `Retry-After`; exit 9; the person's own limits apply |
| A generated MCP server is added later "for convenience" | Administration endpoints become tools | §3.9 and its test |
| The pack pipeline's service identity submits a release and nobody reviews it | It stays `validated` | Activation needs a reviewer who is not the submitter and a recent sign-in, in the console |
| A use case with Python tools is treated as delivered by release | The release activates and the code is not in the image | WP-8.1's check that the package is importable in the image and its hash equals the bundle's |
| `aepctl api POST …` (or `curl` with the same token) is used for something the console owns | `403 policy.denied`, reason `client.cannot_decide`; a step-up is `401` | The platform's rule for `aepctl` tokens and the test that walks every non-`GET` route (§3.8) |
| A submitter runs a live evaluation until it passes | A lucky pass | Live needs a second permission and the evaluation budget, at most ten starts a day, every run is listed to the reviewer, and the gate has intervals |
| A second use case team's alias collides with the first's | The platform sends a transaction token to whichever answers | An alias carries the use case's name; the fragment's own test asserts who answers |

---

## 9. Left open

For the owner:

1. **The three endpoints of §3.3 are accepted.** What the owner still owns is the registration of each use case team's service client in the operator tenant (one per team) and who may hold `platform.registry.evaluate_live`.
2. **`make stack-up` and `make stack-down`.** Left as the demonstration application's own. If the owner wants the platform under those names, the demonstration application's users need a new spelling.
3. **Decisions from a terminal.** Approvals, confirmations, release transitions and baselines are console-only in this release. If the owner wants them as commands, each needs the recent sign-in the device grant may not be able to request (below) and a way to show the evidence before the decision.
4. **The SDK's end state** (option A of §3.5) and **separate repositories** (A3): scheduled by nothing; the conditions are in §6.
5. **A platform alias for a request cancel and a "my requests" list**: the two gaps of §3.8, flagged.
6. **`aepctl open`** (`aepctl open temporal --request ID`) stays out of this release: the console's `links.yaml` is where links live, and a command that opens a browser is a second way to do what a deep link in the console already does. Revisit if engineers ask for it.
7. **Whether the console's own server should use the Python client** instead of a hand-written proxy call: it would be a second consumer of the layer; not decided.
8. **The platform builds the policy bundle from the registry's active releases.** Today an operator rebuilds the bundle with the pack's directory named (`--pack`). Building it from the registry would take: the bundle's Rego stored in the release (it is in the bundle already), a build job that reads the active releases and signs the result, the engine's reload on a registry revision change, and the review of a pack's policy as part of the release. Not scheduled; until then a change to a pack's policy is an operator's change first.
9. **A use case brings its own development users.** The development realm and seed are a fixture shared by the use cases in this repository (`collections_manager` is named there); when the repositories split, a use case brings its own, and the monorepo shortcut of M9 (`make aep-token`, `AEP_DEV_TXN_KEY_FILE`) is replaced.
10. *(Settled in review.)* A terminal's bare carriage return: `safe_text` prints it as a line feed — the one place the command line's rule differs from the platform's, whose rule is for stored text (§3.8).

Technical, to settle by a test when the work package is built:

- Whether a device-grant token carries `auth_time`, and whether Keycloak's device flow can carry `max_age` or `acr_values` (step-up is, in Keycloak's documentation, "only available for browser-based flows", 09 §2.4). **The design no longer depends on either answer**: a token issued to `aepctl` is never a recent sign-in (§3.8), and a command that needs one says so and points at the console.
- The attribute name that enables the device grant in the realm file, and the realm's device-code lifespan and polling settings. Keycloak's OIDC layers page documents the device endpoint and who may call it; the Server Administration Guide's first 400 000 characters carry no device-grant section; the switch's label ("OAuth 2.0 Device Authorization Grant Enabled") is from a search snippet of the community design document. WP-8.5 enables the grant in the development realm's administration console on the pinned version, exports the client, and writes the attribute it finds into `aep-realm.json`.
- Whether Keycloak's device verification and consent pages take their text from the login theme (§3.8, §2.7), and whether consent can be required for the device grant.
- Whether the registry orders a `-dev.<n>` version before its release and resolves a reference by major (`id@1`) to a stamped pre-release; `test_a_development_version_orders_before_its_release` and `test_stamped_pack_validates_and_resolves` (WP-8.1) settle it, and the stamp rewrites every reference to its exact version so that the second does not depend on range rules.
- Whether each linked console's edition accepts single sign-on against the realm on the version the stack pins, and how a Keycloak client is limited to the operator's roles (§3.10).
- Whether Keycloak rate-limits user-code entry (RFC 8628 §5.1 asks servers to).
- Which oasdiff checks fire for a removed or renamed `operationId` (the flag `--fail-on ERR` is confirmed, §2.7).
- Whether Hatch can build the SDK wheel from outside its project root (the copy step does not depend on it).
- The compose `aliases` syntax of the pinned Compose version (the reference page read did not cover it).
- Whether the pinned Cube version honours `CUBEJS_JWK_URL` for the platform's transaction-token keys (07 §2.3's reference uses it; WP-9.1 confirms on the pinned version); the fallback is the use case's setup fetching the public key into its own folder.
- How a use case's tests forge a token for the negative cases of the Cube matrix (wrong audience, expired) without holding the platform's private key: while the use case is in the platform's repository they read the development key (`AEP_DEV_TXN_KEY_FILE`); in a separate repository it becomes a key pair the use case's own test compose gives to Cube. A monorepo shortcut, named in M9.
- The generators' exact versions and the oasdiff image digest, taken when WP-8.4 starts.

---

## Sources

Every URL below was fetched and read on 1 January 2027 unless marked *reported* (seen in a search summary only).

### Platforms and how they separate product and user code

- Dagster deployment architecture: <https://dagster.io/docs/deployment/oss/oss-deployment-architecture>
- Airflow DAG bundles: <https://airflow.apache.org/docs/apache-airflow/stable/administration-and-deployment/dag-bundles.html>
- airflowctl: <https://github.com/apache/airflow/tree/main/airflow-ctl>
- Astro CLI: <https://www.astronomer.io/docs/astro/cli/overview>, <https://www.astronomer.io/docs/astro/cli/astro-login>
- Temporal: <https://docs.temporal.io/workers>, <https://docs.temporal.io/cli>, <https://docs.temporal.io/cli/setup-cli>
- Databricks: <https://docs.databricks.com/aws/en/dev-tools/bundles/>, <https://docs.databricks.com/aws/en/dev-tools/sdks>, <https://docs.databricks.com/aws/en/dev-tools/auth/oauth-u2m>, <https://github.com/databricks/databricks-sdk-py>
- Snowflake: <https://docs.snowflake.com/en/developer-guide/snowflake-cli/index>, <https://docs.snowflake.com/en/developer-guide/native-apps/native-apps-about>
- Kubernetes: <https://kubernetes.io/docs/reference/using-api/client-libraries/>, <https://kubernetes.io/docs/concepts/overview/kubernetes-api/>, <https://github.com/kubernetes-client/python>
- LangGraph CLI: <https://docs.langchain.com/langsmith/cli>
- Amazon Bedrock AgentCore: <https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/what-is-bedrock-agentcore.html>
- Google Agent Development Kit: <https://adk.dev/>

### The interface description and generators

- Stripe: <https://github.com/stripe/openapi>
- GitHub: <https://github.com/github/rest-api-description>
- Kiota: <https://learn.microsoft.com/en-us/openapi/kiota/overview>, <https://learn.microsoft.com/en-us/openapi/kiota/>
- oasdiff: <https://github.com/oasdiff/oasdiff>, breaking changes and `--fail-on`: <https://github.com/oasdiff/oasdiff/blob/main/docs/BREAKING-CHANGES.md>
- OpenAPI Generator: <https://github.com/OpenAPITools/openapi-generator>
- openapi-python-client: <https://github.com/openapi-generators/openapi-python-client>
- openapi-typescript: <https://openapi-ts.dev/introduction>; openapi-fetch: <https://openapi-ts.dev/openapi-fetch/>
- Hey API: <https://heyapi.dev/openapi-ts/get-started>
- Speakeasy: <https://www.speakeasy.com/docs/sdks/create-client-sdks>, <https://www.speakeasy.com/blog/generating-mcp-from-openapi-lessons-from-50-production-servers>
- Fern: <https://buildwithfern.com/learn/sdks/overview/introduction>
- Stainless (announcement of its acquisition): <https://www.anthropic.com/news/anthropic-acquires-stainless>
- FastAPI, generating clients: <https://fastapi.tiangolo.com/advanced/generate-clients/>

### Sign-in

- RFC 8628: <https://datatracker.ietf.org/doc/html/rfc8628>
- Keycloak, OIDC layers (device endpoint): <https://www.keycloak.org/securing-apps/oidc-layers>
- `gh auth login`: <https://cli.github.com/manual/gh_auth_login>; exit codes: <https://cli.github.com/manual/gh_help_exit-codes>; formatting: <https://cli.github.com/manual/gh_help_formatting>
- Azure CLI: <https://learn.microsoft.com/en-us/cli/azure/authenticate-azure-cli-interactively>
- gcloud: <https://docs.cloud.google.com/sdk/gcloud/reference/auth/login>
- Keycloak's community design document for the device grant (*reported*, a search snippet): <https://github.com/keycloak/keycloak-community/blob/main/design/oauth2-device-authorization-grant.md>

### The linked consoles' sign-in and the identity provider's pages

- Grafana, generic OAuth: <https://grafana.com/docs/grafana/latest/setup-grafana/configure-access/configure-authentication/generic-oauth/>; Keycloak: <https://grafana.com/docs/grafana/latest/setup-grafana/configure-access/configure-authentication/keycloak/>
- Temporal web UI configuration: <https://docs.temporal.io/references/web-ui-configuration>
- Langfuse, authentication and SSO: <https://langfuse.com/self-hosting/security/authentication-and-sso>; licence: <https://langfuse.com/self-hosting/license-key>
- MLflow, basic authentication and single sign-on: <https://mlflow.org/docs/latest/self-hosting/security/basic-http-auth/>, <https://mlflow.org/docs/latest/self-hosting/security/sso/>
- Keycloak, themes: <https://www.keycloak.org/ui-customization/themes>; server development guide (login theme in the authentication SPI): <https://www.keycloak.org/docs/latest/server_development/index.html>; server administration guide (first 400 000 characters): <https://www.keycloak.org/docs/latest/server_admin/index.html>

### The agent-facing turn

- MCP architecture overview: <https://modelcontextprotocol.io/docs/learn/architecture>
- A2A: <https://a2a-protocol.org/latest/>
- Linux Foundation, Agentic AI Foundation (*reported*): <https://www.linuxfoundation.org/press/linux-foundation-announces-the-formation-of-the-agentic-ai-foundation>
- MCP servers from OpenAPI, tool explosion and curation (*reported*): search summary of <https://arxiv.org/html/2507.16044v3> and vendor posts
- Command lines against MCP (*reported*): <https://huggingface.co/blog/nielsr/mcp-vs-cli>, <https://firecrawl.dev/blog/mcp-vs-cli>, <https://www.speakeasy.com/blog/mcp-vs-cli>
- "Control plane" (*reported*): <https://www.ibm.com/think/topics/agent-control-plane>, <https://www.snowflake.com/it/artificial-intelligence/ai-governance/control-plane/>, <https://www.forrester.com/blogs/agent-control-planes-still-need-a-robust-standards-stack>, <https://futurumgroup.com/press-release/futurum-agent-control-plane-framework-a-reference-model-for-production-ai-agents.md>

### What the design rests on mechanically

- Python Packaging Guide, namespace packages: <https://packaging.python.org/en/latest/guides/packaging-namespace-packages/>
- uv workspaces: <https://docs.astral.sh/uv/concepts/projects/workspaces/>
- Docker Compose, networks: <https://docs.docker.com/reference/compose-file/networks/>; name: <https://docs.docker.com/reference/compose-file/version-and-name/>; interpolation and `.env`: <https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/>
- MDN, server-sent events: <https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events>
- IETF, the `Idempotency-Key` header (*reported*, a search result; still a draft, version 09 in the results): <https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/>

---

## Not confirmed in this review

- Dagster's own page on code locations carried no architecture text; the separation is from the deployment-architecture page.
- Whether the Databricks SDKs include TypeScript (the page lists JavaScript), and whether the Databricks, Snowflake and Temporal command lines have a JSON output option (the pages read did not say).
- How the Temporal CLI authenticates to Temporal Cloud or a self-hosted service.
- That Microsoft Graph's SDKs are built with Kiota (the Kiota overview does not say so).
- That Kubernetes' and Stripe's clients are generated by a named tool: the Kubernetes Python client's page calls its README "generated" and names a canonical OpenAPI source; the Stripe page says its files are for generating SDKs and names a variant for "SDK specs".
- Kiota's Python and TypeScript stability and licence; OpenAPI Generator's Python output quality and OpenAPI 3.1 coverage; Hey API's licence and OpenAPI 3.1 coverage; Fern's licence, whether it is hosted, and its price.
- What `airflowctl`'s generated commands are generated from.
- What the AgentCore CLI does (the starter-toolkit page is a redirect), and `kubectl`'s behaviour (not read).
- Whether the Stainless service continues for customers other than Anthropic.
- The Linux Foundation announcement itself, the A2A step into the foundation, and every item marked *reported*.
- Whether Keycloak's device grant: carries `auth_time`; can carry `max_age` or `acr_values`; limits attempts at entering a user code; the exact realm attribute name; how an organization is selected with it.
- The exact check names oasdiff runs, and which fire for a renamed `operationId`. (The `--fail-on ERR` flag and the meaning of `ERR` and `WARN` are confirmed on oasdiff's breaking-changes page.)
- That Grafana's generic OAuth and Keycloak settings, Temporal's web UI OIDC settings and Langfuse's custom provider are in the free or open-source edition of each: no page read says so in so many words, and none marks them as paid (Grafana marks only team synchronisation). How a Keycloak client is limited to a set of roles.
- That the Keycloak device verification and consent pages take their text from the login theme; that consent can be required for the device grant; the realm attribute that enables the grant and the names of its lifespan and polling settings.
- MLflow's single sign-on page beyond the two routes it names (a community plugin and a reverse proxy); whether the plugin fits the pinned MLflow.
- Whether Hatch can build a wheel from a path outside the project root.
- Compose's `aliases` under a service's `networks` (the page fetched did not cover it) and the precedence among `-p`, `COMPOSE_PROJECT_NAME` and `name:` (the page fetched did not give it).
- Whether the IETF `Idempotency-Key` draft has become an RFC.
