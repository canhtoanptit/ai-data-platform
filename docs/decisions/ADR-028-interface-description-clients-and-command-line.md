# ADR-028 — The interface description is a contract; clients are generated; a client command line signs a person in

**Status:** Accepted · 2027-01-01 (revised after two independent reviews, round 2) · builds on [ADR-017](./ADR-017-mcp-posture.md) and [ADR-026](./ADR-026-one-console.md) · works with
[ADR-027](./ADR-027-platform-and-use-cases-apart.md)

Review behind it: [deep dive 10](../deep-dives/10-platform-and-use-cases-apart.md).

## Context

The platform has one public interface and several people and programs that need to use it: the console, a pack author, a pipeline, a coding agent, an operator at a terminal.

1. **The interface's description was a by-product.** FastAPI serves `/openapi.json` only in development and test; the console generated TypeScript *types* from it in process (`make console-types`); nothing kept
   it, compared it with the last release, or stated what counts as a change that breaks a client.
2. **There was no client library.** Each caller wrote its own retries, its own `Idempotency-Key`, its own reading of the Problem body and its own resumption of the progress stream.
3. **The `aep` command is the deployment's.** It runs inside the deployment with the deployment's credentials and its `--actor` is typed (04 §5.3). Deep dive 09 §3.4 moved the decisions a person makes to
   endpoints and kept the commands for machines. Nothing signs a person in from a terminal and calls the public interface, so a developer's loop — validate a pack on the server, submit a release, follow its review, read an evaluation — runs as
   nobody in particular or not at all.
4. **MCP was planned and unplaced** (ADR-017, WP-10.1), next to a description from which a generated MCP server is one command away.

## Decision

1. **The interface description is a contract.** The OpenAPI document is generated from the application by `aep openapi export`, written in canonical form to `aep/openapi/openapi.json` and committed. CI fails when it differs from what the code produces,
   and when it breaks compatibility with the description of the last release, kept as the committed file `aep/openapi/released.json` that the release procedure replaces in the release's own commit (`oasdiff breaking … --fail-on ERR`; warnings are printed and do not fail; until the first release there is no base, and the job says so and passes — no tag and no fetch depth are involved) unless the change is listed in `aep/openapi/acknowledged.yaml` with an ADR number and the description's major version was raised — which, inside `/v1`, means not at all. **What the check sees is the shape of requests and responses.** It does not see behaviour, permissions, the event stream's event types or a new refusal; for those a committed snapshot of every operation's permission and marks, and of the event types, is compared in a test (`test_route_rules_snapshot`), so that a change to them shows in review.
   Every operation has one tag, a summary and an `operationId` made from the tag and the function name; every error response names the Problem Details schema. `info.version` is the interface's own version.
   The running platform still serves the description only in development and test; it is released as an artifact with each version.
2. **Clients are generated, not written, and each has a thin written layer.** Python: `openapi-python-client`. TypeScript: `openapi-typescript` with `openapi-fetch`. Both run in the repository, read the committed file, are pinned exactly and commit their output, with a drift check. The written layer does
   what generators do badly: signing in and refreshing (token sources, with the device flow of RFC 8628 in Python), `Idempotency-Key`, the Problem body as typed errors, pagination, and the server-sent progress stream resumed with `Last-Event-ID`.
   The console consumes the TypeScript client, not a types file of its own.
3. **A client command line, `aepctl`, separate from the operator's.** `aep` is unchanged. `aepctl` is built on the Python client; it signs a person in with the device authorization grant against Keycloak (a new public client `aepctl`; no password grant anywhere),
   accepts a service client's credentials for pipelines, keeps tokens in the operating system's credential store (a `0600` file only by explicit flag), and calls the public interface with the person's own token. It adds no authority. It depends on `aep-client` and on `aep-sdk` (for `aepctl pack build`, which uses `aep.sdk.bundle`), and imports nothing else of `aep`. It covers who-am-I, what waits, asking and following a request,
   workflows, capabilities, building, validating and submitting a release and following it, and reading, and starting, evaluations — each only where an endpoint exists; the command table and the endpoints behind it are in deep dive 10 §3.8.
   **"A command-line token cannot decide" is a rule of the platform, not a property of the command table**, because the token works with any HTTP tool (`aepctl api`, `curl`). For a person's token whose `azp` is `aepctl`: (a) it is accepted only for a subject holding `platform.cli.use` (`403 policy.denied`, reason `client.not_permitted`); (b) it never satisfies a recent-sign-in requirement, whatever its `auth_time` — `401 auth.step_up_required`, and the client says the operation needs the console, with its address; (c) **every operation that is not a `GET` is refused unless the route is marked `x-aep-cli: true`** (`403 policy.denied`, reason `client.cannot_decide`), and the marked set in this release is `POST /v1/requests`, the workflow cancel, validating and submitting a release and starting its two checks — nothing else. A platform-side test walks every non-`GET` route and asserts the marked set is exactly that list, so that a new decision endpoint is closed to the command line without anyone remembering. Approvals, confirmations, release transitions, baseline approval, held changes, verdicts and access changes are therefore console-only. A service client is not affected: its `azp` is its own and it is bounded by the permissions it was registered with. `aepctl api` sends any `GET` under `/v1`, and a non-`GET` only for an operation the committed description marks `x-aep-cli`; the path is normalised and refused if it holds `..`, `//`, a scheme or a host; `-H` cannot set `Authorization`, `Host`, `Cookie` or `Idempotency-Key`. Output for machines is a requirement: `--output json`, messages on standard error, stable exit codes 0–9. Text for a terminal has the invisible and control characters of the platform's one rule (02 §20.2) removed; `--output json` is data for a program, and an agent that reads it must treat every string in it as untrusted, which the platform cannot enforce from the server.
4. **The platform as an MCP server is the third way in, built from the capability registry and not generated from the description** (WP-10.1): the caller's authorised read-only capabilities, through the same policy and audit. A generated server would offer the administration endpoints as tools.
5. **Where it goes**: WP-8.4 (interface description, the SDK wheel and the two clients) and WP-8.5 (`aepctl`) in M8, so that the collections pack is delivered with them and the console's WP-11.3 consumes the TypeScript client. WP-8.5 uses the stronger model and an independent review: it holds credentials, a sign-in flow and
   text rendered to a terminal, and it builds the platform-side rules of point 3 (the client check, the recent-sign-in rule for `aepctl` tokens, the `x-aep-cli` marks).

## Alternatives considered

| Alternative | Why not |
|---|---|
| Serve `/openapi.json` in every environment | Exposes the whole surface to whoever reaches the port; the file is a release artifact |
| Generate the description in CI and do not commit it | Compatibility needs two versions side by side |
| Write the description first | A second source of truth for validation, permissions and problem shapes |
| Hand-written clients | More than a hundred operations to keep in step |
| OpenAPI Generator for both languages | Broad and heavy; its Python output quality and OpenAPI 3.1 coverage were not read |
| Kiota | One description in many languages; its Python and TypeScript generators' stability was not confirmed, and it adds runtime libraries |
| Hey API for TypeScript | Fuller and named by FastAPI's documentation; pre-1.0 and pinned. The alternative to move to if `openapi-typescript`, which calls itself in maintenance mode, stops being maintained |
| Speakeasy, Fern, Stainless | Hosted or priced, or not stated; the criterion is a generator that runs in the repository. Stainless was acquired by Anthropic (announced 18 May 2026), which the author of this record notes; the criterion decides it whoever owns it |
| Extend `aep` with signed-in commands | One executable that is both the deployment and the person makes every audit record ambiguous |
| The authorization-code flow with a local redirect for the command line | Needs a browser on the same host; the device grant works over SSH, in a container and for an agent |
| A command line generated from the description | One command per operation; `aepctl api` already is that, without the judgement about a developer's day |
| Decisions as commands "with a reason" | The evidence a decision needs is on the console's page; a command would decide without it and may not be able to ask for a recent sign-in |
| A generated MCP server | Tool explosion, and administration endpoints as tools |
| No command line | The pack author's loop is a dozen calls a day; every platform whose command line was read has one (Airflow, Astronomer, Temporal, Databricks, Snowflake, LangGraph, Google's `agents-cli`; Dagster, Kubernetes and AgentCore were not read) |

## Consequences

- Two new work packages, WP-8.4 and WP-8.5, and three endpoints added to WP-8.1 (ADR-027): seventy-five work packages in all with WP-4.6 of ADR-027.
- A new committed artifact, `aep/openapi/openapi.json`, that every work package that changes an endpoint regenerates in its own pull request; a CI job `interface`.
- Top-level `clients/` (`python`, `typescript`, `aepctl`) and `sdk/`; a new Keycloak client `aepctl` with consent required and a login theme whose device pages say what is being granted; `aepctl` in `AEP_AUTH_ALLOWED_CLIENTS`; a new permission `platform.cli.use` (and a role `pack_developer`); a route mark `x-aep-cli`.
- M11 uses `make aep-clients`; WP-11.3 consumes `@aep/client` (there is no earlier `console-types` to replace: WP-11.3 has not been built).
- Four security scenarios, S91–S94: the command line adds no authority and imports nothing of `aep` but `aep.sdk`, terminal control sequences are removed, credentials are not leaked and their file is `0600`, and a person without `platform.cli.use`, a decision and a step-up from a command-line token are all refused.
- 04 §5.3 gains a paragraph: the command line that is an identity, and the one that is not.
- A release of the platform now carries: the image, the interface description, the two clients, `aepctl` and the SDK wheel.

## Security implications

`aepctl` concentrates a person's refresh token on a laptop. That is bounded by what the token can do, by the identity provider's session limits for the `aepctl` client (eight hours, one hour idle) and the realm's refresh-token rotation with reuse detection, by the platform's lock (within 30 seconds) and by the operating system's credential store. The device grant has a known weakness, remote phishing (RFC 8628 §5.4): an attacker runs `aepctl login` and tricks a person into approving the code; the victim sees only the identity provider's page. **The sentence `aepctl` prints helps the person who started the flow and nobody else; it is not the mitigation.** The defences are the server's: (1) the identity provider's device verification and consent pages say what is being granted and to continue only if you started `aepctl login` yourself a moment ago (realm theme, consent required for the client, device code valid 300 s); (2) the platform accepts a token issued to `aepctl` only for a subject holding `platform.cli.use`, so an ordinary business user tricked into approving a code has handed over a token the platform refuses; (3) whatever such a token may do, it can decide nothing and can never be a recent sign-in (point 3). A compromised coding agent that holds a holder's token can do what point 3 allows, attributed to the person by the person's own limits, budgets and audit. Text rendered to a terminal has the characters the platform removes everywhere else removed.
The SDK wheel and the clients add no server surface; the three registry endpoints of ADR-027 generate or read evidence and decide nothing, and are authorised by `platform.registry.submit` (and `platform.registry.evaluate_live` for a live evaluation).

## Revisit when

- `openapi-typescript` stops being maintained, or Hey API reaches a stable interface.
- The written commands fall behind the description: consider generating `aepctl`'s read commands.
- A device-grant sign-in can carry a recent-sign-in request (Keycloak documents no such thing for the device grant that was read): reconsider which decisions may be commands, with the evidence shown before them.
- A second command-line tool is asked for (for example for tenant administrators): decide whether it is a profile of `aepctl` or a separate tool.
- A need appears to serve the description at run time to authenticated callers.
