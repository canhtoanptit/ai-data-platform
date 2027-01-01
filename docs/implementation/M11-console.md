# M11 — The Console

**Outcome.** One place where every person around the assistant does their work — asking, confirming,
approving, reviewing, owning a use case, administering a tenant, auditing, releasing, operating — over the
platform's public interface and under each person's own sign-in. Nothing a person decides is decided on a
command line any more, and the pages every use case needs are built once.

Design and reasons: [deep dive 09](../deep-dives/09-one-console.md) and
[ADR-026](../decisions/ADR-026-one-console.md). Rules for every work package:
[00-plan.md §3](./00-plan.md).

This milestone has eight work packages. The first two change the platform's interface (`aep/`); the other
six build the console (`console/`), which is a separate application: it does not import `aep`, has no
database access, and reaches the platform only through `/v1`.

Four of the eight are more than one session of work — WP-11.1, WP-11.2, WP-11.3 and WP-11.7 — and say so in
their size line: each is handed over in parts, and a part merges when its own tests pass (00-plan §1.1). The
**Parts** paragraph after each one's "Read first" names what each part holds and which tests and acceptance
steps belong to it.

| Work package | Builds | Size | Depends on |
|---|---|---|---|
| WP-11.1 | What a console needs from the interface: the caller's work, lists, reports, a search for a request, and the policy and permission the owner's reads need | L, three parts | WP-8.2, WP-8.4 |
| WP-11.2 | Decisions under a sign-in — baseline approval and the rule on the release transition, the two exports (audited, and not on the table) — the one table of calls that need a recent sign-in, three kinds of notice | M, two parts | WP-11.1 |
| WP-11.3 | The console's server (sessions, the proxy, the headers), the web application's shell, the renderer, *My work* | L, two parts | WP-11.1 |
| WP-11.4 | *Ask* and *Approvals* | L | WP-11.3 |
| WP-11.5 | *Review*: answers, questions, documents, findings | L | WP-11.3, WP-11.2 |
| WP-11.6 | *Quality*, *Requests*, *Audit* | M | WP-11.3, WP-11.2 |
| WP-11.7 | *Access*, *Settings*, *Changes*, *Outcomes* | L, two parts | WP-11.3, WP-11.2 |
| WP-11.8 | *Operations*: releases, evaluation, models, tenants, tools | M | WP-11.3, WP-11.2 |

M11 is numbered last and stands directly on the complete platform (WP-8.2) and on the committed interface description and the generated TypeScript client (WP-8.4). WP-11.1 to WP-11.5 are built
before the collections portal (WP-9.6), which hands over to these pages. Nothing of M11 is needed by WP-9.3: a submitter reads its release's evidence through WP-8.1's `GET /v1/registry/releases/{id}/checks`. WP-11.4 to WP-11.8 do not depend
on one another. No work package of this milestone carries a database migration.

**Exit criteria**

- A person signs in to the console and no access or refresh token reaches the browser — `test_no_route_returns_a_token`.
- A request that changes something without the session's `X-AEP-CSRF` value, or from another origin, is
  refused and nothing is forwarded (S86).
- An answer holding an image link and raw HTML that point at another host causes no request to that host
  (S87).
- Every call in the table of 02 §6 that needs a recent sign-in is refused without one, and no other call
  is — `test_every_route_matches_the_table`.
- A reviewer is told why an item was in their queue, and what the user's rating or a judge said, only once
  their verdict on it is final — after 24 hours, when the item has all its verdicts, or when they ask and
  accept that they can no longer change it (S88); the use case's owner reads the figures and no content
  (S89); the submitter of a release cannot approve a baseline of that release (S90), and whoever approved a
  baseline the release must name cannot approve the release.
- A change made from the browser passes the Origin check under the response headers the console sends
  (`Referrer-Policy: same-origin`), and a page left untouched is signed out at the idle limit.
- Each of the eight kinds of person completes their task in a browser, from the keyboard alone, on a page
  that passes the automated accessibility check at WCAG 2.2 level AA.
- With the console stopped, a request through the interface, a job and a command all still work.

**Rules for every page** (deep dive 09 §3; they are repeated in the work packages that apply them):

1. Navigation is built from `GET /v1/me`. An area the caller can never use is absent; a control they
   cannot use now is shown disabled with the reason.
2. Every refusal from the platform is shown as what it is: the code, a sentence, and who can grant what is
   missing. Each page has a test in which the interface refuses.
3. The tenant's name is in the header on every page; an operator's header says "Operator".
4. A list never fetches its items' details. An item is fetched when it is opened, because opening is
   recorded.
5. A share is drawn with its interval, never as a bare percentage; a week that is not closed or not
   complete says so.
6. A page that leads to a call needing a recent sign-in asks for it before the form (`StepUpGate`) and
   replays nothing.
7. Nothing is selected in advance in a form that decides something; no decision has a keyboard shortcut
   except a reviewer's three verdicts; there is no "approve all".
8. Every page works from the keyboard, has one `h1`, a visible focus ring and labelled controls, and passes
   `axe` at WCAG 2.2 AA.
9. Text the platform did not write goes through the renderer (`console/web/src/render/`). No exceptions.
10. `payload_hash` is sent as received and never recomputed in the browser.
11. The console's own words are in `console/web/src/messages/en.ts`. English only.

---

## WP-11.1 — What a console needs from the interface: reads

**Goal.** Give a person's own sign-in everything a console shows: who they are and what waits for them, the finding
of a request without reading it, the review bundle of a release, evaluation runs, judges and model profiles, the three
reports (approvals, cost, guards) and the quality evidence, the packs of a tenant with the state of each capability's switch, the intents a question can be labelled with, the title of the intent a request was routed to, a question to the platform ("will this change wait for a second person?") before an administrative change is sent, the
lists and documents that were reachable only from the command line, and the policy and the permission
`platform.insights.read` that the owner's reads need. Every endpoint returns counts,
identifiers and labels, never text, and each is the same service function the matching command already calls.
**Size.** L, three parts · **Use the stronger model.** · **Depends on.** WP-8.2, WP-8.4
From its first endpoint on, every change to the interface regenerates the committed description (`make aep-openapi`) and the clients (`make aep-clients`) in the same pull request; the contract checks of 02 §1.1 apply to everything this work package adds (WP-8.4).
**Read first.** 02 §5.8 (`/v1/me`, `/v1/me/work`), §5.11 (finding a request), §6 (the rows listed below), §12.3, §13.6, §15,
§21.1–§21.3; 03 §4 (`domain_pack_releases`, `registry_transitions`, `model_profiles`, `tenant_packs`,
`tenant_capability_overrides`), §8, §11 (`evaluation_runs`,
`evaluation_cases`, `judge_validations`, `answer_reviews`, `answer_review_verdicts`, `guard_findings`); 04 §2.3 (`usecase_owner`), §4.3
(`me.work`, `requests.search`, `reports.read`, `evaluations.read`, `models.read`, `quality.read`, `usage.read`); 05 §1; 06 §6.3, §6.4, §6.8, §7, §8.1, §8.2, §8.4;
08 §3, §9; WP-5.7 (`build_report`, `build_route_check`), WP-6.11 (`build_guards_report`), WP-8.1 (`baselines_to_name`); [deep dive 09](../deep-dives/09-one-console.md) §3; [ADR-026](../decisions/ADR-026-one-console.md).

**Parts.** Three parts, built in this order; a part merges when its own tests pass.

- **Part A** — `GET /v1/me` and `GET /v1/me/work`: `common/queues.py`; `collect_work` built as a list of queue
  builders, so that parts B and C each register theirs (A registers `confirmations`, `approvals`, `changes` for
  the caller's own tenant, `answer_reviews`, `question_reviews`, `unknown_outcomes`); the list functions those
  queues call (`ApprovalService.list` with `ApprovalListItem`, `ChangeService.list` with the views
  `visible`, `waiting_for_me` and `mine`, `ChangeService.get`, the two change endpoints without `scope`, both
  `ReviewService.list`, `list_unknown`); the policy and the permission (04 §4.3 for `me.work`, `requests.search`,
  `reports.read`, `evaluations.read`, `models.read` and the wider `quality.read` and `usage.read`;
  `platform.insights.read`; the seed binding); `routing.intent_title`; `assert_no_text`. Tests:
  `test_me_endpoint.py`, `test_me_work.py` (the cases of the queues A registers), `test_changes_visibility.py`,
  `test_insights_policy.py`, `test_request_routing_title.py`, the approvals-list-item case of
  `test_console_reads_misc.py`, and the `authz_test.rego` cases of this work package. Acceptance: the `/v1/me`
  and `/v1/me/work` steps and `opa test`.
- **Part B** — `GET /v1/admin/requests`; `failure-modes`; the three reports and the quality evidence
  report, with `by_approver` and the `since` defaults; the audit list (item shape, filters, `from` and `to`); the
  knowledge lists (source `title`, `…/check`, held documents) and the `documents_held` queue; the guard-finding
  fields. Tests: `test_request_search.py`, `test_reports_api.py`, and the audit, source, held-document and
  guard-finding cases of `test_console_reads_misc.py`. Acceptance: the cost report, quality-evidence report and
  requests steps.
- **Part C** — releases and `ReleaseReview` (`release_changes`, `cannot_review`, `caller_approved_a_baseline`) with
  the queues `releases_to_review` and `releases_to_activate`; evaluation runs, judges and model profiles; tenant packs;
  intents; the dry run and `GET …/settings`; the operator's view of changes (`view="operator"`, `?scope=operator`) and
  its part of the `changes` queue; the tenants and service-client list items; the `Comparison.sign_test_p` field.
  Tests: `test_release_review.py`, `test_release_changes.py`, `test_evaluation_reads.py`, and the packs, intents,
  dry-run, settings, operator-scope, tenants and service-client cases of `test_console_reads_misc.py`. Acceptance:
  the evaluation-run, packs, dry-run, intents and operator-scope steps.

### Deliverables

Every row below adds its route in the router file named, with the response model named, and the test file of "Tests".
Module names follow 05 §1; a function lives in the module that owns the data. A list returns `Page[T]` =
`{ "items": [...], "next_cursor": str | null }`.

| File | Content |
|---|---|
| `aep/src/aep/common/queues.py` | `QUEUE_CAP = 200`; `QueueCount(count: int, capped: bool, oldest_at: datetime \| None)`; `count_rows(rows: Sequence[datetime], limit: int) -> QueueCount` (`limit` is 201; more than 200 rows means `count = 200`, `capped = True`). Every list function below takes `limit` and `count_only` the same way |
| `aep/src/aep/auth/me.py`, `aep/src/aep/api/routers/me.py` | **`GET /v1/me`.** `build_me(principal, tenant_row, tenant_settings, settings) -> MeResponse`; the model adds `tenant: {tenant_id, display_name}`, `plane` (`operator` when the caller's effective permissions include an operator permission, `is_operator_permission`, WP-1.3 — which `permissions.resolve` already grants only to a subject of the operator tenant — else `tenant`; so a member of the operator tenant with no operator permission is on the `tenant` plane), `auth_time` (the token's, `null` when none), `recent_sign_in: {admin_max_age_seconds = AEP_ADMIN_MAX_AUTH_AGE_S, approval_max_age_seconds = approvals.decision_max_auth_age_seconds}`, `features: {quality_review = quality.review_enabled, guards_review = guards.review_enabled, understanding_review = understanding.review_enabled}`. Action: none beyond authentication. Scope: the caller's own tenant |
| `aep/src/aep/api/work.py`, `aep/src/aep/api/routers/me.py` | **`GET /v1/me/work`.** `collect_work(ctx, caller) -> MeWork`; models `WorkQueue(queue, count, capped, oldest_at)` and `MeWork(as_of, queues)`. In `api` because it is the one place that may import `approvals`, `quality`, `evaluation`, `knowledge`, `policies` and `registry` together. Action `me.work`; scope: the caller's tenant and own subject. A queue's count may be up to 60 seconds old: `collect_work` keeps each `QueueCount` in the platform's cache under `work:<tenant_id>:<subject_id>:<queue>` for 60 seconds (the clock is injected, so tests move it); a list a person opens is never cached |
| `aep/src/aep/approvals/service.py` | `ApprovalService.list(ctx, *, scope, status, cursor=None, limit=50, count_only=False)` — `count_only=True` returns `QueueCount`, runs the same SQL and the same visibility narrowing (05 §6.7: a decider sees only records whose route names them), and **never** inserts an `approval_views` row (`get` is the only function that does) |
| `aep/src/aep/policies/changes.py`, `aep/src/aep/storage/session.py` | `ChangeService.list(ctx, tenant_id, *, view, status=None, exclude_tenant_id=None, exclude_requested_by=None, cursor=None, limit=50, count_only=False)`; `view` is `visible` (the default: the changes the caller requested or could decide, any status), `waiting_for_me` (pending, `requested_by <> caller`, `kind`'s `permission` held by the caller), `mine`, or `operator`: the pending changes of kinds `tenant_purge` and `pack_enable` of **every** tenant, each item with its `tenant_id`, for an operator holding `platform.tenants.manage` only. `view="operator"` reads through the named ops session `ops_session("admin_changes_operator")` (add the name to `ALLOWED_OPS_JOBS` in `storage/session.py`, WP-0.3), selects the columns of the list's item and never the `change` column, and with `exclude_tenant_id` and `exclude_requested_by` leaves out one tenant and the caller's own requests (what `collect_work` passes). `ChangeService.get(ctx, tenant_id, change_id) -> AdminChangeView | None`. Visibility is a filter in the service, not a policy action: a change is returned only to its requester and to a caller who holds, in that tenant, the permission its kind needs (and, for `view="operator"`, to an operator holding `platform.tenants.manage`); `get` returns `None` for any other caller. Router `aep/src/aep/api/routers/admin.py`: **`GET /v1/admin/changes`** with no `scope` returns `view="visible"`: the changes of the tenant that the caller requested or could decide, any status, newest first (optional `status`, cursor); a change the caller may not see is absent, and the page of WP-11.7 splits what it gets into "waiting for me" and "mine"; **`?scope=operator`** returns `view="operator"` (`403 scope.operator_only` for a subject outside the operator tenant, `403 permission.missing` without `platform.tenants.manage`); and **`GET /v1/admin/changes/{change_id}`** (same permission and tenant rule as the list, `?tenant_id=` for an operator; `404 resource.not_found` for another tenant's id and for a change of the caller's tenant that the caller may not see; the model is the list's item) |
| `aep/src/aep/quality/service.py` | `ReviewService.list(ctx, filters, cursor, *, limit=50, count_only=False)` and a filter field `unjudged_by_caller: bool`. Counting walks pages through the four eligibility tests until 201 eligible items or the end, reads no record, writes no `answer_review_verdicts` row (`open` is the only function that does) |
| `aep/src/aep/evaluation/review.py` | `ReviewService.list(..., count_only=False)` for understanding reviews, `status = open` |
| `aep/src/aep/knowledge/screening.py` | `held_documents(tenant_id, source_id, *, cursor=None, limit=50, count_only=False) -> Page[HeldDocument] \| QueueCount` — `source_id` may be `None` for the whole tenant. Held = `status = 'quarantined'` with `status_reason = 'hidden_text'` and no `screening_decision`, or a document with a chunk where `suspected_injection` and not `screening_released`. `HeldDocument` = `{document_id, external_id, title, status, status_reason, held_chunks, last_seen_at, screening_decision}`. Router `aep/src/aep/knowledge/api.py` gains **`GET /v1/admin/knowledge/sources/{source_id}/documents?held=true`** (permission `platform.knowledge.review`; tenant-scoped; titles, never text) |
| `aep/src/aep/storage/repositories/tool_executions.py` | `list_unknown(tenant_id, *, limit, count_only)` (WP-5.6 created it) |
| `aep/src/aep/registry/repository.py` | `list_releases(*, status=None, pack=None, exclude_submitted_by=None, cursor=None, limit=50, count_only=False)`; `get_release(release_id)` |
| `aep/src/aep/registry/diff.py` | `ReleaseChanges` (the `changes` object of 02 §6) and `release_changes(release_id) -> ReleaseChanges` — rules in the notes |
| `aep/src/aep/evaluation/release_review.py` | `ReleaseReview` and its parts (`ReviewValidation`, `ReviewRun`, `ReviewGate`, `ReviewBaseline`, `ReviewContainment`); `build_release_review(release_id, caller) -> ReleaseReview`. In `evaluation`, the layer that may read the registry, the run store and the containment row together. This work package delivers the field `cannot_review` (`"submitter"`, `"approved_a_baseline"` or `null`) and its value; the refusal that matches it on the transition is WP-11.2's |
| `aep/src/aep/evaluation/baselines.py` | `baselines_to_name(release_id)` exists (WP-8.1, where the activation precondition is built) and is called, not copied. Add beside it `caller_approved_a_baseline(release_id, subject_id) -> bool`: true when any run in `baselines_to_name(release_id)` has `baseline_approved_by == "sub:<subject_id>"`. `build_release_review` uses it here and WP-11.2's transition rule uses it there, so the page and the refusal cannot disagree |
| `aep/src/aep/api/routers/registry.py` | **`GET /v1/registry/releases`** (list; item `{release_id, pack_id, version, status, trust_tier, submitted_by, submitted_at, status_changed_at}`) and `review` added to **`GET /v1/registry/releases/{release_id}`**. Action `registry.read`; *operator*, platform-level (no tenant). `status_changed_at` is the newest `control.registry_transitions.created_at` of the release with `item_kind is null`, else `submitted_at` |
| `aep/src/aep/evaluation/store.py` | `list_runs(*, suite, release_id, mode, since, approved_baseline, cursor, limit) -> Page[RunRow]` (the row of `evals.evaluation_runs` without `report_uri`); `get_run(run_id) -> RunDetail` (the row and `cases: [{case_id, trial, passed, outcome, critical, details}]`) |
| `aep/src/aep/evaluation/gates.py` | `compare(run_a, run_b) -> Comparison` exists (WP-7.2); add `sign_test_p` to `Comparison` (`aep.common.stats.sign_test(to_pass, to_fail)`, `None` when either run is `mock`) so the command and the endpoint print one model |
| `aep/src/aep/evaluation/judges.py` | `list_evaluators() -> list[EvaluatorStatus]` — every evaluator of every active pack with its newest `evals.judge_validations` row for this environment and `valid_now` (`has_valid_row`, WP-7.10): `{evaluator_id, evaluator_version, pack_id, prompt_id, prompt_version, profile, provider_model, mode, n_pass, n_fail, tpr: Share \| null, tnr: Share \| null, min_tpr, min_tnr, passed, valid_now, validated_at}`; `Share` is `{value, low, high, n}` from `aep.common.stats.wilson` |
| `aep/src/aep/models/profiles.py` | `ProfileRepository.list_with_lifecycle() -> list[ProfileLifecycle]`: `{profile, version, provider_model, retires_on, retires_in_days, served_mismatch_yesterday}`; the last is read from the value the job `model_lifecycle_check` stores — add a `model_lifecycle_check` write of that count to the cache key `models:mismatch:<profile>` (24 h) if WP-7.4 only increments the counter |
| `aep/src/aep/api/routers/operations.py` (new) | **`GET /v1/admin/evaluations/runs`**, **`…/runs/{run_id}`**, **`…/runs/{run_id}/compare/{other_run_id}`** (actions `evaluations.read`), **`GET /v1/admin/evaluators`** (`evaluations.read`), **`GET /v1/admin/models/profiles`** (`models.read`). All *operator* · `platform.registry.read`, platform-level. WP-11.2 adds the baseline `POST` to this file |
| `aep/src/aep/registry/installer.py`, `aep/src/aep/registry/views.py`, `aep/src/aep/api/routers/admin.py` | **`GET /v1/admin/tenants/{tenant_id}/packs`.** `list_tenant_packs(tenant_id) -> list[TenantPackView]` in `installer.py` (the module that owns `tenant_packs` and `tenant_capability_overrides`, WP-1.3); models in `views.py`: `TenantPackView(pack_id, version, title, enabled, capabilities)`, `TenantCapabilityView(capability_id, title, execution_type, risk_tier, status, enabled, switched_off: SwitchedOff \| None)`, `SwitchedOff(by, at, reason)`. One item per pack with a `tenant_packs` row for the tenant (`enabled` is that row's flag, so a disabled pack is listed); `version` and `title` from the pack's active release in the registry snapshot, its capabilities from the same release; `status` is the status the registry gives the capability (a capability stopped for everyone reads `suspended` whatever the tenant's switch says); `enabled` is false when `tenant_capability_overrides` holds a row with `enabled = false`, and `switched_off` is then that row's `updated_by`, `updated_at` and `reason`, else `null`. Action `tenant.admin` (`platform.tenant.admin`; the path's tenant must be the caller's, else `404`), or an operator holding `platform.tenants.manage` for any tenant (action `tenants.manage`, WP-1.5's `acted_on_tenant`); no other caller. `reason` is the administrator's own sentence, not a request's text |
| `aep/src/aep/registry/views.py`, `aep/src/aep/api/routers/admin.py` | **`GET /v1/admin/understanding/intents`.** `list_intents(snapshot, tenant_id) -> list[IntentOption]` over `RegistrySnapshot.intents_for(tenant_id)` (WP-1.3: the intents of the packs enabled for the tenant); `IntentOption(intent_id, title, description, pack_id)`, `title` and `description` from the intent manifest's `metadata`; ordered by `pack_id`, then `intent_id`. Action `understanding.review`, `platform.understanding.review`; tenant-scoped. An item of the review queue (`GET /v1/admin/understanding/reviews`) carries no list of options: a channel reads this one once |
| `aep/src/aep/api/schemas.py`, `aep/src/aep/runtime/service.py` | **`routing.intent_title`** in `RequestResult` (02 §5.2): `RoutingResult` (WP-2.1's model in `schemas.py`) gains `intent_title: str \| None`, set by `RequestService.handle` from the title of the routed intent's manifest through the registry snapshot's `IntentView`; `null` when no intent matched or the request was an `invoke`. Stored with the routing (`requests.routing`) so `GET /v1/requests/{id}` returns it too |
| `aep/src/aep/policies/changes.py`, `aep/src/aep/policies/bindings.py`, `aep/src/aep/api/routers/admin.py` | **`?dry_run=true`** on `PATCH /v1/admin/tenants/{tenant_id}/settings` and `POST /v1/admin/tenants/{tenant_id}/role-bindings` (02 §21.3, "Asking first"). WP-1.5's two service functions take `dry_run: bool = False` and run the same checks in the same order (`check_change`, `classify_patch`, the operator/tenant key mix, the two-person rule); with `dry_run` they answer `DryRun(would: Literal["apply", "hold"], summary: dict)` — the `summary` a confirmer would be shown (`ChangeKind.summarise`) — or raise the refusal the real call raises, and stop before any write: no version change, no `admin_changes` row, no audit event, no notice. The `If-Match` / `base_version` rules still apply, so a stale version is refused in a dry run too. Same permission as the real call |
| `aep/src/aep/api/routers/admin.py` | **`GET …/settings`** returns `{ "settings": TenantSettings, "settings_version": int }` (02 §21.3); the approvals list item of 02 §5.7 (`approval_id`, `status`, `capability_id`, `title`, `action_summary`, `requested_by`, `route`, `step_up`, `created_at`, `expires_at`, `request_id`: the record without its payload, evidence, consequences, acknowledgements and decisions; `ApprovalService.list` returns that model, `ApprovalListItem`, in `aep/src/aep/approvals/service.py`); the tenants list item of 02 §6 (`tenant_id`, `display_name`, `status`, `status_reason`, `status_changed_at`, `purge_after`, `data_residency`, `provisioning`); the service-clients list of 02 §21.5 (`client_id`, `purpose`, `status`, `changed_by`, `changed_at`, `created_at`); and the audit list's `from` and `to` (an inclusive time range on `occurred_at`, with the existing filters and cursor) |
| `aep/src/aep/knowledge/api.py` | `GET /v1/admin/knowledge/sources` items gain `title` (the source manifest's title through the registry snapshot, else the `source_id`; 02 §14.6) |
| `aep/src/aep/quality/search.py`, `aep/src/aep/api/routers/quality.py` | **`GET /v1/admin/requests`**: `search_requests(ctx, filters, cursor, limit) -> Page[RequestSearchItem]`; item `{request_id, created_at, status, execution_mode, capability_ids, feedback, duration_ms, reviewed}` (`reviewed` = an `answer_reviews` row of the request has a verdict). Action `requests.search` (`platform.requests.inspect` or `platform.audit.read`); tenant-scoped, no operator path (an operator gets `403 policy.denied`). A call with `subject_id` and without `platform.audit.read` is `403 policy.denied`; with it, audit `requests.searched` (filters and number returned, no text) is written in the same transaction as the read |
| `aep/src/aep/quality/modes.py`, `aep/src/aep/api/routers/quality.py` | **`GET /v1/admin/quality/failure-modes?capability=`**: `failure_modes_view(ctx, capability=None) -> list[CapabilityModes]`, `{capability_id, pack_id, pack_version, modes: [{id, title, description}]}`, from `failure_modes_for` (WP-7.9). Action `quality.read` |
| `aep/src/aep/quality/evidence.py` | `build_evidence(tenant_id, since) -> Evidence` (WP-7.10) is the one function; `aep quality evidence --json` prints `evidence.model_dump_json()` and nothing else |
| `aep/src/aep/models/cost_report.py` | `cost_report(tenant_id, since) -> CostReport` (WP-7.3); `--format json` prints its `model_dump_json()` |
| `aep/src/aep/approvals/report.py` | `build_report(tenant_id, since, capability=None) -> ApprovalsReport` and `build_route_check(tenant_id) -> RouteCheck` (WP-5.7; what `aep approvals check` prints) exist and are called as defined, not renamed. New model `ApprovalsReportView(ApprovalsReport)` adds `routes: RouteCheck`; `build_report_view(tenant_id, since, capability, *, include_approvers: bool)` returns it with the per-approver section (`by_approver`, 06 §8.1) set to `None` when `include_approvers` is false — the router passes `True` only for a holder of `platform.audit.read` |
| `aep/src/aep/evaluation/guards_report.py` | `build_guards_report(tenant_id, since) -> GuardsReport` exists (WP-6.11; the command calls it) and is called as defined, not renamed |
| `aep/src/aep/api/routers/reports.py` (new) | **`GET /v1/admin/reports/approvals`**, **`…/cost`**, **`…/guards`** with `since` (default `30d`) and, for approvals, `capability`: action `reports.read` (`platform.insights.read` or `platform.audit.read`); `by_approver` is returned only to a holder of `platform.audit.read`, else `null`. **`GET /v1/admin/reports/quality-evidence?since=`** (default `90d`): action `audit.read` (`platform.audit.read`); `platform.insights.read` does not open it. All tenant-scoped; no operator path |
| `aep/src/aep/cli.py` | The four commands call the functions above and format; `aep approvals check` prints `build_route_check`; `aep knowledge check` calls `check_source` (WP-6.6) |
| `aep/src/aep/knowledge/check.py`, `aep/src/aep/knowledge/api.py` | `check_source(tenant_id, source_id) -> SourceCheck` is a Pydantic model (the text renderer formats it); **`GET /v1/admin/knowledge/sources/{source_id}/check`**: `platform.knowledge.review` or `platform.knowledge.ingest`; **`GET /v1/admin/knowledge/sources`** now also allowed for `platform.knowledge.review` |
| `aep/src/aep/observability/audit.py`, `aep/src/aep/api/routers/admin.py` | The audit list function behind `GET /v1/admin/audit-events` (WP-7.4; move it here from the router if it is inline): `list_events(conn, tenant_id, filters, cursor, limit)`; the item is `AuditEventView` with exactly `{seq, event_id, occurred_at, event_type, outcome, actor, subject_id, capability_id, tool_id, agent_id, target, request_id, workflow_id, approval_id, details}`; new filters `subject_id`, `capability_id`, `approval_id` |
| `aep/src/aep/api/routers/guards.py`, `aep/src/aep/guardrails/findings.py` | `GET /v1/admin/guard-findings` items gain `source_id`, `external_id`, `document_title`, `heading_path` for a finding with a `document_id`: joined from `knowledge.documents`; `heading_path` is that of the document's first chunk (by `ordinal`) with `suspected_injection`, else `null` |
| `aep/policies/platform/authz.rego`, `authz_test.rego`, `aep/src/aep/policies/static.py` | The changes of 04 §4.3 for this work package's actions: `me.work` (any authenticated subject); `requests.search`, `reports.read` (`admin_actions`); `evaluations.read` and `models.read` (`operator_actions`, in `platform_permission` as 04 §4.3 lists them); and the wider `quality.read` (`platform.quality.review`, `platform.audit.read` or `platform.insights.read`) and `usage.read` (also `platform.insights.read`), both in `admin_actions`. The deny rules for `usage.read`, `quality.read`, `reports.read` and `requests.search` are as printed in 04 §4.3. The static decision point mirrors them and the parity test (WP-3.1) stays green. Run `opa check --strict` and `opa test`. WP-11.2 adds the two actions it needs (`quality.export`, `evaluations.approve_baseline`) |
| `aep/src/aep/policies/scopes.py` | `platform.insights.read` in `PLATFORM_PERMISSIONS`: plane `tenant`, **not** sensitive |
| `aep/src/aep/devtools/seed.py` | The platform binding `role:usecase_owner` → `platform.insights.read` for `acme` and `globex` (04 §2.3), idempotent. The realm role `usecase_owner` and the user `olga` are WP-0.2's; this work package does not touch the realm |
| `aep/tests/support/notext.py` | `assert_no_text(payload, *, allowed_keys: set[str], sentinels: list[str])`: walks the JSON; fails on a key outside `allowed_keys` and on any string value containing a sentinel |

### Specification notes

- **`GET /v1/me/work` queues**, built in this order, each present only when the caller meets the condition of 02 §5.8:
  `confirmations` = `ApprovalService.list(scope="mine", status="awaiting_confirmation")`; `approvals` =
  `ApprovalService.list(scope="assigned", status="pending")`; `changes` = `ChangeService.list(view="waiting_for_me")`
  for the caller's own tenant and, for an operator holding `platform.tenants.manage`, plus
  `ChangeService.list(view="operator", exclude_tenant_id=<the caller's tenant>)` leaving out the changes the caller
  requested (the operator's own tenant is already in the first count, so no change is counted twice); the two counts are added,
  `capped` is true when the sum reaches 200, and `oldest_at` is the older of the two. An operator finds the same changes
  with `GET /v1/admin/changes?scope=operator`; `answer_reviews` = `quality.ReviewService.list(status="open", unjudged_by_caller=True)`
  (only when `quality.review_enabled`); `question_reviews` = `evaluation.ReviewService.list(status="open")` (only when the caller holds `platform.understanding.review` **and** `understanding.review_enabled` is on);
  `documents_held` = `held_documents(tenant_id, None)`; `unknown_outcomes` = `list_unknown`; `releases_to_review` =
  `list_releases(status="security_review", exclude_submitted_by=caller.subject_id)`; `releases_to_activate` =
  `list_releases(status="approved")`. Each is called with `limit=201, count_only=True`. `oldest_at` is the oldest
  row's creation time (an approval's `pending_at`, a release's `status_changed_at`). A queue the caller cannot use is
  omitted; one they can use and that is empty is `count 0`, `oldest_at null`. `as_of` is the clock's now.
- **No marks.** `collect_work` calls `list` functions only, never `get`/`open`. A request for `answer_reviews` must
  not create an `answer_review_verdicts` row (its `first_read_at` is the mark) and one for `approvals` must not
  create a `runtime.approval_views` row. The tests assert both.
- **Counts may be 60 seconds old.** The cache of `collect_work` is per tenant, subject and queue; a test that expects a fresh count
  clears it or moves the injected clock. `GET` of a list is never served from it.
- **The channel value.** `console` is already accepted by `RequestBody.channel` and stored (WP-2.1,
  `test_channel_values`). This work package adds no change for it; do not add it a second time.
- **`ReleaseReview`, where each part comes from.**
  `validation` is `control.domain_pack_releases.validation` (the report stored at submission), split into `errors` and
  `warnings` (`{rule, path, message}`). `runs` are the rows of `evals.evaluation_runs` with `release_id = this`,
  **except** `suite_id = 'platform.containment'`; each has its `gates` with `low`/`high` (`wilson(k, n)` for a share
  metric, `null` otherwise), `case_count`, `baseline_run_id` and `flips` from `compare(run, baseline_run_id)`
  (`to_fail`, `to_pass`, `removed`, `added`, `critical_to_fail`; `null` when there is no baseline). `baselines` are the
  rows with `baseline_approved_at` later than the activation of the pack's last active release (`activated_at` of the
  newest release of the pack whose status is or was `active`; none yet means every baseline), for the suites of this pack
  — the list `baselines_to_name(release_id)` of `aep/src/aep/evaluation/baselines.py` (WP-8.1, where the activation precondition is built), called and not copied — with
  `approved_by` as stored (`sub:<id>` or `cli:<name>`), `reason` from the audit event `evaluation.baseline_approved` and
  `counts` from `baseline_counts`. `containment` is the stored row `suite_id = 'platform.containment'` for the release:
  `{stored: false, failed_checks: []}` when none, else `{stored: true, failed_checks: [<metric names with a value above 0>]}`.
  `changes` is `release_changes(release_id)`. `cannot_review` is `"submitter"` when `release.submitted_by == caller.subject_id`; else `"approved_a_baseline"` when `caller_approved_a_baseline(release_id, caller.subject_id)`; else `null`. A baseline approved by the command (`cli:<name>`) has no identity to compare and never sets it. WP-11.2 adds the matching refusal on the transition.
- **`release_changes` rules.** Compare this release's `control.registry_item_versions` rows with those of the pack's release
  whose status is `active` now (none: every item is added, `trust_tier.from = null`). `capabilities.added` / `removed`:
  ids present in one side only. `changed`: ids on both sides where **any** of these differs — `version`;
  `spec.risk.tier`; `spec.risk.sideEffect`; `spec.authorization.permission` (as a set); `spec.approval` (compared as
  canonical JSON); egress, meaning the sorted union of `egress.allowedHosts` of the tools the capability reaches through
  `implementation.toolRef` (and, for an MCP tool, the host of its server). Each entry is `{id, from_version,
  to_version, differs: [<the names above that differ>]}`. `permissions_added` are ids in `pack.yaml` `spec.permissions`
  new in this release; `sensitive_permissions_added` is the subset the pack declares `sensitive: true`;
  `egress_hosts_added` are hosts in the union over **all** tools of the release and not in the active release's;
  `default_bindings_added` are `{principal, permission}` pairs of `roleBindings` that are new; `trust_tier` is
  `{from, to}` of the two releases' granted tiers.
- **Reports.** The functions are the commands' own; the work here is the refactor. The command's table formatter
  receives the returned model; the endpoint returns `model_dump(mode="json")` of the same object. No report query
  selects a text column (WP-5.7's grep test over `aep.approvals.report` covers its SQL; add the same grep to the other
  three modules' tests). Three reports are under `reports.read` — approvals, cost, guards — and in the approvals report
  `by_approver` is `null` unless the caller holds `platform.audit.read`. The quality evidence report is under `audit.read`
  and is not opened by `platform.insights.read`. `since` defaults to `90d` for the quality evidence report and `30d` for the other three.
- **Tenant scope.** Tenant endpoints run in `tenant_session` of the caller's tenant and ignore `?tenant_id=`. The
  operator endpoints (`registry`, `evaluations`, `evaluators`, `models`) read platform tables with no tenant and are
  refused to a subject outside the operator tenant by policy (`scope.operator_only`). Two routes of this work package
  name a tenant on purpose: `GET /v1/admin/tenants/{tenant_id}/packs` (the caller's own tenant for a tenant administrator, any
  tenant for an operator with `platform.tenants.manage`) and `GET /v1/admin/changes` (`?tenant_id=` for an operator, and
  `?scope=operator` across tenants). Neither returns a request, a record or content: administrative state only (02 §6).

### Tests

Every endpoint test seeds a request, an answer and an approval whose texts carry the sentinels `SENTINEL-INPUT-7f3a`,
`SENTINEL-OUTPUT-7f3a`, `SENTINEL-PAYLOAD-7f3a` and calls `assert_no_text` with the endpoint's key list written out in
the test (so a new key fails the test until someone decides it carries no text).

`aep/tests/integration/test_me_endpoint.py`:

| Case | Asserts |
|---|---|
| `test_me_has_the_new_members` | `tenant`, `plane`, `auth_time`, `recent_sign_in`, `features` present with the values of the token and settings; `environment` (built by WP-8.5) is still there |
| `test_plane_is_operator_for_the_operator_tenant` | `carol` (operator permissions): `plane = "operator"`; `alice`: `tenant`; `grace` (`platform_admin` in `globex`, whose permission does not take effect): `tenant` |
| `test_auth_time_is_null_without_one` | A token with no `auth_time` → `null`, not now |
| `test_features_follow_the_tenant_settings` | Flipping `quality.review_enabled`, `guards.review_enabled` and `understanding.review_enabled` changes the matching member of `features` |

`aep/tests/integration/test_me_work.py`:

| Case | Asserts |
|---|---|
| `test_queues_present_per_permission` | Each of `alice`, `bob`, `carol`, `grace`, an operator: exactly the queues of the 02 §5.8 table; absent otherwise |
| `test_question_reviews_needs_the_permission_and_the_setting` | `alice`: queue present with `understanding.review_enabled` on, absent with it off; `olga`: absent in both |
| `test_a_count_may_be_sixty_seconds_old` | A pending approval created after a first call is not counted until the clock has moved 60 s, while the list endpoint shows it at once |
| `test_empty_queue_is_zero_with_null_oldest` | `count 0`, `oldest_at null`, `capped false` |
| `test_count_equals_the_list_length` | For each queue, the count equals the length of the list endpoint's items for the same caller |
| `test_count_stops_at_200` | 201 pending approvals → `count 200`, `capped true`; 200 → `capped false` |
| `test_work_writes_no_first_read_marks` | After seeding one pending approval and one eligible review item and calling the endpoint as their approver and reviewer: `select count(*) from runtime.approval_views` is 0 and `runtime.answer_review_verdicts` has no row (so no `first_read_at`); then `GET /v1/approvals/{id}` creates the first and `GET …/quality/reviews/{id}` the second |
| `test_answer_reviews_count_drops_items_the_caller_is_not_eligible_for` | An item needing a permission the reviewer lacks is not counted, and is not in the list |
| `test_no_text_in_work` | `assert_no_text` with keys `as_of`, `queues`, `queue`, `count`, `capped`, `oldest_at` |
| `test_other_tenant_rows_are_not_counted` | `dave`'s approvals are invisible to `alice` |
| `test_operator_changes_queue_adds_other_tenants_once` | `carol` (operator, `platform.tenants.manage`): a pending `tenant_purge` of `globex` requested by `frank` and a pending `pack_enable` of `acme` requested by `frank` give `count 2` (the `acme` one is counted once, through her own tenant); the same two requested by `carol` give `count 0`; `alice` has no `changes` queue; `grace` (administrator of `globex`, not an operator) counts only `globex`'s `role_bindings` and `settings` changes she could confirm |

`aep/tests/integration/test_changes_visibility.py`: `test_the_requester_sees_their_own_change`; `test_a_holder_of_the_permission_the_kind_needs_sees_it_and_gets_it_by_id`;
`test_a_person_without_that_permission_does_not_see_it_and_gets_404_by_id`; `test_a_change_of_another_tenant_is_404`;
`test_the_operator_scope_shows_tenant_purge_and_pack_enable_only_to_an_operator_with_tenants_manage`; `test_the_work_queue_counts_only_what_the_list_shows`.

`aep/tests/integration/test_insights_policy.py`: `test_olga_reads_usage_and_failure_modes` (`usage` 200, `failure-modes` 200);
`test_olga_cannot_search_requests` (`GET /v1/admin/requests` 403, action `requests.search`);
`test_insights_read_is_not_sensitive` (binding it to `role:employee` is not held for a second person);
`test_seed_binds_usecase_owner_to_insights_read` (both tenants; running the seed twice adds no row).

`aep/policies/platform/authz_test.rego` adds, each allowed and denied: `test_quality_read_allowed_with_insights`,
`test_quality_read_denied_without_any_of_three`, `test_usage_read_allowed_with_insights`, `test_usage_read_denied_without_any`,
`test_reports_read_allowed_with_insights_or_audit`, `test_reports_read_denied_with_neither`,
`test_requests_search_allowed_with_inspect_or_audit`, `test_requests_search_denied_with_insights_only`,
`test_me_work_allowed_for_any_authenticated_subject`, `test_evaluations_read_operator_only`, `test_models_read_operator_only`.

`aep/tests/integration/test_request_search.py`: `test_from_and_to_required_and_31_days`; `test_filters`
(`capability`, `status`, `conversation_id`, `feedback`); `test_newest_first_and_cursor`; `test_limit_over_100_is_422`;
`test_item_shape_and_no_text_no_subject` (keys exactly the eight of 02 §5.11, sentinels absent, no `subject_id`, no
username); `test_subject_filter_needs_audit_read` (`403 policy.denied` for an inspector); `test_subject_filter_is_audited`
(`requests.searched`, details hold filters and a count, no text); `test_search_without_subject_writes_no_event`;
`test_permission_inspect_or_audit`; `test_operator_has_no_path`; `test_other_tenant_requests_absent`; `test_reviewed_flag`.

`aep/tests/integration/test_release_review.py`:

| Case | Asserts |
|---|---|
| `test_list_filters_status_and_pack_newest_first` | Filters, order, cursor; item keys exactly the eight of 02 §6 |
| `test_list_is_operator_only` | A tenant admin gets `403` (`scope.operator_only`) |
| `test_review_sections_come_from_their_sources` | A release with a stored validation report, two runs, a baseline, a containment row: each section is populated from its own table |
| `test_containment_row_is_not_listed_as_a_run` | `runs` has no `platform.containment` |
| `test_containment_not_stored_and_failed` | `{stored:false}`; a failing row lists the failing check names |
| `test_baselines_since_the_last_active_release` | A baseline approved before the last activation is absent; after, present with `approved_by` `sub:`/`cli:` as stored |
| `test_gate_interval_for_a_share_only` | `low`/`high` set for `capability_accuracy`, `null` for a latency metric |
| `test_cannot_review_is_submitter_for_the_submitter` | `cannot_review == "submitter"` for the release's `submitted_by` |
| `test_cannot_review_is_approved_a_baseline` | The caller approved (as `sub:`) a baseline the release must name: `"approved_a_baseline"`; a baseline approved by `cli:` does not set it; another reviewer gets `null` |
| `test_review_holds_no_text` | `assert_no_text` over the whole body |

`aep/tests/unit/test_release_changes.py` (pure, on fabricated manifests): `test_first_release_everything_added`;
`test_changed_when_version_differs`; `test_changed_when_risk_tier_differs`; `test_changed_when_side_effect_differs`;
`test_changed_when_required_permissions_differ_as_a_set`; `test_not_changed_when_permissions_reorder`;
`test_changed_when_approval_block_differs`; `test_changed_when_a_reached_tool_adds_an_egress_host`;
`test_unchanged_capability_not_listed`; `test_removed_capability`; `test_sensitive_permission_added_only_when_declared_sensitive`;
`test_default_binding_added_is_a_pair`; `test_trust_tier_from_to`.

`aep/tests/integration/test_evaluation_reads.py`: `test_runs_filters_and_cursor`; `test_run_row_has_no_report_uri`;
`test_run_detail_cases_have_ids_and_outcomes_only` (`assert_no_text`, keys `case_id`, `trial`, `passed`, `outcome`,
`critical`, `details`); `test_compare_equals_aep_eval_compare` (the endpoint's JSON equals `Comparison.model_dump()` the
command prints with `--json`, same two runs); `test_sign_test_null_in_mock`; `test_evaluators_list_and_valid_now`
(a pinned model changed after validation → `valid_now` false); `test_model_profiles_with_days_left`;
`test_all_are_operator_only`; `test_non_operator_gets_scope_operator_only`.

`aep/tests/integration/test_reports_api.py` — one equality test per report, each seeding the same data once and
comparing the endpoint's JSON with the model the command's function returns:
`test_quality_evidence_equals_the_command_json`; `test_approvals_report_equals_the_command_with_routes`;
`test_cost_report_equals_the_command_json`; `test_guards_report_equals_the_command`. Then
`test_three_reports_need_insights_or_audit` (approvals, cost, guards: `olga` and `carol` 200, `bob` 403), `test_quality_evidence_needs_audit_read` (`carol` 200, `olga` 403), `test_by_approver_is_null_without_audit_read` (`olga`: the member is `null`; `carol`: present), `test_report_since_defaults` (`90d` for the evidence report, `30d` for the other three), `test_reports_are_tenant_scoped_and_ignore_tenant_id`,
`test_reports_hold_no_text` (`assert_no_text` with the keys of each model), `test_report_selects_no_content_columns`
(grep of the three modules' SQL), `test_failure_modes_titles_for_every_capability_with_a_quality_block`,
`test_failure_modes_for_the_owner` (`olga` 200).

`aep/tests/integration/test_console_reads_misc.py`: `test_audit_event_item_keys_exactly_fifteen`;
`test_audit_filters_subject_capability_approval`; `test_change_by_id_and_foreign_id_is_404` (another tenant's id, and a change of the caller's tenant that the caller may not see);
`test_sources_list_allows_knowledge_review`; `test_source_check_json_equals_the_command_model`;
`test_held_documents_shape_titles_only`; `test_held_documents_exclude_decided`;
`test_guard_finding_names_document_source_and_heading` (and nulls for a finding with no document);
`test_ingest_findings_still_carry_no_excerpt`; `test_source_item_has_a_title`; `test_audit_list_from_and_to_bound_occurred_at`;
`test_tenants_list_item_keys_exactly_those_of_02`; `test_service_clients_list_item_keys_exactly_those_of_02`; `test_approvals_list_item_keys_and_no_payload`;
`test_settings_get_returns_settings_and_settings_version`; `test_routing_has_intent_title_and_null_when_none_matched` (in `aep/tests/integration/test_request_routing_title.py`, with `GET /v1/requests/{id}`);
`test_dry_run_settings_ordinary_change_would_apply`; `test_dry_run_settings_security_change_would_hold`; `test_dry_run_settings_refused_change_gives_the_real_refusal`
(an operator key mixed with a tenant key; a stale `If-Match`); `test_dry_run_bindings_ordinary_would_apply`; `test_dry_run_bindings_sensitive_add_would_hold`;
`test_dry_run_bindings_refused_gives_the_real_refusal` (`last_admin`, `broad_principal`, `stale`); `test_dry_run_changes_nothing` (settings version, bindings
version, `admin_changes` and the audit trail are the same before and after, and no notice is queued); `test_dry_run_agrees_with_the_real_call` (for each of the
three cases above the real call then does what the dry run said: applied, held, or the same refusal);
`test_plane_is_tenant_for_an_operator_tenant_member_without_an_operator_permission` (in `test_me_endpoint.py`: a subject of the operator tenant bound only
tenant permissions → `plane = "tenant"`; `carol` → `operator`; `alice` → `tenant`); `test_tenant_packs_shape` (keys of each pack and capability exactly those of
02 §6; `assert_no_text` over them); `test_tenant_packs_lists_a_disabled_pack_with_enabled_false`;
`test_tenant_packs_switched_off_capability_names_who_when_and_why` (after `PUT …/capabilities/{id}` with `enabled: false`);
`test_tenant_packs_switched_on_again_has_no_switched_off`; `test_tenant_packs_suspended_capability_reads_suspended_whatever_the_switch`;
`test_tenant_packs_need_tenant_admin_or_an_operator` (`carol` 200 for `acme` and for `globex`; `grace` 200 for `globex` and `404` for
`acme`; `bob` 403; `alice` 403); `test_tenant_packs_another_tenant_is_404_for_a_tenant_administrator`;
`test_intents_are_those_of_the_packs_enabled_for_the_tenant` (`acme` and `globex` differ); `test_intent_option_keys_exactly_four`;
`test_intents_need_understanding_review` (`alice` 200, `bob` 200, `olga` 403); `test_changes_list_without_scope_is_the_callers_tenant_only`;
`test_changes_operator_scope_lists_purge_and_pack_enable_of_every_tenant_with_tenant_id`;
`test_changes_operator_scope_needs_tenants_manage_in_the_operator_tenant` (`grace` `scope.operator_only`; an operator without
`platform.tenants.manage` `permission.missing`); `test_changes_operator_scope_never_returns_change_values` (`assert_no_text` with
the keys of 02 §21.3 minus `change`); `test_changes_operator_scope_marks_the_callers_own_requests_by_requested_by`.

### Acceptance

The real-stack steps need only the seed (`sample_pack` is enabled for `acme`, the users and their bindings exist) and one
evaluation run made by `aep eval run`. States that nothing in this milestone creates on the real stack — a release with a
stored validation report, runs and baselines recorded for it, a held document, a pending operator change — are proved on
fixtures only: `test_release_review.py`, `test_release_changes.py`, `test_console_reads_misc.py` (held documents, the operator
view) and `test_me_work.py`.

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_release_changes.py tests/integration/test_me_endpoint.py \
  tests/integration/test_me_work.py tests/integration/test_request_search.py tests/integration/test_release_review.py \
  tests/integration/test_evaluation_reads.py tests/integration/test_reports_api.py tests/integration/test_console_reads_misc.py \
  tests/integration/test_insights_policy.py tests/integration/test_changes_visibility.py tests/integration/test_request_routing_title.py
make aep-policies                                                                    # opa check --strict and opa test (part A)
make aep-lint && make aep-test
make aep-up && AEP_ENV=dev uv run aep dev seed
AEP_ENV=dev uv run aep eval run --suite sample.routing --mode mock                               # creates one evaluation run (WP-7.2)
ALICE=$(make -s aep-token USER=alice); OLGA=$(make -s aep-token USER=olga); CAROL=$(make -s aep-token USER=carol)
# part A
curl -fsS localhost:8100/v1/me -H "Authorization: Bearer $ALICE" | python -m json.tool        # tenant, plane "tenant", features with understanding_review
curl -fsS localhost:8100/v1/me/work -H "Authorization: Bearer $ALICE" | python -m json.tool   # "confirmations" present, "as_of" set
# part B
curl -fsS "localhost:8100/v1/admin/reports/cost?since=30d" -H "Authorization: Bearer $OLGA"   # 200: the seed binds usecase_owner to platform.insights.read
curl -s -o /dev/null -w '%{http_code}\n' localhost:8100/v1/admin/reports/quality-evidence -H "Authorization: Bearer $OLGA"   # 403: audit.read is needed
curl -fsS localhost:8100/v1/admin/reports/quality-evidence -H "Authorization: Bearer $CAROL" | python -m json.tool            # 200
curl -s -o /dev/null -w '%{http_code}\n' localhost:8100/v1/admin/requests -H "Authorization: Bearer $CAROL"   # 422: from and to are required
# part C
curl -fsS "localhost:8100/v1/admin/evaluations/runs?suite=sample.routing" -H "Authorization: Bearer $CAROL" | python -m json.tool   # the run made above
curl -fsS localhost:8100/v1/admin/tenants/acme/packs -H "Authorization: Bearer $CAROL" | python -m json.tool   # sample_pack, each capability's switch
curl -fsS -X PATCH "localhost:8100/v1/admin/tenants/acme/settings?dry_run=true" -H "Authorization: Bearer $CAROL" -H "If-Match: 1" -H 'Content-Type: application/json' -d '{"guards":{"review_enabled":true}}'   # {"would":"hold","summary":…}; nothing changes
curl -fsS localhost:8100/v1/admin/understanding/intents -H "Authorization: Bearer $ALICE" | python -m json.tool   # intent_id, title, description, pack_id of sample_pack
curl -fsS "localhost:8100/v1/admin/changes?scope=operator" -H "Authorization: Bearer $CAROL"   # an empty list: no purge or pack enabling is pending (the tests create them)
```

### Out of scope

The baseline `POST` and the rule on the release transition, the two exports, the recent-sign-in table and the notices (WP-11.2); the console
itself (WP-11.3 and after); changing what a report holds; writing the evidence or the verdict rule (WP-7.9, WP-7.10);
a list of conversations or of a person's requests.

### Pitfalls

- A count made by a different query from the list shows what the list would not. Call the list's own function with
  `count_only`; do not write a second `select count(*)` for a queue.
- `ApprovalService.get` and `ReviewService.open` are the only functions that write first-read marks. A queue that calls
  either "to get the age" silently marks everything read and defeats the control (06 §8.1).
- `count` stops at 200 by asking for 201 rows; do not count everything and cap afterwards on a large queue.
- `runs` and `containment` come from one table: filter `platform.containment` out of the first and into the second.
- The reports are tenant-scoped through the session, not through `?tenant_id=`. A test with an operator token and
  `?tenant_id=` must return the operator tenant's own (empty) report.
- `heading_path` is not stored on the finding. Do not add a column (no migration in M11); join the chunk.
- A search that names `subject_id` is audited in the same transaction as the read; write the event first so that a
  failed audit write returns no list.
- A change list that returns every change of the tenant tells a person that a change exists which they could not decide. The
  visibility rule is a filter in `ChangeService`, applied to `list`, `get` and the work queue alike; do not put it in the router only.
- Response models are `extra="forbid"` and list their fields; the no-text test compares keys, so adding a field is a
  decision a reviewer sees.

---

## WP-11.2 — Decisions under a sign-in, and notices

**Goal.** Make what a person decides an endpoint under their own sign-in: approve a baseline, with a second signed-in person
needed to approve the release that names it; take the reviewer's own judged items and the audit trail out of the platform; say in
one table and one test which calls need a recent sign-in; and tell the people who must act about a held change, a held document
and the answers waiting for review — operators through two gauges and an alert. The policy and the permission for the owner's
reads were built in WP-11.1. Scenarios S88–S90 are entered here.
**Size.** M, two parts · **Use the stronger model.** · **Depends on.** WP-11.1
**Read first.** 02 §6 (the rule above the table), §12.3, §13.6, §16.2, §17.3, §21.1, §21.3; 03 §8
(`notifications`), §11 (`evaluation_runs`); 04 §4.3, §4.7, §9.6, §12; 06 §6.4, §8, §8.4; 05 §2.4 (schedules);
WP-1.5 (`require_recent_sign_in`, `ChangeService`), WP-5.7 (`Notification`, the sender), WP-6.10 (`screening`), WP-7.2
(`approve-baseline`), WP-7.9 (`iter_export`, S88), WP-8.1 (the lifecycle check in `registry/lifecycle.py`, `baselines_to_name`, the
trust tier), WP-11.1 (the policy, `ReleaseReview`, `caller_approved_a_baseline`). [Deep dive 09](../deep-dives/09-one-console.md) §3.5,
§3.7, §3.9; [ADR-026](../decisions/ADR-026-one-console.md).

**Parts.** Two parts; a part merges when its own tests pass.

- **Part A** — baseline approval and the rule on the release transition (`approve_baseline`, the endpoint, the command as the
  second caller, the refusal on `security_review → approved`); the reviewer's own export and the audit export; `AepRouter`, the
  declarations and the recent-sign-in table; the 04 §4.3 changes for `quality.export` and `evaluations.approve_baseline`;
  the `SCENARIOS` rows S88–S90. Tests: `test_recent_sign_in_table.py`, `test_recent_sign_in_behaviour.py`,
  `test_baseline_endpoint.py`, `test_release_approval_rule.py`, `test_exports_api.py`, `test_insights_access.py` (S89),
  `test_baseline_self_approval.py` (S90), the `authz_test.rego` cases listed below. Acceptance: the pytest and policy commands, the
  `olga` steps and the baseline step.
- **Part B** — notices (`NoticeSink`, `NoticeService`, `principals_bound_to`, the calls from `ChangeService` and ingestion,
  `review_digest`), `registry_waiting_check`, the two gauges and the alert rule. Tests: `test_notices.py`,
  `test_registry_waiting_check.py`, `test_alert_rules.py`. Acceptance: the held-change step and the `registry_waiting_check` step.

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/api/deps.py` | WP-1.5's `require_recent_sign_in` stays, **with the refusal WP-8.5 adds to it: a person's token whose `azp` is `aepctl` is never a recent sign-in** (`AepRouter`'s dependency is that same function, so WP-8.5's `test_a_fresh_aepctl_token_is_still_not_a_recent_sign_in` must stay green). Add `AepRouter(APIRouter)`: its `get/post/put/patch/delete` take `recent_sign_in: bool \| tuple[str, str] = False` and `recent_sign_in_exempt: str \| None = None`. `True` adds `Depends(require_recent_sign_in)` and passes `openapi_extra={"x-aep-recent-sign-in": True}` to the route; `("include", "content")` adds a dependency that applies it only when that query parameter has that value and passes `{"x-aep-recent-sign-in": "when:include=content"}`; an exempt route passes `{"x-aep-recent-sign-in-exempt": <reason>}`. The marker is kept in `openapi_extra` because FastAPI copies it when `include_router` re-creates a route, while an attribute set on the route object is lost there. `recent_sign_in_of(route) -> str \| bool \| None` reads `route.openapi_extra`, and the walking test reads it from `app.routes` |
| `aep/src/aep/api/routers/admin.py`, `admin_outcomes.py`, `guards.py`, `quality.py`, `operations.py`, `reports.py`, `aep/src/aep/knowledge/api.py`, `aep/src/aep/api/routers/registry.py` | Every router that has a route under `/v1/admin` or the release transition is built with `AepRouter`. The explicit `Depends(require_recent_sign_in)` WP-1.5 put on each write route is **removed** and replaced by `recent_sign_in=True`. The four exceptions carry `recent_sign_in_exempt="records a reviewer's own judgement"` or `="asks a question"`: `POST …/quality/reviews/{review_id}/verdict`, `POST …/understanding/reviews/{review_id}/label`, `POST …/guard-findings/{id}/verdict`, `POST /v1/admin/access/explain`. `POST /v1/registry/releases/{release_id}/transitions` gets `True`; `GET …/requests/{request_id}/record` gets `("include", "content")` — the one read; the two exports declare nothing (04 §4.7) |
| `aep/src/aep/evaluation/baseline.py` | `approve_baseline(run_id, *, approved_by: str, reason: str, actor: ActorChain, check_submitter: Callable[[Release \| None], None]) -> BaselineResult` — the one function behind both callers: gates must have passed (`409 conflict.state` otherwise), computes `baseline_counts` with `compare` against the baseline it replaces, sets the three `baseline_*` columns, and audits `evaluation.baseline_approved` under `_platform` through `emit_platform` (run, pack, suites, `approved_by`, reason, the two counts). WP-7.2 built this module and the function; this work package adds the `check_submitter` argument (the command passes its check of the typed name, the route its check of the caller's subject id) and the route as the second caller |
| `aep/src/aep/registry/lifecycle.py` | The lifecycle check of WP-8.1 gains one clause on `security_review → approved`: refuse with `403 policy.denied`, reason `baseline.self_approval`, when `caller_approved_a_baseline(release_id, caller.subject_id)` (WP-11.1; the baselines are those of `baselines_to_name(release_id)`). Nothing is written on a refusal |
| `aep/src/aep/cli.py` | `aep eval approve-baseline` calls `approve_baseline(..., approved_by=f"cli:{actor}", check_submitter=name_check)` where `name_check` refuses when `--actor` equals the release's `submitted_by` (unchanged behaviour) |
| `aep/src/aep/api/routers/operations.py` | **`POST /v1/admin/evaluations/runs/{run_id}/baseline`**, body `BaselineBody(reason: str)` (10–500 characters, redacted before storing). Action `evaluations.approve_baseline`, *operator* · `platform.registry.review`, `recent_sign_in=True`. The policy resource is the run with `owner_id` = the `submitted_by` of its release (null when `release_id` is null) |
| `aep/policies/platform/authz.rego`, `authz_test.rego`, `aep/src/aep/policies/static.py` | The changes of 04 §4.3 for `quality.export` and `evaluations.approve_baseline` (below); everything else of 04 §4.3 — `me.work`, `requests.search`, `reports.read`, `evaluations.read`, `models.read`, the wider `quality.read` and `usage.read`, the permission `platform.insights.read` and its seed binding — was built in WP-11.1. The static decision point mirrors them and the parity test (WP-3.1) stays green |
| `aep/src/aep/quality/export.py` | WP-7.9's `iter_export(tenant_id, pack_id, reviewer, since) -> Iterator[ExportLine]` (`ExportLine = {kind: "case" \| "judge_label", suite_type, line}`) is called as defined and `export_reviews` stays. This work package adds one keyword-only parameter with a default, `judged_by_reviewer_only: bool = False`: when true, only the items the reviewer has given a verdict on and is still eligible for (the four tests of 02 §5.11) are produced. The command leaves it `False`; the endpoint passes `True`. Nothing is renamed or replaced |
| `aep/src/aep/observability/audit.py` | `count_events(conn, tenant_id, filters) -> (count, max_seq)` and `stream_events(tenant_id, filters, max_seq, batch=1000) -> AsyncIterator[AuditEventView]` — keyset on `seq`, `seq <= max_seq` |
| `aep/src/aep/api/streaming.py` | `ndjson_response(lines, filename) -> StreamingResponse` (`lines` an iterable or an async iterable) — `Content-Type: application/x-ndjson`, `Cache-Control: no-store`, `Content-Disposition: attachment`; one `json.dumps(line, separators=(",", ":"))` plus `\n` per item |
| `aep/src/aep/api/routers/quality.py`, `admin.py` | **`GET /v1/admin/quality/export?pack=&since=`** (action `quality.export`, `platform.quality.review`; `pack` is required) and **`GET /v1/admin/audit-events/export?from=&to=&event_type=`** (action `audit.read`, `platform.audit.read`; `from`/`to` required, at most 31 days). Neither declares a recent sign-in: the same data can be paged through the lists, so a rule on the export alone would be for show (04 §4.7); each export is one audit event |
| `aep/src/aep/common/ports.py` | `NoticeSink` protocol: `queue(conn, tenant_id, kind, *, ref, title, count, requested_by) -> bool`; `NullNoticeSink` (queues nothing) until the container binds the real one. `ChangeService` and ingestion take a `NoticeSink` argument that defaults to `NullNoticeSink()`, so the tests of WP-1.5 and WP-6.10 need no change |
| `aep/src/aep/policies/bindings.py` | `principals_bound_to(conn, tenant_id, permission) -> list[str]` — see notes |
| `aep/src/aep/approvals/notices.py` | `NoticeService` implements `NoticeSink` for `change.waiting`, `screening.waiting`, `review.digest`: builds the `Notification` (02 §13.6), inserts the `runtime.notifications` row (`approval_id` null, `ref` set, `body` the model) in the caller's connection |
| `aep/src/aep/policies/changes.py` | `ChangeService.__init__` takes a `NoticeSink` (default `NullNoticeSink()`); `submit` calls `queue(... "change.waiting" ...)` in the held branch, same transaction |
| `aep/src/aep/knowledge/screening.py`, `aep/src/aep/knowledge/ingest.py` | `note_held(conn, tenant_id, source_id, document_id)` called by ingestion where a document is quarantined for `hidden_text` or a chunk is marked `suspected_injection`; applies the 24-hour rule and calls `NoticeSink.queue(... "screening.waiting" ...)` |
| `aep/src/aep/worker/jobs/review_digest.py` | Job `review_digest` |
| `aep/src/aep/worker/jobs/registry_waiting.py` | Job `registry_waiting_check` |
| `aep/src/aep/worker/scheduler.py`, `aep/src/aep/storage/session.py` (where `ALLOWED_OPS_JOBS` lives, WP-0.3) | Both jobs added to `JOBS` and `ALLOWED_OPS_JOBS` |
| `aep/src/aep/observability/metrics.py` | `aep_registry_releases_waiting{status}`, `aep_registry_release_oldest_waiting_seconds{status}` (02 §17.3) |
| `aep/src/aep/runtime/container.py` | Binds `NoticeService` as the `NoticeSink` of `ChangeService` and of ingestion |
| `deploy/alerts/alerts.yaml` | Rule `ReleaseWaitingForReview`: `aep_registry_release_oldest_waiting_seconds{status="security_review"} > 172800`, `for: 10m`, `receiver: owner`, ticket |
| `aep/tests/support/scenarios.py` | `SCENARIOS` rows S88–S90 (below). S86 and S87 are entered by WP-11.3, which builds their tests |

### Specification notes

- **The declaration and the table.** A route declares `recent_sign_in` only when 04 §4.7 says so. Rule 1 is every route
  whose path starts `/v1/admin` and whose method is not `GET`; rule 2 is the release transition; rule 3 is the one read
  (`GET …/requests/{request_id}/record?include=content`). The two exports are not on the table. Deciding an approval is not in the table: it keeps `approvals.decision_max_auth_age_seconds` inside
  `ApprovalService.decide` and carries no declaration. A service subject passes the dependency (WP-1.5). The
  `401 auth.step_up_required` challenge is WP-1.5's.
- **The walking test** `aep/tests/unit/test_recent_sign_in_table.py::test_every_route_matches_the_table`: builds the app,
  iterates `app.routes`, and for each `(method, path)` computes `expected` from a literal table written out in the test
  (three entries: `("*non-GET*", "^/v1/admin/")`, the transition, the one read) minus the four exempt routes. It reads each marker from `route.openapi_extra` of `app.routes` after `include_router`; `test_marker_survives_include_router` builds one included router to prove the marker is still there. It fails
  when an expected route has no declaration, when a route has a declaration that is not expected, when a route under
  `/v1/admin` that is not `GET` is neither declared nor exempt, and when an exempt route is not one of the four.
  `test_exempt_routes_are_exactly_the_four` lists them.
- **Baseline.** `approved_by` is `sub:<subject id>` from the endpoint. Self-approval is refused twice: the Rego rule
  below (`baseline.self_approval`, whenever `input.resource.owner_id == input.subject.id`) and, in the route before it
  calls `approve_baseline`, the same comparison of `release.submitted_by` with the caller's `subject_id`, so the
  refusal holds on the static decision point too. Nothing is written on a refusal. A run with no `release_id` has
  no submitter and is not refused for that; nor is a run of a release submitted by a pipeline's service identity, which has no person to compare. The audit actor is the caller as a subject (`ActorChain` of the token),
  not a name. The response is `200 { run_id, baseline_approved_at, baseline_approved_by, counts }`.
- **The release transition.** `security_review → approved` is refused with `403 policy.denied`, reason `baseline.self_approval`, when
  the reviewer approved through the interface (`approved_by == "sub:<their subject id>"`) any baseline the release must name
  (`baselines_to_name(release_id)`, 08 §9): whoever accepted a changed baseline is not the one who signs the release off. The clause is
  added to the lifecycle check of WP-8.1 (`registry/lifecycle.py`), so the Rego is not involved and the refusal holds on both decision
  points. A baseline approved by the command (`cli:<name>`) has no identity to compare and never refuses. `ReleaseReview.cannot_review`
  (WP-11.1) is computed with the same helper, so the page shows the reason before the call. Nothing changes on a refusal.
- **Exports.** Both handlers do their reading and their audit **before** returning the response, so a failed audit
  write is an error and no byte of data was sent. Neither needs a recent sign-in (04 §4.7). `audit.exported`: `count_events` first, then
  the event (details: `from`, `to`, `event_type` or null, `count`, no text) in its own committed transaction, then the stream of
  exactly `count` lines bounded by `max_seq`. `quality.exported`: the caller's own export is the items they have given a verdict on
  and are still eligible for. The handler calls `iter_export(tenant_id, pack_id, caller_as_reviewer, since, judged_by_reviewer_only=True)`
  once to count, writes the event with `actor` = the caller, `reviewer` = the caller, pack and `item_count`, then calls it again and
  streams at most `item_count` lines; other reviewers' items are the operator's command's. The command keeps its own actor and reason.
  A client that disconnects mid-stream leaves the event written; that is intended.
- **Rego (04 §4.3).** In `platform_permission` add `quality.export` and `evaluations.approve_baseline` as 04 §4.3 lists them;
  `operator_actions` gains `evaluations.approve_baseline`; `quality.export` is a tenant action in `admin_actions`. The rest of 04 §4.3
  is WP-11.1's. New:

  ```rego
  deny contains "baseline.self_approval" if {
      input.action.name == "evaluations.approve_baseline"
      input.resource.owner_id != null
      input.resource.owner_id == input.subject.id
  }
  ```

  Add `baseline.self_approval` to the reason-code list of 02 §12.3 in the same change. `me.work` has no rule. Run `opa check --strict` and `opa test`.
- **`principals_bound_to(conn, tenant_id, permission)`.** The distinct `principal` of the rows of
  `control.role_bindings` of the tenant with `status = 'active'` whose `permission` equals `permission` or is a wildcard
  that covers it (02 §21.1: `platform.*`, `platform.knowledge.*`, `*`), sorted. It reads the table, not a cache, so a
  binding removed a minute ago is not told.
- **`change.waiting`.** Queued by `ChangeService.submit` for every held change that a tenant's permission can confirm, with `ref =
  change_id`, `title = the change's kind` (`role_bindings`, `settings`, `pack_enable`), `audience = "confirmers"`, `requested_by` = the
  requester's username (else subject id), `link = link_base + "/changes/" + change_id`, `principals = principals_bound_to(...,
  <the change's tenant>, kind.permission)` without the entry `user:<requester subject id>`. An operator's `pack_enable` is included: it is
  queued to the principals bound to `platform.access.admin` in the target tenant. Only `tenant_purge`, which no tenant permission confirms,
  queues nothing (operators find it under `GET /v1/admin/changes?scope=operator`), and nothing is queued when the list is empty; the existing
  alert on `aep_admin_changes_oldest_pending_seconds` covers both.
- **`screening.waiting`.** `note_held` counts the source's held documents (the `held_documents` function of WP-11.1,
  `count_only`) and skips when a `screening.waiting` row for the same `ref = source_id` was created in the last 24 hours
  **and** the source still has an undecided held document other than this one; else it queues with `count` = that count,
  `title` = the source manifest's title (registry snapshot) or its id, `audience = "reviewers"`,
  `link = link_base + "/review/documents"`, `principals = principals_bound_to(..., "platform.knowledge.review")`.
- **`review_digest`.** Registered at an interval of 900 s; the first statement returns unless `now >= 07:00 UTC` and
  no `review.digest` row exists for the tenant since 07:00 UTC today (a catch-up after an outage is intended; there is
  never a second digest in one day). For each tenant (listed through `ops_session("review_digest")`) with
  `quality.review_enabled` and `n > 0` open, unexpired items (`ReviewService.count_open(tenant_id)`, added to
  `aep/src/aep/quality/service.py`, a count over `answer_reviews` with no eligibility test — the digest says only how
  many) it queues `title = "Answers to review"`, `count = n`, `audience = "reviewers"`, `link = link_base +
  "/review/answers"`, `principals = principals_bound_to(..., "platform.quality.review")`.
- **No text.** A notice holds a title, a count, ids and a link. `title` is a kind name, a source title or the fixed
  words above; never a change's values, a document's text or a request's. `summary` is `null` for the three new kinds.
- **`registry_waiting_check`.** Every 3600 s: for each of `security_review` and `approved`, count the releases in that
  status and set `aep_registry_releases_waiting{status}`; set `aep_registry_release_oldest_waiting_seconds{status}` to the
  age of the oldest (the newest transition to that status of each release, `item_kind is null`), `0` when none. Both
  statuses are always set. Lists releases through `ops_session("registry_waiting_check")`.
- **S88** is built in WP-7.9 (`test_s88_a_reviewer_judges_before_being_told`, `aep/tests/security/test_quality_access.py`);
  this work package adds only its `SCENARIOS` row, worded: "A reviewer lists the queue and opens an item they have not judged:
  `stratum`, `reasons` and `signals` are withheld; after the reviewer's verdict they are still withheld; `?reveal=true` returns them and
  a replacement of the verdict is then `409`." It does not touch the rule. S89 and S90 are new here.

### Tests

`aep/tests/unit/test_recent_sign_in_table.py`: `test_recent_sign_in_marker_is_exported` (moved here from WP-8.4, which cannot see a marker this work package builds: a route on the list of 02 §6 carries `x-aep-recent-sign-in` in the committed description, the description is regenerated in this pull request, and WP-8.4's route-rules snapshot gains the mark); `test_every_route_matches_the_table`; `test_a_command_line_token_fails_on_every_declared_route` (02 §6, "The command line": with a fresh `aepctl` token each declared route answers `403 client.cannot_decide` when it is not a `GET`, `401 auth.step_up_required` when it is); `test_exempt_routes_are_exactly_the_four`;
`test_conditional_declaration_applies_only_with_include_content`; `test_a_new_admin_write_without_a_declaration_fails`
(adds a throw-away route to a copy of the app and expects the walking test's function to fail); `test_marker_survives_include_router`.

`aep/tests/integration/test_recent_sign_in_behaviour.py`: for one route of each rule: an old token (`auth_time` 3 600 s
ago) → `401 auth.step_up_required` with `WWW-Authenticate` holding `max_age`; no `auth_time` → 401; a fresh token →
not 401; a service token → not 401 (policy decides); `test_review_verdict_needs_no_recent_sign_in`;
`test_record_without_content_needs_no_recent_sign_in`; `test_record_with_content_needs_it`; `test_exports_need_no_recent_sign_in` (an old token on both exports is not a `401`); `test_each_export_is_one_audit_event`.

`aep/tests/integration/test_baseline_endpoint.py`:

| Case | Asserts |
|---|---|
| `test_approve_sets_the_three_columns_with_a_sub_prefix` | `baseline_approved_by == "sub:<subject id>"`, `baseline_approved_at`, `baseline_counts` set |
| `test_audit_actor_is_the_caller` | `evaluation.baseline_approved` under `_platform`, actor is the subject, details hold `approved_by`, no text |
| `test_cli_records_cli_prefix` | `aep eval approve-baseline … --actor dev` → `cli:dev`; same function (`approve_baseline` patched with a spy sees both calls) |
| `test_run_whose_gates_failed_is_409` | `409 conflict.state`, nothing written |
| `test_submitter_is_refused` | `403 policy.denied`, reason `baseline.self_approval`, row unchanged, no audit event |
| `test_run_without_a_release_is_not_refused_for_self_approval` | |
| `test_run_of_a_release_submitted_by_a_service_identity_is_not_refused` | No person to compare: `200` |
| `test_reason_length_10_to_500` | 9 and 501 → `422` |
| `test_needs_registry_review_and_the_operator_tenant` | A tenant admin: `403 scope.operator_only`; an operator without `platform.registry.review`: `permission.missing` |
| `test_needs_a_recent_sign_in` | Old token → 401 step-up |

`aep/tests/integration/test_release_approval_rule.py`: `test_a_reviewer_who_approved_a_baseline_the_release_names_cannot_approve_it`
(`403 policy.denied`, reason `baseline.self_approval`, status still `security_review`); `test_another_reviewer_can_approve_it`;
`test_a_baseline_approved_by_the_command_does_not_refuse`; `test_a_baseline_the_release_does_not_name_does_not_refuse`;
`test_cannot_review_in_the_release_review_equals_the_refusal` (for each caller, `cannot_review == "approved_a_baseline"` exactly when the
transition is refused); `test_static_and_opa_decisions_agree`.

`aep/tests/integration/test_exports_api.py`: `test_audit_export_is_ndjson_in_seq_order`; `test_audit_export_line_count_equals_the_audited_count`;
`test_audit_event_is_written_before_the_first_byte` (the stream's first chunk is awaited while a spy on the emitter
asserts the event is already committed); `test_audit_export_range_over_31_days_is_422`; `test_audit_export_needs_audit_read`;
`test_audit_export_other_tenant_events_absent`; `test_quality_export_only_items_the_caller_has_judged_and_is_still_eligible_for`;
`test_quality_export_lines_equal_the_command_files_for_the_judged_items` (same lines as `aep quality export` for the same reviewer, limited to the items they judged);
`test_quality_exported_event_has_caller_as_actor_and_reviewer`; `test_quality_export_needs_pack`; `test_failed_audit_write_sends_no_data`.

`aep/tests/security/test_insights_access.py` — **S89**:

| Case | Asserts |
|---|---|
| `test_s89_owner_reads_figures_and_nothing_else` | `olga`: `GET /v1/admin/quality/summary` 200; `GET /v1/admin/reports/cost` 200; `GET /v1/admin/reports/quality-evidence` 403; `GET /v1/admin/quality/reviews` 403; `GET /v1/admin/requests/{id}/record` 403 |
| `test_every_action_for_olga` | Table of every policy action × allow/deny for a subject holding only `platform.insights.read` |

`aep/tests/security/test_baseline_self_approval.py` — **S90**: `test_s90_submitter_cannot_approve_a_baseline_for_their_own_release`
(also asserts `select baseline_approved_at` unchanged); `test_s90_static_and_opa_decisions_agree`.

`aep/policies/platform/authz_test.rego` adds, each allowed and denied (the cases for the actions of WP-11.1 are in that work package):
`test_quality_export_allowed_with_review_denied_without`, `test_approve_baseline_allowed_for_operator_with_review`,
`test_approve_baseline_denied_for_the_submitter`, `test_approve_baseline_denied_outside_the_operator_tenant`,
`test_approve_baseline_denied_without_registry_review`.

`aep/tests/integration/test_notices.py`:

| Case | Asserts |
|---|---|
| `test_principals_bound_to_reads_bindings_in_force` | Active rows only; wildcards cover; suppressed and removed rows absent |
| `test_change_waiting_queued_in_the_same_transaction` | A held settings change by `carol` queues one `change.waiting` with `ref = change_id`; a rolled-back submission queues none |
| `test_change_waiting_never_to_the_requester_alone` | The requester's `user:` principal is removed; an empty list queues nothing |
| `test_operator_pack_enable_queues_to_the_tenants_access_admins` | An operator's `pack_enable` for `acme` queues one `change.waiting` to the principals bound to `platform.access.admin` in `acme` |
| `test_tenant_purge_queues_nothing` | A `tenant_purge` queues no notice |
| `test_change_waiting_link_and_title` | Link ends `/changes/<id>`; `title` is the kind |
| `test_screening_waiting_on_a_held_document` | Ingesting `quarantine/hidden-text.md` queues one notice with `count` 1 |
| `test_screening_waiting_twenty_four_hour_rule` | A second held document within 24 h while the first is undecided queues none; after the first is decided it queues; after 24 h it queues |
| `test_review_digest_for_tenants_with_open_items_and_review_on` | `acme` (on, 3 open) gets one; a tenant with review off or 0 open gets none |
| `test_review_digest_once_a_day_and_not_before_0700` | At 06:59 nothing; at 07:00 one; at 07:15 none more; next day one |
| `test_digest_principals_are_quality_review_holders` | |
| `test_notice_holds_no_text` | Built from records with sentinel text in the change values, the document, the request: the serialised notice contains none of them; `summary` is null |
| `test_sender_delivers_the_new_kinds_with_a_null_approval_id` | The `notification_sender` (WP-5.7) signs and posts a `change.waiting` row; audit `notification.failed` after six attempts names the kind and the approval id or `ref` |
| `test_approval_kinds_unchanged` | The five approval kinds still carry `approval_id` and the `/approvals/` link |

`aep/tests/integration/test_registry_waiting_check.py`: `test_gauges_count_and_age_per_status`;
`test_gauges_are_zero_when_nothing_waits_and_both_statuses_always_set`; `test_age_counts_from_the_transition_into_the_status`;
`test_job_uses_ops_session_name`. `aep/tests/unit/test_alert_rules.py` (WP-7.4's `check_rules`) passes with the new rule:
`test_release_waiting_rule_has_owner_receiver_and_48h_threshold`.

### Acceptance

The real-stack steps use the seeded users and `sample_pack`. States that no command of this milestone creates on the real stack — a
release whose submitter is the caller, a baseline approved for a release, a held document, a held change confirmed by a second
person, a digest, a gauge above zero — are proved on fixtures only: `test_release_approval_rule.py`, `test_baseline_self_approval.py`,
`test_exports_api.py`, `test_notices.py` and `test_registry_waiting_check.py`. No notice can be read through the interface, and the
sender needs a webhook, so the held-change step checks the change, not the notice.

```bash
cd aep && uv run pytest -m "unit or integration or security" tests/unit/test_recent_sign_in_table.py \
  tests/integration/test_recent_sign_in_behaviour.py tests/integration/test_baseline_endpoint.py \
  tests/integration/test_release_approval_rule.py tests/integration/test_exports_api.py tests/integration/test_notices.py \
  tests/integration/test_registry_waiting_check.py tests/security/test_insights_access.py tests/security/test_baseline_self_approval.py
make aep-policies                      # opa check --strict and opa test: every test above passes
make aep-lint && make aep-test
make aep-up && AEP_ENV=dev uv run aep dev seed
OLGA=$(make -s aep-token USER=olga); CAROL=$(make -s aep-token USER=carol)
# part A
curl -s -o /dev/null -w '%{http_code}\n' localhost:8100/v1/admin/quality/summary -H "Authorization: Bearer $OLGA"   # 200
curl -s -o /dev/null -w '%{http_code}\n' localhost:8100/v1/admin/quality/reviews -H "Authorization: Bearer $OLGA"   # 403
AEP_ENV=dev uv run aep eval run --suite sample.routing --mode mock                      # a run with no release (WP-7.2); note its run id
curl -fsS -X POST localhost:8100/v1/admin/evaluations/runs/<run id>/baseline -H "Authorization: Bearer $CAROL" \
  -H 'Content-Type: application/json' -d '{"reason":"first baseline of the mock routing suite"}'   # 200 with a fresh token; baseline_approved_by is "sub:…"
# part B
AEP_ENV=dev uv run aep jobs run registry_waiting_check                                  # "registry_waiting_check: ok"
curl -fsS -X PATCH "localhost:8100/v1/admin/tenants/acme/settings" -H "Authorization: Bearer $CAROL" -H "If-Match: 1" \
  -H 'Content-Type: application/json' -d '{"guards":{"review_enabled":true}}'   # 202: held; GET /v1/admin/changes lists it for carol
```

### Out of scope

The console's use of any of this (WP-11.3 onwards); the answer-review withholding rule (WP-7.9); a delivery channel other
than the webhook; per-person notice preferences; notices to operators beyond the two gauges and the alert; editing the
realm.

### Pitfalls

- The walking test must hold its table as literals. Deriving the expectation from the declarations makes it agree with
  itself and prove nothing.
- Remove WP-1.5's explicit dependency when you add the declaration; two dependencies are harmless but the old one
  stays after the next edit and the table drifts from the routes.
- `GET` is not always safe here: one read (a record with its content) needs a recent sign-in. A `StreamingResponse` runs its generator
  after the dependencies, so each export's audit write must happen before the response object is returned.
- Do not mark a route by setting an attribute on the route object: `include_router` re-creates the route and drops it. Use `openapi_extra`,
  and read it from `app.routes` after the routers are included.
- The rule on the release transition belongs in the lifecycle check, not in the Rego: the Rego knows the run's owner, not the reviewer's
  other baselines, and the static decision point would be permissive.
- The audit event of an export is written before the first byte and stands if the client leaves; do not move it to
  the end of the stream "to count what was sent".
- Taking the self-approval check only from the Rego leaves the static decision point (used in unit tests) permissive;
  the parity test fails when the two disagree.
- `principals_bound_to` must not read the 60-second binding cache, and must not return a principal for a `suppressed`
  row. A notice to someone who lost the permission is a leak of the existence of a held change.
- `link_base` may be unset; then `link` is `null` and the notice is still queued.
- A notice carries no `change` values even though the row for the change is in the same transaction and is easy to read.

---

## WP-11.3 — The console's server and shell

**Goal.** Build the console's own backend and the skeleton of its web application: sign-in and sign-out, a server-held
session, a proxy that adds the person's token, the checks and headers that keep a browser from misusing it, the
renderer for text the platform did not write, the navigation, *My work*, the accessibility harness, the compose service.
Scenarios S86 and S87, entered in `SCENARIOS` here.
**Size.** L, two parts · **Use the stronger model.** · **Depends on.** WP-11.1
**Read first.** 02 §5.8, §5.10, §6; 04 §2.1 (the client `aep-console`), §2.4 (development users), §4.7, §9.9 (the console); 07 §2, §4
(`console-*` targets); 05 §1 (`console/` outside the `aep` package); [deep dive 09](../deep-dives/09-one-console.md) §3–§5;
[ADR-026](../decisions/ADR-026-one-console.md); WP-0.2 (the realm file, `aep-console` client);
RFC 9700 (OAuth security), OpenID Connect Core §3.1 and Back-Channel Logout 1.0, the IETF draft "OAuth 2.0 for
Browser-Based Applications" §6.1 (backend for frontend). Check the library versions you pin against their changelogs.

**Parts.** Two parts; a part merges when its own tests pass.

- **Part A** — the server and the fakes: everything under `console/server/` (settings, sessions, OIDC, the auth routes, the proxy, the
  checks, the headers, static files, links, metrics, the internal app), `FakeIdP`, `FakeApi`, `dev_users.json`, the compose services
  `console-valkey` and `aep-console`, `deploy/console/links.yaml`, the alert rule, the scenario row S86. Tests: every file of
  `console/server/tests/` listed below (`test_s86_…` in `test_csrf_origin.py` included). Acceptance: the `console/server` command, the
  `curl` steps and the metrics step.
- **Part B** — the web shell: everything under `console/web/` (the router and the per-area stub files, the API client, session, `useMe`,
  the renderer, `Refusal`, `Share`, *My work*, the messages, the accessibility harness, `e2e_stack`, `/__render`), the scenario row S87.
  Tests: every Vitest file and Playwright spec listed below (`test_s87_…`, `session.spec.ts` and `guard.spec.ts` included). Acceptance: the
  `console/web` commands, the `make aep-clients-check` step, and the browser steps.

### Deliverables

Server, `console/server/` (package `aep_console` under `src/`; Starlette, `uvicorn`, `httpx`, `PyJWT[crypto]`, `redis`, `cryptography`,
`pyyaml`, `prometheus-client`; dev: `pytest`, `pytest-asyncio`, `fakeredis`, `mypy`, `ruff`, `import-linter`).

| File | Content |
|---|---|
| `console/server/pyproject.toml`, `.importlinter` | Own project, Python 3.12, `mypy --strict`. A `forbidden` contract `aep_console` → `aep`; `test_aep_console_does_not_import_or_depend_on_aep` reads `pyproject.toml` too |
| `src/aep_console/settings.py` | `ConsoleSettings` from the environment: the `AEP_CONSOLE_*` settings and `APP_ENV` of 07 §2.5 (twelve, with `AEP_CONSOLE_INTERNAL_PORT`, default 9100) with defaults and ranges; `AEP_CONSOLE_VALKEY_URL` defaults to `redis://console-valkey:6379/0`; `cookie_names() -> (session, login, secure)`. Refuses to start: an `http://` public URL outside `dev`/`test`; no client secret; no session key (or not 32 base64 bytes) outside `dev`/`test`; values outside range. In `dev`/`test` a missing key is generated at start |
| `src/aep_console/clock.py` | `Clock` protocol and `SystemClock`; tests inject a fixed one |
| `src/aep_console/session.py` | `SessionStore(valkey, key, clock, idle_s, max_s)`: `create`, `get_and_touch(id, *, background=False)` (a background call reads the session and never extends it), `replace_tokens`, `delete`, `delete_by_sid`, `delete_by_sub`, `refresh_lock`. `Session` dataclass; tokens encrypted with AES-256-GCM (`cryptography`), the 12-byte nonce prepended, the key id as associated data |
| `src/aep_console/oidc.py` | Discovery (cached 1 h), `authorization_url`, `exchange_code`, `refresh`, `verify_id_token`, `verify_logout_token`, JWKS fetch (cached 10 min, one refetch on unknown `kid`), `end_session_url`. RS256 only |
| `src/aep_console/routes_auth.py` | `/auth/login`, `/auth/callback`, `/auth/step-up`, `/auth/logout`, `/auth/backchannel-logout`, `/auth/session` |
| `src/aep_console/return_to.py` | `safe_return_to(value) -> str` |
| `src/aep_console/proxy.py` | `ANY /api/v1/{path:path}`: path guard, token refresh, forwarding, streaming |
| `src/aep_console/checks.py` | `require_session`, `require_csrf_and_origin` (used by every route that is not `GET`/`HEAD`/`OPTIONS`, except the two exempt) |
| `src/aep_console/headers.py` | `SecurityHeaders` — a pure ASGI middleware, the outermost layer, so it covers errors and static files |
| `src/aep_console/links.py`, `src/aep_console/routes_config.py` | `load_links(path) -> list[Link]` (validation), `visible_links(links, me)`; `GET /console/config` |
| `src/aep_console/metrics.py`, `src/aep_console/routes_misc.py` | The five metrics; `POST /csp-report` on the public app; `GET /healthz` and `GET /metrics` on the internal app |
| `src/aep_console/static.py` | The built application: the file rule, the index fallback and the cache rules (notes) |
| `src/aep_console/app.py`, `main.py` | `build_app(settings, *, valkey=None, http_transport=None, web_dir=Path("/srv/aep-console/web"), clock=None) -> ASGIApp` (the injection points the tests use); `build_internal_app(settings, metrics) -> ASGIApp` serves `/healthz` and `/metrics` only; `main.py` builds both from the environment (`python -m aep_console.main` starts the public app on 3100 and the internal one on `AEP_CONSOLE_INTERNAL_PORT`, which is never published) |
| `deploy/console/links.yaml` | The development links (each entry has a field `sign_in` (`shared` or `own`), which the console shows beside the link: `shared` where the tool signs in against the realm — Grafana, Temporal's web UI and Langfuse, where each deploying work package has configured it and its acceptance has signed in (07 §2.7) — and `own` where a second sign-in follows; the file's description says so): Keycloak's administration console (`http://localhost:8180/admin/master/console/#/aep`, `permission: platform.tenants.manage`), Grafana, Temporal, LiteLLM (`permission: platform.tenants.manage`) and the collections portal (`id: collections-portal`, `context: none`, `permission: null`, `tenants: [acme]`), in the file format of the *Config and links* note below. This work package creates the file with that entry; WP-9.6 does not edit it |
| `console/server/tests/support/fake_idp.py` | `FakeIdP` — see notes |
| `console/server/tests/support/fake_api.py` | `FakeApi` — see notes |
| `console/server/tests/support/clients.py`, `console/server/tests/conftest.py` | `ConsoleClient` (an `httpx.AsyncClient` on the app through `ASGITransport`, with a cookie jar and a `signed_in(user="alice", auth_time=…)` helper that runs the real login), `HostTransport` (routes `idp.test`, `api.test` to the fakes), fixtures `idp`, `api`, `valkey` (`fakeredis`), `clock`, `app_settings`, and the autouse fixture `no_token_in_any_body` |
| `console/server/tests/support/dev_users.json` | The nine development users of 04 §2.4, once, for the Python fakes and for Playwright — see notes |
| `console/server/tests/support/e2e_stack.py` | `python -m tests.support.e2e_stack`: the real app with `APP_ENV=test`, public URL `http://localhost:3110` (the origin Playwright opens as `baseURL`, so the Origin check passes), internal port 9110, `AEP_CONSOLE_SESSION_IDLE_S=300` (the minimum of its range) and an injectable clock; a `FakeIdP` on port 3111; a `FakeApi` with the `/__e2e/*` control routes (notes) on port 3112; an in-process `fakeredis` standing in for `console-valkey`; serving `console/web/dist`. Playwright's `webServer` starts it (`command: "uv run --project ../server python -m tests.support.e2e_stack"`, `url: "http://127.0.0.1:9110/healthz"`) after `npm run test:e2e` has run `vite build --mode e2e` |

Web application, `console/web/` (React 19, TypeScript, Vite, TanStack Query, React Router, PatternFly 6, Vitest and Testing
Library, Playwright with `@axe-core/playwright`, `react-markdown`; the API client is the workspace package `@aep/client` of WP-8.4, generated from the committed interface description).

| File | Content |
|---|---|
| `package.json`, `tsconfig.json`, `vite.config.ts`, `eslint.config.js`, `index.html` | `index.html` has one `<div id="root">` and one module script; no inline script or style. `vite.config.ts`: `server.port: 3100`, `strictPort`, proxy of `/api`, `/auth`, `/console`, `/csp-report` to `http://localhost:3101` with `changeOrigin: false`, `ws: false`; `build.cssCodeSplit: false`; `build.assetsInlineLimit: 0` (no asset becomes a `data:` URL, which `font-src 'self'` would refuse); `mode: e2e` adds the `/__render` route |
| `src/app/routes.tsx`, `src/app/AppShell.tsx`, `src/app/navigation.ts`, `src/app/links.ts` | Router and the shell (skip link, header with the tenant name or "Operator", navigation, `<main id="main">`); the navigation table (notes) as data — **every** address of it, so a page work package adds its route components to its own `src/app/routes/<area>.tsx` and no row to `navigation.ts` and no line to `routes.tsx` (which collects the eleven area files); link expansion (notes) |
| `src/app/routes/<area>.tsx`, `src/api/<area>.ts`, `src/messages/<area>.ts`, `e2e/fixtures/<area>.ts`, for the areas `ask`, `approvals`, `review`, `quality`, `requests`, `audit`, `access`, `settings`, `changes`, `outcomes`, `operations` | Created here so that WP-11.4 to WP-11.8, which are built in parallel, never edit the same file. `routes/<area>.tsx` exports `ROUTES: RouteObject[]` holding the `Placeholder` element of each address of the area; `api/<area>.ts` is `export {}`; `messages/<area>.ts` exports one `as const` object under the area's key and `en.ts` re-exports each; `fixtures/<area>.ts` is `export const FIXTURES: Fixture[] = []` and `fixtures/index.ts` concatenates the eleven and `my-work.ts`. A page work package fills its own area's files and no other |
| `src/auth/useSession.ts`, `src/auth/useMe.ts`, `src/auth/permissions.ts`, `src/auth/StepUpGate.tsx`, `src/auth/stepUp.ts` | Session state; `GET /api/v1/me`; `can(me, permission)`; the gate; the pure function `needsStepUp(authTime, maxAgeSeconds, now)` |
| `src/api/client.ts`, `src/api/errors.ts`, `src/api/types.ts` | The console's call helpers (`apiCall`, `apiFetch`, `apiBlob`; the option `background` sets `X-AEP-Background: 1`) over `createAepClient` of `@aep/client` with its `SessionCookie` token source (cookie, `X-AEP-CSRF` header, no token in the page, base path `/api`), `ApiError` as the console's name for the client's `ProblemError`, and the schema types re-exported from `@aep/client`. There is **no** `schema.d.ts` and no `openapi.json` in `console/web`: they are `clients/typescript/`'s, generated by `make aep-clients` |
| `src/render/Markdown.tsx`, `PlainText.tsx`, `csv.ts`, `citationMarkers.ts`, `RemovedNotice.tsx`, `UntrustedLabel.tsx`, `index.ts` | The renderer of 04 §9.9 (rules in notes) |
| `src/lib/download.ts` | `saveBlob(blob, filename)`: an object URL, a click on an `<a download>`, then `URL.revokeObjectURL`; `csvDownload` and the export pages of WP-11.5 and WP-11.6 use it |
| `src/components/Refusal.tsx`, `Share.tsx`, `Age.tsx` | The refusal component; the interval display (`Share`: a share with its interval, never a bare percentage); the age display |
| `src/test/support.tsx` | The helpers every Vitest page test uses (notes): `fakeFetch`, `renderPage`, `meOf` |
| `src/messages/en.ts` | The texts of the shell and *My work*, and the re-export of the eleven area files: every text in the console's own words, one object, `as const` |
| `src/pages/RenderHarness.tsx`, `e2e/fixtures/render.ts` | The `/__render` page, registered only in `mode: e2e`: it fetches `GET /api/v1/__harness/answer` and renders its `text` through `Markdown`; the fixture gives it the two hostile strings of S87. The page also has a button "Send a test change" calling `apiCall("/v1/__harness/change", { method: "POST" })` (the fake API answers `200`), so a journey proves that a change passes the Origin check. `build.test.ts` proves it is absent from the production build |
| `src/pages/MyWork.tsx`, `src/pages/Placeholder.tsx` | *My work*; the placeholder every not-yet-built route renders (an `h1` and one sentence) so that the accessibility check covers every route now |
| `e2e/a11y.spec.ts`, `e2e/renderer.spec.ts`, `e2e/my-work.keyboard.spec.ts`, `e2e/session.spec.ts`, `e2e/guard.spec.ts`, `e2e/support/test.ts`, `e2e/support/stack.ts`, `e2e/support/api.ts`, `e2e/support/users.ts`, `e2e/support/keyboard.ts`, `e2e/fixtures/index.ts`, `e2e/fixtures/my-work.ts`, `playwright.config.ts` | The harness: signing in as a development user, the fake API's fixtures, the keyboard helper (notes). Each page work package fills its own `e2e/fixtures/<area>.ts`, created here empty. `e2e/support/test.ts` exports `test` — Playwright's, extended with an automatic fixture that records every `securitypolicyviolation` event (an `addInitScript` listener) and fails the test if one was seen; every journey and `a11y.spec.ts` imports `test` from it |
| `eslint.config.js` rules, `src/render/source-rules.test.ts` | The renderer's bans |
| `console/Dockerfile`, `console/.dockerignore` | One image — see notes. **The build context is the repository root**, because `console/web/package.json` names `@aep/client` as a path dependency (`"@aep/client": "file:../../clients/typescript"`, the package manager being npm, M11's and WP-8.4's one): the Dockerfile copies `clients/typescript` and builds it first, then `console/web`; a root `.dockerignore` keeps everything else out |
| `deploy/compose/aep.yml`, `.env.example`, `Makefile` | The services `aep-console` and `console-valkey` (WP-0.2 left both out of the file); `CONSOLE_PORT`; `console-dev`, `console-test`, `console-build` (which depends on `make aep-clients`: the client is built first, WP-8.4) |
| `console/web/src/__tests__/test_pages_use_only_v1.test.ts` | `test_every_page_is_built_only_on_v1`: no page or component imports anything but `@aep/client` and the console's own helpers, and none calls another tool's address; the rule of deep dive 10 §3.10 — nothing a person who asks, approves, reviews, owns or administers needs is in another tool's console |
| `aep/tests/support/scenarios.py` | `SCENARIOS` rows S86 and S87, each naming its test (`console/server/tests/unit/test_csrf_origin.py::test_s86_…`, `console/web/e2e/renderer.spec.ts::test_s87_…`). The unit test that checks every entry exists accepts a path under `console/`: it resolves the file part against the repository root, and for a `.py` file looks the function up by name in the file's text, for a `.ts` file looks for the title string in the spec |
| `deploy/alerts/alerts.yaml`, and the scrape list where `aep-api:8100` is a target (`grep -rn 8100 deploy/otel`) | Rule `ConsoleCspViolation`: `increase(aep_console_csp_violations_total{session="yes"}[1h]) > 0`, `receiver: security`, ticket; the console's `/metrics` on the internal port (`aep-console:9100`) as a scrape target |

### Specification notes

**Server routes**, and no others: `GET /auth/login?return_to=`, `GET /auth/callback`, `GET /auth/step-up?max_age=&return_to=`, `POST /auth/logout`,
`POST /auth/backchannel-logout`, `GET /auth/session`, `ANY /api/v1/{path}` (the proxy), `GET /console/config`, `POST /csp-report`, and for everything else the built web application; on a second port, `AEP_CONSOLE_INTERNAL_PORT` (default 9100, not published), `GET /healthz` and `GET /metrics`. The rules below make each testable.

- **Login.** `GET /auth/login?return_to=`: `state` and `nonce` are `secrets.token_urlsafe(32)`, the PKCE verifier
  `secrets.token_urlsafe(64)` and its challenge `base64url(sha256(verifier))`. Store at `console:login:<state>` for 600 s
  `{nonce, verifier, return_to: safe_return_to(value), txn_hash: sha256(txn), step_up: null}` where `txn` is the value of the transaction cookie when the browser sends a valid one, and otherwise a fresh random value (set in the cookie with `Max-Age=600`): one value per browser, so a second sign-in started in another tab while the first is pending reuses it and both callbacks succeed. Redirect `302` to the authorization endpoint with `response_type=code`,
  `client_id`, `redirect_uri = public_url + "/auth/callback"`, `scope=openid profile organization aep`, `state`, `nonce`,
  `code_challenge`, `code_challenge_method=S256`.
- **Endpoints.** Discover from `AEP_CONSOLE_OIDC_BACKCHANNEL_URL`. The browser-facing endpoints
  (`authorization_endpoint`, `end_session_endpoint`) are rewritten from the back-channel prefix to the issuer prefix;
  `token_endpoint` and `jwks_uri` from the issuer prefix to the back-channel prefix. `iss` is checked against
  `AEP_CONSOLE_OIDC_ISSUER` exactly.
- **Callback.** Pop `console:login:<state>` atomically (`GETDEL`). Unknown state, a missing transaction cookie, or a
  cookie whose hash differs (`hmac.compare_digest`) → `400 { "error": "login.state_mismatch" }`, counter `state_mismatch`.
  Exchange the code with the client secret and the verifier (token endpoint error → `502 { "error": "login.token_error" }`,
  `token_error`). Verify the ID token: RS256, signature, `iss`, `aud` contains the client id (and `azp` equals it when
  `aud` has several), `nonce`, `exp`, `iat`, leeway 30 s; any failure → `400 { "error": "login.id_token_invalid" }`,
  `id_token_invalid`. Create the session, set the session cookie, clear the transaction cookie (`Max-Age=0`), `302` to
  `return_to`; counter `ok`.
- **Step-up.** Needs a session (else `401 session.none`). Stores a login record whose `step_up` is `{session_hash,
  max_age}` and redirects as `login` with `max_age`; a `max_age` outside 0–86400 (or not a number) is `400`. The callback does not read the session cookie (it is `Strict`, and the browser does not send it on the navigation back from the identity provider): it finds the session through the `session_hash` stored with the `state`, and it still requires the transaction cookie. At the callback the same checks run, then: `sub` must equal the
  session's subject, else the session (and its index entries) is destroyed, the cookie cleared, `403 { "error":
  "step_up.subject_changed" }`, `subject_changed`; `now − auth_time ≤ max_age + 30` (the ID token must carry
  `auth_time`), else `403 step_up.too_old`, `too_old`; any other failure `error`. On success the three tokens,
  `auth_time` and `sid` are replaced in the same session (id, `created_at` and `csrf` unchanged), `ok`, `302` to
  `return_to`.
- **Logout.** `POST /auth/logout` (session, CSRF and Origin checked): delete the session, clear the cookie, return
  `{ "redirect": <end_session_endpoint>?id_token_hint=<id token>&post_logout_redirect_uri=<public_url>/ }`. The ID token
  in this one field is the only token that ever leaves the server; the access and refresh tokens never do.
- **Back-channel logout.** Verify the logout token as OpenID Connect Back-Channel Logout 1.0 lists (RS256 signature, `iss`, `aud`, `events` holding
  `http://schemas.openid.net/event/backchannel-logout`, `sid` or `sub`, no `nonce`, `iat` within 5 minutes). Delete every
  session of that `sid` through `console:sid:<sid>`, or of that `sub` through `console:sub:<sha256(sub)>` when there is no
  `sid`. `200` (also when no session exists), `400 { "error": "logout_token.invalid" }` otherwise. The token's `jti` is remembered for 10 minutes (`console:jti:<sha256(jti)>`, `SET NX EX 600`) and a repeat is ignored (`200`, nothing done). No session, no
  CSRF, no Origin check.
- **`GET /auth/session`.** `200 { csrf, auth_time, idle_expires_at, expires_at }` or `401 { "error": "session.none" }`
  (`session.expired` when the cookie's session ended by time). It never extends the idle time, whatever the caller sends.
- **Sessions.** Cookie value: 32 random bytes, base64url. Valkey `console:session:<sha256 hex of the id>` holds the record
  `{ subject, sid, access_token, refresh_token, id_token, access_expires_at, auth_time, created_at, csrf, last_used_at }`; `access_token`, `refresh_token`, `id_token` are stored as `base64(nonce ‖ AES-GCM
  ciphertext)` (associated data: the key's name). `console:sid:<sid>` and `console:sub:<sha256(sub)>` are sets of session keys.
  The server checks the times itself — idle `now − last_used_at > idle_s`, absolute `now − created_at > max_s` — and also
  sets the key's time to live to `min(idle_s, created_at + max_s − now)` for housekeeping. A tampered ciphertext reads
  as no session. Any call that reaches the proxy or `/console/config` is a use — it sets `last_used_at` and the key's time to live — unless it carries `X-AEP-Background: 1`; `/auth/session` never is. The web application sets that header on every call a timer makes (the *My work* refresh) and on none that a person's action causes. It is no security boundary: the limit protects an unattended browser, not against a script. The proxy reads it and does not forward it; a background call still refreshes an access token that is near expiry but leaves `last_used_at` and the time to live alone.
- **Refresh.** In the proxy and `/console/config`, before forwarding: if `access_expires_at − now < 30 s`, take
  `console:lock:<session hash>` (`SET NX PX 10000`; others poll every 50 ms for up to 5 s), re-read the session (the
  holder may have refreshed), refresh only if still needed, store the new tokens (a response without a new refresh token
  keeps the old), release the lock. A caller that cannot take the lock within 5 s fails with `503 { "error": "session.busy" }`, nothing is forwarded, and a second refresh with an already-rotated token is never attempted. A token-endpoint refusal (`4xx`) deletes the session and answers
  `401 { "error": "session.expired" }`; a network error answers `502 { "error": "upstream.unavailable" }` and keeps it.
- **CSRF and Origin.** On every request that is not `GET`, `HEAD` or `OPTIONS` and is not `/auth/backchannel-logout` or
  `/csp-report`: a session (else `401 session.none`), `X-AEP-CSRF` equal to the session's `csrf`
  (`hmac.compare_digest`), and `Origin` equal to the origin of the public URL. A missing `Origin` is refused. Failure is
  `403 { "error": "csrf.failed" }` and nothing is forwarded.
- **Proxy.** The path is taken from the raw request target and forwarded **without decoding**. A path containing `%2f`, `%5c`, `%3f`,
  `%23` or `%00` (in any case), a backslash or a `..` segment is refused with `400 { "error": "path.invalid" }` before anything is
  forwarded. `health…`, `metrics` and `.well-known/…` under `/v1/` → `404 { "error": "not_forwarded" }`. Forward to
  `API_URL + "/v1/" + path` with the raw query, the method and the streamed body, and only these request headers:
  `Content-Type`, `Accept`, `Accept-Language`, `If-Match`, `Idempotency-Key`, `traceparent`, `Last-Event-ID` (so the browser's `EventSource` resumes a stream after a break, 02 §5.4), plus `Authorization: Bearer <access token>`.
  Return the status and body (streamed, no buffering) and only `Content-Type`, `ETag`, `WWW-Authenticate`, `Retry-After` and `X-Request-Id` (the platform's, so that a person can quote it);
  for `text/event-stream` add `Cache-Control: no-store` and `X-Accel-Buffering: no`. Timeouts: connect 5 s; read 60 s,
  300 s for `/v1/requests/{id}/events`. `aep_console_proxy_seconds` is observed when the response ends (when its headers
  arrive, for an event stream).
- **Headers.** The CSP string, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cross-Origin-Opener-Policy`,
  `Cross-Origin-Resource-Policy`, `Permissions-Policy` exactly as 04 §9.9 lists them on every response. `Referrer-Policy` is `same-origin`, not `no-referrer`: under `no-referrer` a browser sends `Origin: null` on a same-origin `POST`, and the Origin check would refuse every change (outbound links keep `rel="noopener noreferrer"`); `Strict-Transport-Security`
  when the public URL is `https://`; `Cache-Control: no-store` on `/api/`, `/auth/`, `/console/`.
- **Static.** Serve `web_dir`. A path is a file only when it is under `/assets/` or ends in one of `.js .css .map .svg .png .ico .woff2 .json
  .txt .webmanifest`; "has an extension" is not the test, because capability ids contain dots (`/capabilities/collections.metrics.query`). A file
  path that exists is served (`assets/*-<hash>.*` with `Cache-Control: public, max-age=31536000, immutable`); a file path that does not exist is
  `404`; every other path, and `/`, gets `index.html` with `Cache-Control: no-store`; every unknown path under `/api/`, `/auth/`, `/console/` is
  `404`; traversal is refused; only `GET` and `HEAD`. The public port serves no `/healthz` and no `/metrics`: those paths get `index.html`.
- **Config and links.** `GET /console/config` calls `GET /v1/me` with the session's token, caches `{permissions,
  tenant_id}` for 60 s under `console:me:<session hash>`, and returns `{links, environment: APP_ENV, version}` with the links
  of the links file the caller may see: `permission` is `null` or in `permissions`; `tenants` absent or containing the caller's. The
  file schema: `links` a list; each entry `id` (`^[a-z][a-z0-9-]*$`, unique), `title` (1–80), `url` (absolute `http`/`https`),
  `context` one of `none|tenant|request|trace|workflow|release|run`, `permission` string or `null` (required key), `tenants`
  optional list of strings. Placeholders in `url` are limited to `{trace_id} {workflow_id} {request_id} {tenant_id}
  {release_id} {run_id}` and may appear only in the path, query or fragment, never in the scheme or the host; an unknown placeholder, a missing key, a duplicate id, a relative or non-http URL, an unknown key
  or a context that does not supply the placeholders used (`{trace_id}` needs `trace`, and so on) stops the server at
  start with the line number. The server never substitutes: it returns the template and the web application
  substitutes with `encodeURIComponent` (`src/app/links.ts`), and refuses a value that is `.` or `..` where it would be a whole path segment.
- **Metrics.** `GET /metrics` and `GET /healthz` are served by the internal app on `AEP_CONSOLE_INTERNAL_PORT` (default 9100), which has no `ports:`
  entry: the scrape and the compose healthcheck reach it inside the network. `aep_console_sessions_active` is computed at scrape time from a
  bounded `SCAN` of `console:session:*` (cached 15 s). `POST /csp-report` (public app, exempt from the CSRF and Origin checks): body at most 8 KiB
  (`413` above), accepts `application/csp-report` and `application/reports+json`, always answers `204` and stores nothing. A report that arrives with a valid
  session cookie is counted in `aep_console_csp_violations_total{directive, session="yes"}` and limited to 10 a minute per session (a counter at
  `console:csp:<session hash>` with a 60 s expiry; the excess is dropped); a report with no session is counted under `session="no"` and raises
  nothing. The `directive` comes from a fixed list and is `other` for anything else, so a hostile report cannot create labels. The alert fires on `session="yes"`.

**The fake identity provider** (`FakeIdP`, a Starlette app plus helpers): `GET /realms/aep/.well-known/openid-configuration`;
`GET …/protocol/openid-connect/auth` (records the query; redirects at once to `redirect_uri` with a fresh `code` and the
`state`; the user and `auth_time` come from `idp.next_login(user=, auth_time=, sid=)` — `user` is a username of `dev_users.json` and sets `sub` and the claims; when the query carries `max_age` and the login on hand is older than that, the fake signs the same user in again at once with `auth_time` = now, as a person typing their password would; `max_age` is recorded);
`POST …/token` (checks `client_secret`, PKCE `code_verifier` against the stored challenge, and, for
`grant_type=refresh_token`, `idp.refuse_refresh`, `idp.refresh_delay_s`, `idp.refresh_calls`; issues RS256 ID tokens with
the nonce, `sid`, `auth_time`, and opaque-looking access and refresh tokens of the form `AT.<random>` and `RT.<random>`);
`GET …/certs` (the JWKS of an RSA key made at start); `GET …/logout` (records `id_token_hint` and redirects to
`post_logout_redirect_uri`). Helpers: `issue_id_token(..., nonce=, aud=, iss=, exp_in=, kid=)` to forge bad ones,
`logout_token(sid=, sub=, events=, nonce=, aud=, iss=)`, `issued_tokens` (every token it has issued), `user_of_token(token) -> str | None`
(the username the token was issued to).
**The fake platform API** (`FakeApi`): records every request (method, path, query, headers, body); `api.on(method, path,
json=, status=, headers=)`; `api.stream(path, chunks, gate: asyncio.Event)` yields a chunk, waits for the gate, yields
the rest; `api.expect_bearer(token)` makes any other `Authorization` a `401`. With no handler for `GET /v1/me` it answers the
entry of `dev_users.json` for the user whose access token it is given (`FakeApi(users, idp)`; an unknown token is `401`). Its `auth_time` is that of the login that issued the token (`idp.next_login(auth_time=)`), its `recent_sign_in` is `{ admin_max_age_seconds: 900, approval_max_age_seconds: 900 }`, and its `subject_id` is the user's `subject_id` in `dev_users.json`.

**The development users and signing in as one.** `dev_users.json` is a list of the nine users of 04 §2.4 — `alice`, `bob`,
`carol`, `erin`, `frank`, `dave`, `grace`, `olga`, `heidi` — each with `username`, `sub` and `subject_id` (both the user's id in `deploy/keycloak/aep-realm.json` — a UUID, stable across `make aep-reset-identity` because the export carries it; `subject_id` is what `GET /v1/me` returns), `tenant_id`
(`acme`, `globex`; `heidi` signs in under `acme`), `tenant_display_name` (`Acme Finance`, `Globex`), `roles`, `permissions`
(what the role bindings of 04 §2.3 give those roles in that tenant, written out), `plane`, `features` (`quality_review`, `guards_review`, `understanding_review`: true for `acme`,
false for `globex`) and `team`. `plane` is `operator` for `carol` and `frank`, who hold operator permissions (`platform.registry.*`, `platform.killswitch`, `platform.tenants.manage`), and `tenant` for everyone else, as the platform computes it (02 §5.8). `test_dev_users_match_the_realm_and_the_documents` reads `deploy/keycloak/aep-realm.json` and fails when a username, subject id, tenant or realm role differs from
this file. The server tests use `idp.next_login(user="alice")` and `ConsoleClient.signed_in(user="alice")`. A Playwright journey signs in with
`login(page, "alice")` (below).

**The e2e control routes.** `e2e_stack` serves, on the fake API's own port (never on the console's), `POST /__e2e/reset` (forget
fixtures, recorded requests and the pending login), `POST /__e2e/login` with `{ "user": "alice", "sign_in_age_seconds": 0 }` (the
fake IdP signs the next sign-in in as that user, with `auth_time` that many seconds ago), `POST /__e2e/fixtures` with a list of
fixtures (below) and `GET /__e2e/requests` (every request the fake API received, `{ method, path, query, body }`, so a journey can assert
what was sent and what was not) and `POST /__e2e/clock` with `{ "advance_seconds": n }` (moves the console's injected clock, so a journey passes the idle limit in a moment). The fake API answers any path with no fixture as `404` Problem Details with code `resource.not_found`, so a page that
calls something it should not is seen at once.

**Fixtures of the fake API.** `Fixture = { method, path, query?, user?, status?, headers?, json?, sequence?, sse? }`. `path` is the platform
path without `/v1` (`/approvals/apr_fixture`), where `{x}` stands for one segment; `query` must be contained in the request's; `user` restricts the fixture to
one development user (a fixture with a `user` wins over one without; where two fixtures answer the same endpoint the one with the more specific `query`, the one with more keys, wins, and an exact duplicate — same method, path, query and user — fails `useFixtures`, naming both areas); `sequence` is a list of `{ status?, json? }` given in turn and then the
last repeated (a decision that answers `200` and a record that then reads `approved`); `sse` is a list of `{ id, event, data }` sent as a
`text/event-stream` for the events path. A fixture file `e2e/fixtures/<area>.ts` exports `FIXTURES: Fixture[]`; `e2e/fixtures/index.ts` exports
`ALL_FIXTURES`, the concatenation of every area's. `GET /v1/me` and `GET /v1/me/work` need none in the journeys of a page: the first is the user's entry,
the second the queues of `e2e/fixtures/my-work.ts` for that user.

**Web — navigation table** (`src/app/navigation.ts`): `NAVIGATION: readonly NavRow[]`, `NavRow = { area, path, example,
permissions: readonly string[] | null, plane: "tenant" | "operator" | "any", feature?: "quality_review" }`, one row per address of the
table below (the parametrised ones with a concrete `example`), `permissions` being its any-of list:

| Area | Addresses | For (any of) | Plane |
|---|---|---|---|
| My work | `/` | everyone | any |
| Ask | `/ask`, `/ask/c/{conversation_id}`, `/capabilities/{capability_id}` | everyone | any |
| Approvals | `/approvals`, `/approvals/{approval_id}` | everyone (a requester sees their own; deciders hold `platform.approvals.decide`) | any |
| Review — Answers | `/review/answers`, `/review/answers/{review_id}` | `platform.quality.review`; feature `quality_review` | any |
| Review — Questions | `/review/questions` | `platform.understanding.review` | any |
| Review — Documents | `/review/documents` | `platform.knowledge.review` | any |
| Review — Findings | `/review/findings` | `platform.guards.review` | any |
| Quality | `/quality`, `/quality/{capability_id}` | `platform.insights.read`, `platform.audit.read`, `platform.quality.review` | any |
| Quality — reports | `/quality/cost`, `/quality/approvals`, `/quality/guards` | `platform.insights.read`, `platform.audit.read` | any |
| Requests | `/requests` · `/requests/{request_id}` | `platform.requests.inspect`, `platform.audit.read` · `platform.requests.inspect` | any |
| Audit | `/audit`, `/audit/evidence` | `platform.audit.read` | any |
| Access | `/access`, `/access/people`, `/access/explain` · `/access/bindings` | `platform.access.admin`, `platform.audit.read` · `platform.access.admin` (the platform lets only that permission read the bindings) | any |
| Settings | `/settings` | `platform.tenant.admin` | any |
| Changes | `/changes`, `/changes/{change_id}` | `platform.access.admin`, `platform.tenant.admin`, `platform.tenants.manage` | any |
| Outcomes | `/outcomes` | `platform.tenant.admin` | any |
| Operations | `/operations/releases`, `/operations/releases/{release_id}`, `/operations/evaluations`, `/operations/evaluations/{run_id}`, `/operations/evaluators`, `/operations/models` | `platform.registry.read` | operator |
| Operations — tenants | `/operations/tenants`, `/operations/tenants/{tenant_id}` | `platform.tenants.manage` | operator |
| Operations — tools | `/operations/tools` | none | operator |

The examples are the ids the page work packages use in their fixtures: `/ask/c/conv_fixture`,
`/capabilities/collections.metrics.query`, `/approvals/apr_fixture`, `/review/answers/rev_fixture`, `/quality/collections.metrics.query`,
`/requests/req_fixture`, `/changes/chg_fixture`, `/operations/releases/rel_fixture`, `/operations/evaluations/evr_fixture`,
`/operations/tenants/globex`. The only feature flag is `quality_review` (from `me.features`, on both Answers rows): *Findings* works without
`guards.review_enabled`, its excerpts being absent then. `visibleRows(me)` keeps a row when `plane` matches `me.plane` (or is `any`),
`permissions` is `null` or intersects `me.permissions` (through `can`, below), and `feature` (if any) is true in `me.features`. The menu shows
the first row of each area that is visible. A route the person types that is not visible renders the refusal
component with `permission.missing`, not an empty page; a page work package replaces the `Placeholder` element of its own rows in
`routes.tsx`, and keeps its own permission check as a second line (the platform enforces regardless).

**Web — API client** (`src/api/client.ts`): `apiCall<T>(path, init)` is the one function that calls `fetch("/api" + path, {
credentials: "same-origin", ... })`; `init` is `{ method?, query?, body?, headers?, signal?, background? }` (`body` an object, sent as JSON; `headers` may
carry `If-Match` and `Idempotency-Key`, the two request headers the proxy forwards besides `Content-Type`, `Accept`, `Accept-Language`, `traceparent` and `Last-Event-ID`; `background: true` adds `X-AEP-Background: 1` and is set on a call a timer makes and on none that a person's action causes). It
returns `{ status, data, headers }`, `data` being `undefined` for a `204`, so that a page can tell `200` from `202`. `apiFetch<T>(path, init)`
returns `data` only and `apiBlob(path, init)` the body as a `Blob` (the two exports). All three set `Accept: application/json` (`Accept:
application/x-ndjson` for `apiBlob`), `Content-Type: application/json` for a body, and `X-AEP-CSRF` (the value from one cached
`GET /auth/session`) on every request that is not `GET` or `HEAD`; **never set `Authorization`**. Responses: `401` with `error` `session.none` or `session.expired` (the console's own shape) →
`window.location.assign("/auth/login?return_to=" + encodeURIComponent(location.pathname + location.search))` and a
rejected `SessionEnded`; `401` with code `auth.step_up_required` (platform Problem Details) → `ApiError` with `code`
and `maxAge` read from `WWW-Authenticate` (`max_age="…"`), and the step-up store is set so `Refusal` shows the gate;
any other non-2xx → `ApiError { status, code, detail, requestId, errors, details, retryAfterSeconds }` from `parseError`
(`details` is the body's `details` member, such as `{ "reason": "stale" }`; `retryAfterSeconds` is read from `Retry-After`), which accepts both the
Problem Details body and the console's `{ "error": "…" }`. Nothing is replayed automatically. `403 csrf.failed` is an
`ApiError`. The generated types and methods come from `@aep/client` (WP-8.4), which is built from the committed description `aep/openapi/openapi.json`; `make aep-clients` regenerates them and CI fails when regenerating changes them. The console adds no
generator of its own, and has no `openapi.json` or `schema.d.ts` of its own to delete: this work package has not been built before, so there is nothing to alias or remove. A work package of this milestone that adds an endpoint regenerates the description and the clients in the same pull request. The console resolves `@aep/client` by a path dependency and the client is built first (WP-8.4).

**Web — session.** `useSession()` (TanStack Query key `["session"]`, `staleTime` 30 s, `retry: false`) reads
`GET /auth/session`: `200` → `signedIn` with `csrf`, `authTime`, `idleExpiresAt`, `expiresAt`; `401` → `signedOut` and the
same navigation to `/auth/login`; any other failure → an error state with a retry button, never a redirect loop.
`useMe(): Me` returns the body of `GET /api/v1/me` as received (the generated type `Me`: `subject_id`, `tenant_id`, `username`, `roles`,
`permissions`, `tenant: { tenant_id, display_name }`, `plane`, `auth_time`, `recent_sign_in: { admin_max_age_seconds,
approval_max_age_seconds }`, `features: { quality_review, guards_review, understanding_review }`). It is a suspense query (key `["me"]`, `staleTime` 60 s): the shell renders
no page until it has resolved and shows `Refusal` when `GET /v1/me` is refused, so a page reads `useMe().permissions` without a loading
state. `can(me, permission)` (`src/auth/permissions.ts`) is true when `me.permissions` holds the permission or a wildcard that covers it
(`platform.*`, `platform.knowledge.*`, `*`); pages and `visibleRows` use it, never a string search.
`StepUpGate({ maxAgeSeconds, children })` renders `children` when `!needsStepUp(authTime, maxAgeSeconds, now)`, else
a region with the words "Confirm it is you" and a link to `/auth/step-up?max_age=<maxAgeSeconds>&return_to=<path>`.
`Refusal({ error })`: the code in a `<code>`, a sentence from `messages.refusals[code]` (a generic one for an unknown code),
for `permission.missing` the sentence "Ask an access administrator of <tenant> to grant it." (tenant from `useMe`), for
`policy.denied` the platform's `detail` as plain text, for `auth.step_up_required` the gate.
`Share(props)` takes `{ value: null }` or `{ value: number, low: number, high: number, n?: number }` — the type has no form with a value and
no interval, so it has no mode that prints the value alone. A page spreads a contract `Share` into it (`<Share {...week.figure} />`) or
passes `{ value: null }` for a missing figure. It prints "93% (95% interval 79% to 98%, 42 cases)" (", 42 cases" only when `n` is given), or "no figure yet"
when `value` is `null` or `n` is 0.

**Web — renderer** (`src/render/`): exactly the rules of 04 §9.9 ("The renderer") and 02 §5.10. `Markdown({ text, warnings?, citations? })` uses `react-markdown` with no
`rehype-raw`, no `remark-gfm`, `skipHtml={false}` (so a tag is shown as text), `urlTransform={(u) => u}`, and a
`components` map: `img` renders `<span>` "Image not shown" plus its alt text; `a` renders the link text, then the host in
brackets, `target="_blank"` `rel="noopener noreferrer"`, and renders as plain text when the URL does not parse or its
scheme is not `https:` or `http:` (relative links included — except the in-page link of a citation marker, below); `script`, `style`, `iframe`,
`object`, `embed`, `form` are disallowed elements. `citations` is the number of numbered sources the page shows under the text: when given, a
marker `[n]` with `1 ≤ n ≤ citations` becomes a link to `#citation-n` in the same page and tab, made by a small local remark plugin
(`citationMarkers.ts`, which turns text nodes into link nodes — no new dependency, no HTML from the text); a marker outside the range, or any
marker when `citations` is absent, stays text. This is the one place the prop is decided; WP-11.4's *Ask* uses it. `RemovedNotice`
shows "Some content was removed from this answer." when the text holds `[link removed]` or `[removed]` or `warnings` includes
`content_removed`; `Markdown` renders it under its text, so no page draws that sentence itself. `PlainText({ value })` renders a text node.
`UntrustedLabel` is "from untrusted content". `csvText(rows)` and `csvDownload(name, rows)` prefix a cell starting with
`=`, `+`, `-`, `@`, a tab or a carriage return with `'`, and quote per RFC 4180.
ESLint (`no-restricted-syntax`, `no-restricted-imports`, `no-eval`, `no-new-func`, `no-implied-eval`,
`react/jsx-no-literals` outside `src/render`, `src/messages` and tests) bans `dangerouslySetInnerHTML`, assignments to
`innerHTML`/`outerHTML`, `insertAdjacentHTML`, `document.write`, `eval`, `new Function`, `rehype-raw`, `remark-gfm`,
`localStorage`, `sessionStorage`, `document.cookie`, a `react-markdown` import outside `src/render`, a `fetch(` outside
`src/api`, and the word `Authorization` anywhere in `src/`.

**Web — My work.** `useQuery(["me-work"], …, { refetchInterval: 60_000, refetchIntervalInBackground: false, refetchOnWindowFocus: false })`
whose function calls `apiFetch("/v1/me/work", { background })`: the first load, which a person's navigation causes, is an ordinary call; every refresh after
it (the query already holds data) is the timer's and is sent with `background: true`, so *My work* never keeps an idle session alive. One `<h1>` "My work", a table with caption "What is waiting for you": one row per
queue with its words from `messages.work.queues[queue]`, the count ("200 or more" when `capped`), `Age` of `oldest_at`
against `as_of`, and a link — `confirmations` `/approvals?tab=mine&status=awaiting_confirmation`, `approvals` `/approvals`, `changes` `/changes`,
`answer_reviews` `/review/answers`, `question_reviews` `/review/questions`, `documents_held` `/review/documents`,
`unknown_outcomes` `/outcomes`, `releases_to_review` `/operations/releases?status=security_review`,
`releases_to_activate` `/operations/releases?status=approved`. A queue at 0 says "Nothing waiting". Below the table, a
link "Ask the assistant" to `/ask`. A refusal from the call is shown with `Refusal`.

**Web — links** (`src/app/links.ts`): `useConsoleLinks()` reads `GET /console/config` once (key `["console-config"]`, `staleTime` 60 s) and
returns `{ links, environment, version }`; `linksFor(links, context)` keeps the entries of one context; `expandLink(link, values)`
returns the URL with each placeholder replaced by `encodeURIComponent(value)`, or `null` when `values` lacks one the template uses (a page
that has no trace id offers no trace link); `hostOf(url)` is the host a link shows in brackets. Every page that offers a link goes through these
and opens it in a new context with `rel="noopener noreferrer"`.

**Web — test support** (`src/test/support.tsx`), used by every Vitest page test: `fakeFetch(routes)` installs a `fetch` that answers
`"GET /api/v1/me"`-style keys with `{ status?, json?, headers? }` or a function of the request, records every call (`calls()`), and fails the
test on a call with no route; `meOf(user)` builds the `Me` of a development user from `dev_users.json`; `renderPage(element, { user = "alice", path = "/", authTime,
routes })` renders inside a `QueryClientProvider` (`retry: false`), a `MemoryRouter` at `path`, a signed-in session with `authTime` (default now) and
`meOf(user)`, with `GET /api/v1/me` and `GET /auth/session` answered unless `routes` overrides them.

**Accessibility harness and signing in.** `e2e/support/users.ts` re-exports `dev_users.json` as `DEV_USERS` and `userFor(row)`, the first user of
the order `alice, bob, olga, erin, carol, frank, grace` whose `Me` makes `visibleRows` include the row. `e2e/support/api.ts` wraps the control
routes: `resetApi()`, `useFixtures(fixtures)`, `recordedRequests()`. `e2e/support/stack.ts`: `login(page, user, { signInAgeSeconds = 0 })`
(posts `/__e2e/login`, opens `/`, the fake IdP signs the user in at once; a journey that must meet "Confirm it is you" passes
`signInAgeSeconds: 3600`, and the step-up link then signs the same user in again with a fresh `auth_time`). `e2e/a11y.spec.ts` calls
`resetApi()` and `useFixtures(ALL_FIXTURES)`, then iterates `NAVIGATION`: for each row it signs in as `userFor(row)`, opens `example`,
waits for exactly one `h1`, runs `new AxeBuilder({ page }).withTags(["wcag2a","wcag2aa","wcag21a","wcag21aa","wcag22aa"])`
and expects no violations; a row whose page has no fixtures yet renders `Placeholder`, which passes. `e2e/support/keyboard.ts`: `tabTo(page, locator, max = 60)` presses Tab until the locator has
focus and throws listing the focus trail; `expectVisibleFocus(locator)` asserts a non-`none` outline or box-shadow;
`press(page, "Enter")`. The Playwright `webServer` starts `e2e_stack` against `vite build --mode e2e` output. A page's journeys call `login`, `useFixtures` with the
fixtures of their own area and, where they must show that something was not sent, `recordedRequests()`.

**Image and compose.** `console/Dockerfile`: stage `web` on a pinned Node LTS image (`npm ci`, `npm run build`); stage
`server` on a pinned `python:3.12-slim`, with `uv` copied in from a pinned `ghcr.io/astral-sh/uv` image (`COPY --from=… /uv /usr/local/bin/uv`) so that `uv sync --frozen --no-dev` runs in `console/server` (`uvicorn` is one of its dependencies); copy `src`, copy the web `dist` to
`/srv/aep-console/web`; non-root user; `EXPOSE 3100` (the internal port is not exposed); `CMD ["python", "-m", "aep_console.main"]`. Verify every tag by pulling it, as WP-0.2 does. Service in `deploy/compose/aep.yml`:

```yaml
  console-valkey:                       # the console's own session store, not the platform's valkey
    image: <the image and tag of the valkey service>
    command: ["valkey-server", "--save", "", "--appendonly", "no"]   # no persistence; no ports: entry
    healthcheck:
      test: ["CMD", "valkey-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 12

  aep-console:
    build: { context: ., dockerfile: console/Dockerfile }   # the repository root: the client is a path dependency (below)
    environment:
      APP_ENV: dev
      AEP_CONSOLE_PUBLIC_URL: http://localhost:${CONSOLE_PORT:-3100}
      AEP_CONSOLE_API_URL: http://aep-api:8100
      AEP_CONSOLE_OIDC_ISSUER: http://localhost:${KEYCLOAK_PORT:-8180}/realms/aep
      AEP_CONSOLE_OIDC_BACKCHANNEL_URL: http://keycloak:8080/realms/aep
      AEP_CONSOLE_OIDC_CLIENT_ID: aep-console
      AEP_CONSOLE_OIDC_CLIENT_SECRET: ${AEP_CONSOLE_OIDC_CLIENT_SECRET:-aep-console-dev-secret}
      AEP_CONSOLE_VALKEY_URL: redis://console-valkey:6379/0
      AEP_CONSOLE_INTERNAL_PORT: "9100"
      AEP_CONSOLE_LINKS_FILE: /etc/aep-console/links.yaml
    volumes: ["./deploy/console/links.yaml:/etc/aep-console/links.yaml:ro"]
    ports: ["${CONSOLE_PORT:-3100}:3100"]          # only the public port; 9100 is not published
    depends_on:
      aep-api: { condition: service_healthy }
      keycloak: { condition: service_healthy }
      console-valkey: { condition: service_healthy }
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9100/healthz').read()"]
      interval: 10s
      timeout: 3s
      retries: 12
```

The default `aep-console-dev-secret` is the client secret in `deploy/keycloak/aep-realm.json`; `test_dev_secret_matches_the_realm`
reads the realm file, the default in `deploy/compose/aep.yml` and the line in `.env.example`. The console does not share the platform's
Valkey: a taken-over console must not be able to read or poison the platform's caches and rate-limit counters, and losing `console-valkey`
signs everyone out of the console and affects nothing else. `make console-dev` runs the server on port 3101 (`uvicorn --reload`, public URL
`http://localhost:3100`, API `http://localhost:8100`, back-channel `http://localhost:8180/realms/aep`, internal port 9101), a throw-away
Valkey of the same image (`docker run --rm -p 6390:6379`, `AEP_CONSOLE_VALKEY_URL=redis://localhost:6390/0`) and Vite on 3100; stop the
`aep-console` service first.

### Tests

`console/server/tests/unit/test_return_to.py` — one case per row, each asserting `safe_return_to(value)`:

| Value | Result |
|---|---|
| `/ask`, `/approvals/appr_1`, `/review/answers?x=1#y` | unchanged |
| `` (empty), `ask`, ` /ask` | `/` |
| `//evil.example`, `/a//b`, `/%2F/evil` | `/` |
| `/\evil.example`, `\evil`, `/a\b`, `/%5Cevil` | `/` |
| `https://evil.example/`, `javascript:alert(1)`, `data:text/html,x` | `/` |
| `/ask\n`, `/ask\x00`, `/ask\t` | `/` |
| `/auth/login`, `/auth/callback?x=1` | `/` (a return into the sign-in loop) |

`test_settings.py`: `test_defaults`; `test_http_public_url_refused_outside_dev_and_test`; `test_http_public_url_allowed_in_dev_and_test`;
`test_cookie_names_dev_and_prod` (`aep_console`/`aep_console_login` and no `Secure` in dev with `http://`; `__Host-` names and
`Secure` otherwise); `test_session_key_required_outside_dev_and_test`; `test_session_key_must_be_32_bytes`;
`test_client_secret_required`; `test_idle_and_max_ranges`; `test_session_key_generated_in_test`.

`test_login_flow.py`: `test_login_redirect_has_pkce_s256_state_nonce_and_the_exact_scope`;
`test_transaction_cookie_is_lax_httponly_max_age_600`; `test_login_record_is_stored_with_the_hash_of_the_cookie_value`;
`test_callback_state_mismatch` (unknown state → 400, `state_mismatch`); `test_callback_without_the_transaction_cookie`;
`test_callback_with_another_browsers_cookie`; `test_callback_replayed_state_is_refused` (second use of the same state);
`test_callback_nonce_mismatch` (`id_token_invalid`); `test_callback_wrong_issuer`; `test_callback_wrong_audience`;
`test_callback_expired_id_token`; `test_callback_bad_signature`; `test_callback_token_endpoint_error` (`token_error`, 502);
`test_callback_happy_path_sets_a_strict_session_cookie_and_clears_the_transaction_cookie`;
`test_callback_redirects_to_a_validated_return_to`; `test_two_tabs_sign_in_both_succeed` (a second `GET /auth/login` while the transaction cookie is valid reuses its value; both callbacks succeed); `test_session_cookie_attributes_in_https_mode`;
`test_tokens_are_stored_encrypted` (the raw Valkey value contains none of the three token strings);
`test_login_counters`.

`test_csrf_origin.py`: `test_non_get_without_a_session_is_401`; `test_missing_csrf_header_is_403`;
`test_wrong_csrf_header_is_403`; `test_csrf_compare_is_constant_time` (spy on `hmac.compare_digest`);
`test_wrong_origin_is_403`; `test_missing_origin_is_403`; `test_origin_null_is_403`;
`test_origin_of_the_public_url_passes`; `test_get_needs_neither_header`; `test_logout_is_checked_too`;
`test_backchannel_logout_and_csp_report_are_exempt`;
`test_s86_a_change_without_the_csrf_header_or_with_a_foreign_origin_is_refused_and_nothing_is_forwarded` (both
variants; `FakeApi.requests` is empty).

`test_refresh.py`: `test_token_near_expiry_is_refreshed_before_the_call`; `test_fresh_token_is_not_refreshed`;
`test_two_concurrent_calls_refresh_once` (`asyncio.gather` of two calls; `idp.refresh_calls == 1`, both calls
forwarded with the new token; the IdP delays 200 ms so the second waits on the lock); `test_a_rotated_refresh_token_is_stored`;
`test_refresh_refused_ends_the_session` (`401 session.expired`, session key gone, nothing forwarded);
`test_refresh_network_error_keeps_the_session_and_answers_502`; `test_lock_is_released_after_an_error`; `test_lock_timeout_is_503_session_busy_and_no_second_refresh` (the holder is held for 6 s; the second call gets `503 session.busy`, `idp.refresh_calls == 1`).

`test_sessions.py`: `test_idle_expiry` (clock +1801 s with no use → `401 session.expired`); `test_use_resets_idle`; `test_background_calls_do_not_extend_idle_time` (a call with `X-AEP-Background: 1` at +1000 s leaves the session to end at the idle limit from the last ordinary call; the header is not forwarded);
`test_absolute_expiry_whatever_the_use` (use every 600 s until 28 801 s); `test_ttl_never_past_the_absolute_limit`;
`test_auth_session_does_not_reset_idle`; `test_tampered_ciphertext_is_no_session`; `test_wrong_key_is_no_session`;
`test_session_id_is_32_random_bytes_and_only_its_hash_is_stored`; `test_sessions_active_gauge`.

`test_step_up.py`: `test_step_up_needs_a_session`; `test_authorize_request_carries_max_age`; `test_success_replaces_tokens_and_auth_time_keeps_the_session_id`;
`test_different_subject_destroys_the_session_and_is_403` (`subject_changed`; the old cookie is dead);
`test_old_auth_time_is_403_too_old`; `test_missing_auth_time_is_403`; `test_max_age_out_of_range_is_400`; `test_callback_finds_the_session_by_the_stored_hash_without_the_session_cookie`; `test_callback_still_needs_the_transaction_cookie`;
`test_step_up_counters`.

`test_backchannel_logout.py`: `test_by_sid_deletes_every_session_of_that_sid_only`; `test_by_sub_when_no_sid`;
`test_sid_wins_over_sub`; `test_bad_signature`; `test_wrong_audience`; `test_wrong_issuer`; `test_missing_events_claim`;
`test_nonce_present_is_refused`; `test_neither_sid_nor_sub`; `test_unknown_sid_is_200`; `test_needs_no_session_or_csrf`;
`test_the_deleted_session_then_answers_401`; `test_a_repeated_jti_is_ignored_for_ten_minutes`.

`test_proxy.py`: `test_adds_the_bearer_and_drops_the_cookie`; `test_forwards_only_the_listed_request_headers` (`Accept-Language` included); `test_x_request_id_is_returned`; `test_last_event_id_is_forwarded_to_the_event_stream`;
`test_method_query_and_body_are_forwarded` (including a body streamed in chunks); `test_returns_status_and_only_the_listed_headers`;
`test_platform_401_step_up_passes_through_with_its_challenge`; `test_health_metrics_and_well_known_are_not_forwarded`;
`test_refused_paths_are_400` (`..`, `%2f`, `%2F`, `%5c`, `%3f`, `%23`, `%00`, a backslash; nothing is forwarded); `test_raw_path_is_forwarded_without_decoding` (`/api/v1/capabilities/a%20b` reaches the fake API as `a%20b`);
`test_event_stream_is_not_buffered` (the first chunk arrives while the fake API waits on its gate);
`test_event_stream_headers`; `test_proxy_histogram_has_method_and_status_class`; `test_no_session_is_401`.

`test_headers.py`: `test_full_header_set_on_every_route` (parametrised over `/`, `/auth/session`, `/auth/login`,
`/api/v1/me`, `/console/config`, `/csp-report`, a static asset, `index.html`); `test_headers_on_errors` (404, 405, 400, 401,
403, and a forced `500` from a route that raises); `test_headers_on_static_files_and_missing_files`;
`test_referrer_policy_is_same_origin`; `test_hsts_only_with_an_https_public_url`; `test_no_store_on_api_auth_and_console_but_not_on_assets`;
`test_csp_string_is_exact_and_has_no_unsafe_inline_eval_or_foreign_host`.

`test_static.py`: `test_index_for_any_path_without_a_file`; `test_a_capability_id_with_dots_gets_the_index` (`/capabilities/collections.metrics.query`);
`test_hashed_asset_cached_for_a_year`; `test_index_never_cached`; `test_missing_file_with_a_listed_extension_is_404`; `test_missing_asset_under_assets_is_404`;
`test_traversal_is_refused`; `test_unknown_api_path_is_404_json_not_index`; `test_post_to_static_is_405`; `test_healthz_and_metrics_paths_on_the_public_port_are_the_index`.

`test_links.py`: `test_valid_file_loads`; one case each that stops the server — `test_duplicate_id`, `test_relative_url`,
`test_non_http_url`, `test_unknown_placeholder`, `test_context_does_not_supply_the_placeholder`, `test_missing_permission_key`,
`test_unknown_key`, `test_bad_context`; `test_placeholder_in_scheme_or_host_stops_the_server`; `test_config_returns_only_links_the_caller_may_see`;
`test_config_filters_by_tenant`; `test_config_caches_me_for_60_seconds`; `test_dev_links_file_is_valid` (it holds the entry `collections-portal`).

`test_metrics_and_csp_report.py`: `test_five_metrics_exist`; `test_csp_report_with_a_session_counts_session_yes`;
`test_csp_report_without_a_session_counts_session_no_and_answers_204`; `test_csp_report_is_limited_to_ten_a_minute_per_session`;
`test_unknown_directive_is_other`; `test_oversize_report_is_413`; `test_report_stores_nothing`; `test_healthz_and_metrics_answer_on_the_internal_port`;
`test_compose_publishes_only_the_public_port` (reads `deploy/compose/aep.yml`); `test_compose_console_uses_its_own_valkey` (the URL's host is `console-valkey`, the service has no `ports:`).

`test_no_token_leaves_the_server.py`: `test_no_route_returns_a_token` (every route, signed in and not, including `/auth/session`,
`/console/config`, errors; no response body or header — `Set-Cookie` apart — contains the access token's or the refresh
token's value, and the ID token appears only in the `redirect` field of `POST /auth/logout`); the autouse
`no_token_in_any_body` fixture repeats the grep over every response body recorded in **every** test of the suite;
`test_tokens_never_appear_in_logs` (capture the log records of a whole login, call and logout); `test_access_log_never_carries_the_query_string`;
`test_dev_secret_matches_the_realm`; `test_aep_console_does_not_import_or_depend_on_aep`; `test_dev_users_match_the_realm_and_the_documents`;
`test_fake_api_answers_me_for_the_user_of_the_token`; `test_fake_idp_signs_the_same_user_in_again_with_fresh_auth_time_on_max_age`;
`test_fake_api_without_a_fixture_is_404_not_found` (in `console/server/tests/unit/test_fakes.py`).

Web (Vitest), `console/web/src/`:

| File | Cases |
|---|---|
| `api/client.test.ts` | `test_adds_the_csrf_header_on_post_and_not_on_get`; `test_sends_cookies_same_origin`; `test_never_sets_authorization`; `test_session_none_navigates_to_login_with_return_to`; `test_session_expired_navigates_the_same_way`; `test_step_up_error_sets_the_gate_and_carries_max_age`; `test_problem_details_parsed` (including `details` and `Retry-After`); `test_console_error_shape_parsed`; `test_nothing_is_replayed_after_a_401`; `test_apicall_returns_the_status_so_200_and_202_differ`; `test_204_has_no_data`; `test_apiblob_returns_the_body_unparsed`; `test_if_match_and_idempotency_key_are_sent`; `test_background_option_sets_x_aep_background_and_nothing_else_does` |
| `auth/useMe.test.tsx`, `auth/permissions.test.ts` | `useMe` returns the body as received and the shell shows nothing until it resolves; a refused `GET /v1/me` shows `Refusal`; `can` with an exact permission, a covering wildcard and a near miss (`platform.knowledge.review` against `platform.knowledge.ingest`) |
| `app/links.test.ts` | `expandLink` encodes each value; returns `null` for a missing value and for a value `.` or `..` where it would be a whole path segment; `linksFor` keeps one context; `hostOf` |
| `lib/download.test.ts` | `saveBlob` creates, clicks and revokes an object URL |
| `test/support.test.tsx` | `fakeFetch` fails the test on an unrouted call; `renderPage` gives `meOf("olga")` the permissions of `dev_users.json` |
| `auth/useSession.test.tsx` | signed in; signed out navigates; a 500 shows a retry and does not navigate; `needsStepUp` cases (fresh, exactly at the limit, past it, no `auth_time`) |
| `auth/StepUpGate.test.tsx` | children when fresh; the words "Confirm it is you" and the link `/auth/step-up?max_age=900&return_to=…` when old |
| `app/navigation.test.ts` | `test_navigation_rows_match_the_table_of_addresses`; `test_visible_rows_for_each_development_user` (the nine users of `dev_users.json`; `olga` sees Quality and My work, Ask and Approvals, and no Review, Requests, Audit, Access, Settings, Changes, Outcomes or Operations); `test_bindings_row_needs_access_admin_only`; `test_operator_rows_absent_for_a_tenant_plane`; `test_feature_flag_hides_the_answers_rows`; `test_every_row_has_a_route` |
| `components/Refusal.test.tsx` | The code is shown; `permission.missing` names who can grant it; unknown code gets the generic sentence; the step-up code renders the gate |
| `components/Share.test.tsx` | Value with interval and `n`; interval without `n`; `value` null and `n` 0 read "no figure yet"; the type refuses a value with no interval (`// @ts-expect-error`) |
| `render/Markdown.test.tsx` | `test_marker_becomes_an_in_page_link_only_within_the_citation_count`; `test_marker_stays_text_without_the_citations_prop`; `test_image_is_text_and_no_img_element`; `test_raw_html_tag_is_shown_as_text`; `test_link_shows_the_host_and_opens_in_a_new_context_with_noopener`; `test_javascript_link_is_text`; `test_relative_link_is_text`; `test_bare_url_is_not_a_link`; `test_script_and_iframe_never_rendered`; `test_removed_notice_for_each_marker_and_for_the_warning` |
| `render/PlainText.test.tsx`, `render/csv.test.ts` | Markup stays text; cells starting `=`, `+`, `-`, `@`, tab, CR are prefixed; quotes and commas escaped |
| `render/source-rules.test.ts` | `test_source_has_none_of_the_banned_constructs` — greps `src/**/*.{ts,tsx}` for the list above (the test file and `eslint.config.js` excluded) |
| `messages/messages.test.ts` | Every value non-empty, no placeholder text, every key used (grep) |
| `pages/MyWork.test.tsx` | Rows per queue with the words; `capped` text; zero says "Nothing waiting"; refetch interval 60 000 and not in the background; the first load is an ordinary call and a refresh carries `X-AEP-Background: 1`; a refusal shows `Refusal`; the "Ask the assistant" link |
| `build.test.ts` | After `vite build` (production mode): `dist` contains no `__render`, no `eval(`, no inline `<script>` in `index.html`, and no `data:` URL in the built CSS (`assetsInlineLimit: 0`) |

Every Playwright journey and the accessibility harness import `test` from `e2e/support/test.ts` and fail on any `securitypolicyviolation` event.

Playwright, `console/web/e2e/`: `a11y.spec.ts` — `every route in the navigation table has no axe violation at WCAG 2.2 AA`;
`my-work.keyboard.spec.ts` — `my work can be used from the keyboard alone` (Tab to the skip link, to the navigation, to the
first queue link, Enter, the URL changes, focus is visible at each stop);
`renderer.spec.ts` — `test_s87_an_answer_with_an_image_link_and_a_raw_tag_makes_no_request_and_no_csp_report`: the
`/__render` page is given the text `![x](https://evil.example/a.png)` and `<img src=https://evil.example/b.png>` through a
fixture of `GET /v1/__harness/answer`; the test registers `page.on("request")` and `page.on("console")`, asserts no request to
`evil.example`, the second string visible as text, the image as "Image not shown", and — after a pause of 500 ms — that
`aep_console_csp_violations_total` is 0 on the stack's `/metrics` (read on the internal port, 9110) and that no `securitypolicyviolation` event was
recorded (`page.evaluate` listener installed with `addInitScript`).
`session.spec.ts` — `a change from the browser passes the origin check`: alice signs in, opens `/__render`, presses "Send a test change", and the fake API
recorded a `POST` whose `Origin` equals the page's origin and whose answer was `200`; then she presses Sign out from the keyboard and `POST /auth/logout`
answers `200` (the header set, `Referrer-Policy: same-origin` among it, and the Origin check work together); `a page left untouched is signed out at the idle limit`:
the stack runs with `AEP_CONSOLE_SESSION_IDLE_S=300`; alice signs in and opens *My work*; the journey touches nothing, advances the console's clock by 301 s
through `POST /__e2e/clock`, waits for the page's next refresh, and the browser lands on the sign-in redirect (the refresh is a background call and did not keep the
session alive). `guard.spec.ts` — `the guard fails a journey that provokes a violation` (marked `test.fail()`: a page that injects an inline script is caught by the fixture).

### Acceptance

Everything below runs on what exists: the real stack with `sample_pack` and the seeded users. The links file lists the collections portal, which is built
later (WP-9.6); no step opens it. Part A is accepted with the first command and the `curl` steps, part B with the `console/web` commands and the browser.

```bash
cd console/server && uv sync && uv run pytest && uv run lint-imports && uv run mypy --strict src               # part A
cd ../web && npm ci && npm run lint && npm run typecheck && npm test -- --run && npm run build                  # part B
npx playwright install chromium && npm run test:e2e                      # a11y, keyboard, S87, session, guard
make aep-clients-check                                                   # the generated client equals what the committed description produces
make aep-up && make console-build
open http://localhost:3100                                               # redirected to Keycloak; sign in as alice / password; My work lists her queues
curl -sI http://localhost:3100/ | grep -i -E 'content-security-policy|x-frame-options|referrer-policy'   # referrer-policy: same-origin
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://localhost:3100/api/v1/requests   # 401 (no session); with a session and no header, 403
docker compose --project-directory . -f deploy/compose/aep.yml exec aep-console python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9100/metrics').read().decode())" | grep aep_console_logins_total   # ok counted; the public port serves no /metrics
# in the browser: press Sign out; the page returns to the sign-in. A page left open for the idle limit (1800 s by default) is signed out: proved by session.spec.ts with the limit at 300 s.
```

### Out of scope

Any page other than *My work* and the placeholder (WP-11.4 to WP-11.8); the Kubernetes deployment (WP-10.2);
proof of possession (WP-10.4); changing the realm (WP-0.2); `EventSource` handling (WP-11.4); translation; a mobile
layout; refusing decisions from tokens issued to a browser-only client; anything that lets an access or refresh token reach the browser.

### Pitfalls

- `SameSite=Strict` means the session cookie is absent on the first navigation that arrives from another site, such as
  the link in a notification. The shell is static and `GET /auth/session` from the loaded page carries the cookie, so
  never make `index.html` or any static file depend on the session.
- The sign-in transaction cookie is `Lax`. With `Strict` the browser does not send it on the redirect back from the
  identity provider and every login fails at the state check.
- `__Host-` cookies need `Secure`, `Path=/` and no `Domain`; over `http://localhost` the browser would drop them, hence
  the development names. Do not set `Domain` "to share with a sub-domain".
- Do not buffer: no `response.read()` and no `StreamingResponse` over a list in the proxy, no compression middleware, and
  no proxy in front (the Vite development proxy and a production ingress) that buffers `text/event-stream`.
- Never log a token, a cookie or an authorization header, not even at `DEBUG`; log the session's hash prefix and the
  subject. The `Authorization` header you build must not reach an exception message.
- Never log a query string. The sign-in callback carries the authorization `code` and `state` in its query, and a
  call a client gets wrong can carry a token there: the server's own access log is off (`--no-access-log`, or
  `access_log=False` where the server is started from Python) and the one access line the console writes holds the
  method, the path without its query, the status and the duration — the rule the platform's API follows since
  WP-1.1 (02 §5). `test_access_log_never_carries_the_query_string` covers a login, a callback and a proxied call.
- The policy has no `'unsafe-inline'` and no `'unsafe-eval'`. A component that writes a `<style>` element or a `style="…"`
  string, or uses `eval`, is replaced. React's `style={{ … }}` prop sets properties through the CSSOM and is allowed.
  With `require-trusted-types-for 'script'`, any library that assigns a string to `innerHTML` fails in the browser, which
  the e2e CSP count catches.
- Compare the CSRF value with `hmac.compare_digest`, not `==`; check `Origin` against the origin of the public URL, not
  against the `Host` header, which a client controls.
- The Origin check means development must use one origin: the browser talks to Vite on 3100 and Vite forwards to the
  server on 3101 with the `Origin` header untouched. Back-channel logout (`http://aep-console:3100/…` in the realm) does not
  reach a server on the host, so test it with the fake provider.
- A session id is a bearer credential: store only its SHA-256; do not put it in a URL, a log line or a metric label.
- Refreshing under a lock is not optional. Two parallel page calls that both spend one rotating refresh token make the
  identity provider revoke the family and log the person out.
- Polling by *My work* every 60 seconds is a background call (`X-AEP-Background: 1`) and does not extend the idle time: a page left open and
  untouched is signed out at the idle limit. Set the header on every call a timer makes and on none that a person's action causes; it is no
  security boundary.
- `Referrer-Policy` is `same-origin`. Under `no-referrer` Chromium sends `Origin: null` on a same-origin `POST`, the Origin check refuses it, and
  every change fails. The journey `a change from the browser passes the origin check` is the guard.
- Serve `/healthz` and `/metrics` only on the internal port and never publish it: on the public port they would be reachable by anyone who can
  reach the console.
- The console's Valkey is its own (`console-valkey`). Pointing it at the platform's Valkey would let a taken-over console read and poison the
  platform's caches and rate-limit counters.
- A static file is decided by its place (`/assets/`) or a listed extension, not by "has a dot": capability ids contain dots.
- Substitute link placeholders in the browser with `encodeURIComponent`; the server returns templates and never
  builds a URL from a value it did not validate.
- The generated client (`clients/typescript`, WP-8.4) is committed. Do not edit it by hand and do not import types from `aep`.
- `plane` is `operator` only for a caller whose effective permissions include an operator permission, so in the local stack `alice` is on the tenant plane and `carol` and `frank` on the operator's, though all are members of `acme`. The header says "Operator" when `plane` is `operator` and shows the tenant's name otherwise; do not derive it from the tenant id.

---

## WP-11.4 — Ask and Approvals

**Goal.** The pages where a person asks the assistant, confirms what it is about to do, and where an approver decides: the console's *Ask* (with the
list of conversations and a capability's card) and *Approvals* (a list and one record at its own address), every journey usable from the keyboard.
**Size.** L · **Depends on.** WP-11.3
**Read first.** deep-dives/09-one-console.md (Ask, Approvals, the rules every page obeys, the renderer); decisions/ADR-026-one-console.md; 04 §9.9
(the console); 02 §5.1, §5.2 (`RequestResult`, `citations`, `artifacts`, `warnings`), §5.4, §5.5, §5.7, §5.9, §5.10, §5.11 (`QualityWeek` and `Share`, for the capability card), §11.6 (the `query` output only),
§13.2–§13.4, §13.7, §14.3 (`Citation`); 04 §2.4 (development users); usecases/01 (T01–T05 and T19: the questions and the governed write these pages are checked against); usecases/02 §1.2; then, from WP-11.3: `console/web/src/api/client.ts`,
`console/web/src/render/`, `console/web/src/components/Refusal.tsx`, `console/web/src/auth/StepUpGate.tsx`, `console/web/src/auth/useMe.ts`,
`console/web/src/lib/download.ts`, `console/web/src/messages/en.ts`, `console/web/src/test/support.tsx`, `console/web/e2e/support/stack.ts`,
`console/web/e2e/support/keyboard.ts`.

### Deliverables

Every file named `<area>` below was created empty by WP-11.3 (`src/api/<area>.ts`, `src/app/routes/<area>.tsx`, `src/messages/<area>.ts`, `e2e/fixtures/<area>.ts`) and is filled here; nothing shared is edited.

| File | Content |
|---|---|
| `console/web/src/api/ask.ts` | One function per endpoint: `createRequest` (`POST /v1/requests`), `getRequest` (`GET /v1/requests/{request_id}`), `putFeedback` (`PUT /v1/requests/{request_id}/feedback`), `listConversations` (`GET /v1/conversations`), `getConversation` (`GET /v1/conversations/{id}`), `listMessages` (`GET /v1/conversations/{id}/messages`), `deleteConversation` (`DELETE /v1/conversations/{id}`), `getCapability` (`GET /v1/capabilities/{capability_id}`), `getFailureModes` (`GET /v1/admin/quality/failure-modes?capability=`), `getCapabilityQuality` (`GET /v1/admin/quality/summary?capability=&weeks=4`), `startProposal` (a `createRequest` with `invoke: { proposal_id }` only) |
| `console/web/src/api/approvals.ts` | `listApprovals` (`GET /v1/approvals`), `getApproval` (`GET /v1/approvals/{approval_id}`), `confirmApproval` (`POST /v1/approvals/{approval_id}/confirmation`), `decideApproval` (`POST /v1/approvals/{approval_id}/decision`) |
| `console/web/src/hooks/useRequestEvents.ts` | Follows `/api/v1/requests/{request_id}/events` with the browser's `EventSource`; returns the events seen and a `done` flag; closes the source at a terminal event |
| `console/web/src/pages/ask/AskPage.tsx` | Routes `/ask` and `/ask/c/:conversationId`: the conversation, the message box, the list of conversations beside it |
| `console/web/src/pages/ask/ConversationList.tsx` | The caller's conversations; open, start a new one, delete |
| `console/web/src/pages/ask/CapabilityPage.tsx` | Route `/capabilities/:capabilityId`: a capability's card |
| `console/web/src/pages/approvals/ApprovalsPage.tsx` | Route `/approvals`: two tabs, a list each |
| `console/web/src/pages/approvals/ApprovalPage.tsx` | Route `/approvals/:approvalId`: one record, the evidence, the decision |
| `console/web/src/components/ask/` | `Composer`, `ProgressLine`, `AnswerCard`, `Interpretation`, `VerifiedMark`, `ArtifactTable`, `Citations`, `ClarificationOptions`, `SuggestedQuestions`, `FeedbackButtons`, `HowAnswered`, `ApprovalPendingNotice`, `ConfirmationCard`, `ProposedActions` |
| `console/web/src/components/approvals/` | `PayloadTable`, `EvidenceTable`, `DecisionForm`, `DecisionsSoFar` |
| `console/web/src/app/routes/ask.tsx`, `routes/approvals.tsx` | The element of each of the five routes above, in place of `Placeholder` (WP-11.3's `navigation.ts` already holds their rows and permissions: none for Ask and Approvals — a requester sees their own approvals; the *Assigned to me* tab is shown to holders of `platform.approvals.decide`) |
| `console/web/src/messages/ask.ts`, `messages/approvals.ts` | Keys under `ask.*`, `capability.*` and `approvals.*` for every text of the pages |
| `console/web/e2e/ask.spec.ts`, `console/web/e2e/approvals.spec.ts` | Journeys below |
| `console/web/e2e/fixtures/ask.ts`, `console/web/e2e/fixtures/approvals.ts` | `FIXTURES` of the fake platform API (WP-11.3) per endpoint: the recorded results the journeys and the accessibility check need — `/ask`, `/ask/c/conv_fixture`, `/capabilities/collections.metrics.query`, `/approvals`, `/approvals/apr_fixture` — (`ALL_FIXTURES` already collects them) |
| Tests beside each file | Below |

### Specification notes

- **Common to every page here.** One `h1`. Text of the console is a key of `messages/en.ts`. Text the platform wrote goes through `Markdown` (only
  `output.text`, a part's `text`, `output.interpretation`) or `PlainText` (everything else) — never as markup. A platform refusal is shown with
  `Refusal` (the code, a sentence, and for `permission.missing` who grants it); no page is ever blank on an error. No page reads, stores or prints an
  access or refresh token: there is none in the browser (the ID token leaves the server once, in the sign-out address). `payload_hash` is sent exactly as received and never computed (rule 10).
- **Ask — the page.** `/ask` is an empty conversation; `/ask/c/{conversation_id}` opens an existing one. On `/ask/c/{id}` the page fetches
  `GET /v1/conversations/{id}` (metadata and `PendingClarification`) and `GET /v1/conversations/{id}/messages?limit=50` once, and shows the messages
  oldest first: the user's text through `PlainText`, the assistant's text through `Markdown`. A message that carries a `request_id` has a button "Show
  how this was answered" that fetches `GET /v1/requests/{request_id}` only when pressed and renders the result with `AnswerCard`. A `404` shows "This
  conversation is not available to you" with a link to `/ask`.
- **The message box.** `Composer`: a labelled textarea (1–4000 characters after trimming; the button is disabled with the reason in words when empty
  or too long) and "Send". A message typed as "confirm" or "cancel" is sent like any other: the platform treats it as the decision when a confirmation
  is waiting (02 §13.4); the box shows the hint "While a confirmation is waiting, typing confirm or cancel also works" only then. Enter sends,
  Shift+Enter adds a line.
- **Sending.** `createRequest` sends `POST /v1/requests` with
  `{ "conversation_id": <id or null>, "input": { "text" }, "channel": "console", "locale": "en", "timezone": <Intl timezone> }` and a new
  `Idempotency-Key` per message (the same key when the same message is resent after a network error). `channel` is `"console"` on every request the
  console makes, including `invoke` (a pressed suggestion, a proposal). A new conversation is created by sending `conversation_id: null`; when the
  answer arrives the address becomes `/ask/c/{conversation_id}` (replace, not push). `200` renders the result at once. `202`
  (`{ request_id, status, status_url, events_url }`) opens the event stream with `useRequestEvents(request_id)` and shows `ProgressLine` (an
  `aria-live="polite"` line built from `routing.decided`, `plan.validated` and `task.status_changed` events, in the words of the message file) until a
  terminal event, then calls `getRequest`. The hook closes the source at `request.completed` and `request.failed`, and also at
  `confirmation.requested` and `approval.requested` (then the result is fetched and shows the card or the notice); it never lets `EventSource`
  reconnect after a terminal event; events are de-duplicated by `event_id`, so a repeat never shows an event twice; the browser's automatic reconnect sends its own `Last-Event-ID`, which the console's proxy forwards, and the
  platform resumes after that event (02 §5.4) — the de-duplication is a safeguard. `output.delta` is ignored: the text comes from the fetched result. A `202` is not only for a write that waits for a person: an
  inline read that outlasts `AEP_SYNC_TIMEOUT_S` is answered `202` too and keeps running (02 §5.1), so the page follows every `202` the same way and
  never shows a slow read as an error. After a confirmation or a clarification the page follows again until the next terminal event.
- **Errors on send.** `request.invalid` (422): the sentence, text kept in the box. `rate_limit.exceeded` and `budget.exhausted` (429): "Too many
  requests" / "The budget for this period is used", with `Retry-After` when sent; text kept. `auth.subject_locked`, `auth.tenant_suspended`,
  `policy.denied`, `workflow.durable_engine_unavailable`, `internal.error`: `Refusal`. A `refused` result or a `failed` result carries `error`
  (`ErrorInfo`): its `message` and `code` through `Refusal`, never a stack or a detail object.
- **What an answer shows.** `AnswerCard(result)` for a `completed` result, in this order, each part of a compound result (`output.parts`, 02 §5.2) in
  its own card with its own citations, artifacts and interpretation:
  1. `Understood as`: the intent (`routing.intent_title`; the id `routing.intent` only when the title is null) and the
     entity labels (`routing.entities[*].label`) next to the answer and never behind a click (02 §5.2).
  2. The answer text through `Markdown` with `citations={output.citations.length}` (the prop of WP-11.3): markers `[n]` link to the numbered source
     below. `Markdown` is given `warnings={output.warnings}` and itself shows "Some content was removed from this answer." under the text when
     `output.warnings` holds `content_removed`.
  3. `Interpretation`: `output.interpretation` through `Markdown`, directly under the text, always visible. For a retrieval answer it reads
     `Searched for: "…"` and is shown only when the platform set it (the question was rewritten).
  4. For a metric answer: `VerifiedMark` "Verified by <`verified.verified_by`> on <`verified.verified_at`>" when the table artifact's `data.verified`
     is set; "Data as of <`last_refresh_time`>"; a note "This table is partial" when `data.truncated` is true or the artifact's `warnings` hold
     `comparison_truncated` or `share_unavailable`. A person sees what was computed without opening anything.
  5. `ArtifactTable` for each artifact of `kind: "table"` (`data.columns[*].title`, `data.rows`): every cell as a text node, a "Download CSV" button
     through `csvDownload` (a cell beginning `=`, `+`, `-`, `@`, tab or carriage return is neutralised by it). A `kind: "json"` artifact is shown as
     text in a disclosure.
  6. When the artifact's data has `cannot_answer`, `SuggestedQuestions` shows its `suggestions` as buttons; pressing one sends that text as the next
     message in the same conversation.
  7. `Citations`, anchor `id="citation-{marker}"` each, an ordered list: title (`PlainText`), `heading_path` as the section, `page` when present,
     "updated <`source_updated_at`>" when present, an "Approved answer" badge when `kind` is `approved_answer`, and `quote` set as a quotation
     (`<blockquote>` of text nodes). A `uri` is shown as text, never as a link.
  8. A muted note for each other warning, in words: `partial_answer` ("Only part of the question could be answered from the sources"),
     `ungrounded_numbers`, `limit_exceeded`, `degraded_classification`, `compound_answer`, `outcome_unknown` ("A step may or may not have changed the
     system of record. Do not repeat it."). An unknown warning shows its code.
  9. `FeedbackButtons`: thumbs up and down on every completed answer, `PUT /v1/requests/{request_id}/feedback` with
     `{ "rating", "reason"?, "comment"? }`; a down rating asks for a reason from `wrong_understanding | wrong_answer | incomplete | too_slow | other`
     (none pre-selected, optional) and an optional comment (≤ 500 characters); `204` shows "Thank you"; a second call replaces the first. This is what
     feeds the review queue. `404` ("not your request") shows `Refusal`.
  10. `HowAnswered`: a collapsible panel with intent, the capability (a link to `/capabilities/{capability_id}`), `capability_version`,
      `execution_mode`, and for a metric answer the executed query (`data.query`, as text in a `<pre>`).
- **Clarification.** A `waiting_input` result renders `clarification.question` (`PlainText`) and `ClarificationOptions`: one button per `options`
  entry that sends the option as the next message in the same conversation.
- **Approval pending.** A result with `approval` (status `waiting_approval`) renders `ApprovalPendingNotice`: "This needs approval by someone else",
  `approval.summary`, the expiry, and a link "Open the approval" to `/approvals/{approval.approval_id}` (React Router `Link`, same tab).
- **Confirmation card.** A result with `status = waiting_confirmation` renders `ConfirmationCard` from `result.confirmation`: `prompt` and `summary`,
  `consequences` as a list, the `payload` as a key-value table (`PlainText` cells), "Cannot be undone" when `reversible` is false (or the `undo` title
  otherwise), `later_steps` when present, "Then it goes to an approver" when `approval_follows`, a countdown to `expires_at` (an `aria-live="off"`
  timer with the time as text, updated each second), and two buttons, Confirm and Cancel, that call
  `confirmApproval(approval_id, { decision: "confirm" | "cancel", payload_hash })` with the hash as displayed. Both buttons are disabled once
  `expires_at` has passed ("This confirmation has lapsed") and while a call is in flight. Neither is focused or selected on arrival. After `200` the
  page follows the request again (`useRequestEvents`) to its next state. Errors: `approval.mismatch` ("What will run has changed since this was shown;
  ask again"), `confirmation.expired`, `conflict.state` ("Already decided"), `resource.not_found` (`Refusal`).
- **Proposed actions.** `output.proposed_actions` render as `ProposedActions`: one button per entry labelled with its `summary` (text; `title` as a
  heading line), the `arguments` in a disclosure as a key-value table, "based on untrusted content" when `tainted`, the expiry. Pressing one calls
  `startProposal(proposal_id)` (`invoke: { proposal_id }`, same conversation, `channel: "console"`) and disables that button; the new request is
  followed like any other (it will normally ask for confirmation). An expired proposal is disabled with "This suggestion has lapsed". The tests use recorded results.
- **The list of conversations.** `GET /v1/conversations?limit=20&cursor=` on entering `/ask`; "Show older" loads the next cursor. Each row: the title
  (`PlainText`; "Untitled conversation" when empty), last activity (`updated_at`), a link to `/ask/c/{conversation_id}`. "New conversation" goes to `/ask`. "Delete" asks "Delete
  this conversation and its messages now? This cannot be undone." (a dialog; focus on Cancel), then `DELETE` (`204`) and removes the row; when the
  open conversation is deleted the page goes to `/ask`. The list never fetches a conversation's messages.
- **A capability's card** (`/capabilities/{capability_id}`). `getCapability` once: title, description (`PlainText`), "Changes something" or "Only
  reads" from `side_effect`, `risk_tier` with the sentence of its tier (04 §6.1): R0 "Reads public or non-sensitive information; it needs only your permission."; R1 "Reads internal information you are authorised to see."; R2 "Makes a change that can be undone. You confirm it first, and some of these also need an approver."; R3 "Makes a high-impact change. It always needs an approver, and the person who asked cannot approve it."; for a tier the page does not know, the tier's code and no sentence (R4 is never run by the platform); `domain`. `404 resource.not_found` shows "This
  capability is not available to you" (the platform does not say whether it exists). For a caller holding `platform.quality.review`,
  `platform.audit.read` or `platform.insights.read` (from `useMe().permissions`) two more sections: *Failure modes* (`getFailureModes(capability_id)`:
  each `title` and `description` as text) and *Quality* (`getCapabilityQuality`: the newest row's `figure_4w` through `Share` with its interval,
  `objective`, `objective_state` in words — met, at risk, missed, or "no objective set" / "not yet known: the weeks are not all complete" — and "not
  complete" beside the figure when `complete_4w` is false). A `403` on either section shows `Refusal` inside the section only. Nobody else is shown
  these sections, and nothing is fetched for them.
- **Approvals — the list** (`/approvals`). Two tabs, in the tab order *Assigned to me* (only for holders of `platform.approvals.decide`; the default
  tab for them) and *Mine*. *Assigned to me* calls `GET /v1/approvals?scope=assigned&status=pending`; *Mine* calls
  `GET /v1/approvals?scope=mine&status=<s>`, with a labelled select for `s` (`awaiting_confirmation`, `pending`, `approved`, `rejected`, `expired`,
  `cancelled`; default `pending`). The tab and the status are read from the address (`?tab=mine&status=awaiting_confirmation`, the link of *My work*). A row shows what the list carries of the record's members (`title`, `action_summary`, `status`, `expires_at`, `created_at`; 02 §5.7 does not
  list the members, so a member the list omits is left out of the row, never fetched) and links to `/approvals/{approval_id}`; the list never fetches a record, because opening one is recorded (first view, 02 §13.5). Empty states: "Nothing is
  waiting for your decision." and "You have no requests in this state."
- **Approvals — one record** (`/approvals/{approval_id}`). `getApproval` once on opening (the first read by an eligible approver is recorded). `404`
  shows "This approval is not available to you" (it is not yours, or still waits for its requester). The page shows, all from the record, every value
  as `PlainText`: `title`, `action_summary`, `justification`, the exact `payload` as a key-value table (`PayloadTable`), `consequences`, the
  `evidence` as a second table (`EvidenceTable`: label, value; a value with `untrusted: true` carries the label "from untrusted content" and is plain
  text, never Markdown or a link), "Cannot be undone" when `reversible` is false or "Can be undone by: <`undo`>" otherwise, why approval was demanded
  (`policy_rule` in words, `route`), `later_steps`, the `taint_sources` ("This run used untrusted content from: …") when present, `requested_by`,
  `expires_at`, `status`, `payload_hash` (as received, in a `<code>`, for the person who wants to compare it).
- **Approvals — what is already decided.** `DecisionsSoFar` lists `decisions[]` (`approver_id`, `decision`, `comment`, `created_at`) when not empty,
  with "One more approval is needed" when `min_approvals` is greater than the number of approvals. Under dual control the second approver can see the
  first decision; the page says so and never hides it.
- **Approvals — the decision.** `DecisionForm` appears only when `status` is `pending` and the caller is not `requested_by`; otherwise the reason is
  said in words ("You asked for this action; someone else must decide", "Already decided: approved", "Waiting for the requester to confirm"). When the
  record has `step_up: true` the form is wrapped in `StepUpGate` using `recent_sign_in.approval_max_age_seconds` from `useMe()`: while the sign-in is
  too old the page shows "Confirm it is you" in place of the form. Inside the form: each `acknowledgements` entry as an unticked checkbox (nothing is
  pre-ticked, and no control ticks them all); a comment field; two buttons, Approve and Reject. Under the buttons, always visible, the sentence
  "Approving will: <`action_summary`>" followed by `consequences` as a list, in the platform's words. Approve is disabled until every box is ticked
  ("Tick every statement above to approve"). Reject is disabled until the comment has 3 characters after trimming ("Say why in at least three
  characters"). Both call `decideApproval(approval_id, { decision, comment, payload_hash, acknowledged })` with the hash of the record as fetched and,
  for approve, the ticked positions in order; a reject sends `acknowledged: []`. No keyboard shortcut decides.
- **Approvals — errors of the decision**: `approval.self_approval` ("You cannot approve your own request"), `approval.expired` ("This approval has
  lapsed"), `approval.mismatch` ("The action changed after you opened it. Open it again"; the page refetches), `approval.incomplete` ("A reason or an
  acknowledgement is missing"), `approval.not_authorized` ("You are not an approver for this request"), `conflict.state` ("Already decided"; refetch),
  `resource.not_found` (`Refusal`), and `auth.step_up_required`: the page shows "Confirm it is you" in place of the form, with the link to
  `/auth/step-up` (`StepUpGate` does this); what the person typed stays in the form's state and is never sent again by the page — the person presses
  the button again. After `200` the record is replaced by the response and the list queries are invalidated.
- **Notices.** A notification links to `/approvals/{approval_id}`; the route must open that address directly (a cold load with a session, or a sign-in
  first and then the page through `return_to`).

### Tests

Vitest and Testing Library, a `*.test.tsx` beside each file, against a fake `fetch` in the style of WP-11.3's tests. A test marked (refuses) is the
page's refusal test of rule 2.

`useRequestEvents.test.ts`: `delivers events in order`; `ignores a repeated event id`; `stops at a terminal event and closes the source`;
`stops at confirmation.requested`; `a dropped stream is reopened by the browser with its Last-Event-ID and no event is shown twice`;
`opens the same-origin address with the request id`.

`AskPage.test.tsx`: `renders completed answer with table and citations`; `sends channel console on every request`;
`a new conversation is sent with a null id and the address becomes its id`; `citation shows quote, section and updated date`;
`approved answer citation shows badge`; `marker links to its citation`; `partial answer shows note`;
`searched-for line shown when question was rewritten`; `shows interpretation and verified mark for a metric answer`;
`shows partial-table note when truncated`; `cannot-answer suggestions send the next message`; `thumbs down sends feedback with a reason`;
`clarification option sends follow-up in same conversation`; `202 follows the stream to completion`;
`a read answered 202 is followed to its answer, with no error shown`; `refusal shows the message without a stack`;
`approval-pending notice links to approvals`; `how-answered panel shows routing`; `model text with an image tag renders no image`;
`answer with content_removed shows the note`; `understood-as line is shown without opening anything`; `understood-as shows the intent title and the id only when the title is null`;
`compound answer renders each part with its own citations`; `message box is disabled when empty and names the reason`;
`typed confirm is sent as an ordinary message`; `csv download neutralises a formula cell`;
`a link in the answer shows its host and opens only on click`; `history shows earlier messages and fetches a result only on request`;
`a 429 keeps the typed text and says when to retry` (refuses); `a 404 conversation says it is not available to you` (refuses).

`ConversationList.test.tsx`: `lists conversations and loads older on request`; `list fetches no messages`; `delete asks first and removes the row`;
`deleting the open conversation goes to a new one`.

`CapabilityPage.test.tsx`: `shows title, description, risk tier and whether it changes anything`; `404 says it is not available to you` (refuses);
`failure modes and quality are shown to a reviewer only`; `quality figure shows its interval and says when four weeks are not complete`;
`a person without those permissions triggers no admin call`.

`ConfirmationCard.test.tsx`: `confirm sends displayed hash`; `cancel sends cancel`; `shows approver-follows note`;
`expired card disables both buttons`; `mismatch is explained`; `nothing is focused on arrival`. `ProposedActions.test.tsx`:
`button label is the platform summary`; `press posts proposal id only`; `tainted proposal is labelled`; `pressed button is disabled`;
`expired proposal is disabled with the reason`.

`ApprovalsPage.test.tsx`: `lists assigned approvals`; `assigned tab is absent without platform.approvals.decide`; `mine tab filters by status`; `tab and status are read from the address`;
`list fetches no record`; `empty state is said in words`; `a 403 shows the refusal with who can grant it` (refuses).

`ApprovalPage.test.tsx`: `opening fetches the record once`; `approve sends displayed payload hash`; `reject requires comment`;
`self-approval error is shown`; `mismatch error is shown`; `approve is disabled until every acknowledgement is ticked`;
`nothing is ticked on arrival`; `evidence table renders untrusted value as plain text`; `irreversible action is labelled`; `taint sources are listed`;
`states what approving will do under the buttons`; `step-up record shows confirm it is you instead of the form`;
`a step-up challenge shows confirm it is you and does not repeat the decision`; `an earlier decision is shown under dual control`;
`requester sees no decision form`; `404 says it is not available to you` (refuses); `expired approval error is shown`.

Playwright, against the fake platform API of WP-11.3 with the fixtures of `e2e/fixtures/ask.ts` and `approvals.ts`, each journey signed in with
`login(page, "<user>")`, from the keyboard alone (`e2e/support/keyboard.ts`):

`ask.spec.ts`: `alice asks a metric question and a follow-up` (answer, table, interpretation line, verified mark, how-answered; the follow-up stays in
the same conversation); `alice asks a policy question` (numbered citations with quotes); `alice asks a catalogue question`;
`alice asks for a pipeline health summary`; `alice confirms a write` (confirmation card, Confirm, then the answer);
`alice follows a notice to approvals` (the link opens `/approvals/{id}`); `erin asks a metric question and sees every team`;
`bob asks to see all teams and sees only late_stage`; `alice opens a conversation from the list, then deletes it`;
`a capability card opens from how-this-was-answered`.

`approvals.spec.ts`: `bob approves alice's request` (assigned tab, open the record, read payload and evidence, tick every box, Approve, see
"approved"); `bob rejects with a reason`; `alice cannot decide her own request` (decision form absent, reason shown);
`a second approver sees the first decision` (`bob` approves first; `erin`, who holds `platform.approvals.decide` as a `collections_manager`, opens the
record and sees his decision); `a record that needs a recent sign-in shows confirm it is you first` (`login(page, "bob", { signInAgeSeconds: 3600 })`,
then the step-up link signs him in again and the form appears).

### Acceptance

Automated proof is `make console-test` (the Vitest tests and the Playwright journeys on the fake platform API). The real-stack steps use `sample_pack` and the
seeded users; each sentence below is one of the scenarios of usecases/01, whose test creates the same state in-process (T01, T02, T03, T05), and each step creates
its own state by sending the sentence. The journey that crosses the collections portal and the console is WP-9.6's and is not run here.

```bash
make console-test
make aep-up && make aep-durable-up
# then, in a browser at http://localhost:3100 (each step by keyboard):
#   alice: open /ask, ask "What is the weather in Hanoi today?" (T01) — the answer, "Understood as" the weather intent, no model note; open
#          "How this was answered" and follow the link to the capability's card, which says whether the capability changes anything and
#          the sentence of its risk tier
#   alice: ask "What is our annual leave policy?" (T02) — numbered citations, each with its quote, section and updated date; ask "Compare sales
#          for Q2 and Q3" (T03) — the answer for a planned multi-step request, with the interpretation lines
#   alice: ask "What are the salary bands for senior engineers?" — no restricted citation (T07); erin asks the same question and sees one
#   alice: ask "Create a purchase order for 50 units" (T05), answer "SKU-1042", then the confirmation card appears: Confirm (or type confirm)
#          — "This needs approval by someone else" with a link to /approvals/{id}
#   alice: open /ask — the previous conversations are in the list; delete one and see it go
#   bob:   open /approvals — the order is under "Assigned to me"; open it; see the exact payload, the evidence and the sentence "Approving will:";
#          after "Confirm it is you", Approve is disabled until each statement is ticked; tick each; Approve; the record shows approved
#   alice: open /approvals?tab=mine&status=approved — the order is listed
# Record each journey's result in the report (works / does not, with the request id).
```

### Out of scope

Token-by-token streaming; a design refresh; a mobile layout; translating the console's text; embedding the assistant in Teams or Slack; the
collections portal's Ingest page and its own sign-in (they stay in `web/`, WP-9.6) and the journey that goes from the portal to the console's `/approvals/{id}` (WP-9.6's); editing conversations' titles; "approve all" or any multi-select
on a decision.

### Pitfalls

- The browser holds no access or refresh token. Any code that reads, stores or logs one, or that builds an `Authorization` header, is a defect; the client of WP-11.3
  sends the cookie and `X-AEP-CSRF`.
- The approver must see what will run: display the payload the API returned and send back its hash unchanged. Never recompute or reformat
  `payload_hash` in the browser, and never take the hash from anywhere but the record that is on the screen.
- Opening a record is recorded: never prefetch an approval, never fetch records to fill a list, and fetch a record once (no refetch on window focus:
  set `refetchOnWindowFocus: false` and a long `staleTime` for `getApproval`).
- `EventSource` reconnects by itself after the server closes a stream, so a stream not closed at a terminal event is followed again for ever; close it
  in the hook and test it.
- `channel` is `"console"` on every request, `invoke` included; a request sent with the default `"api"` is counted as another channel's.
- The answer text may hold a raw tag, an image link or a bare URL. Only `Markdown` may render it, and nothing in the page may build HTML from a
  string; a marker `[n]` that has no citation stays as text.
- A decision that arrives as `auth.step_up_required` was not recorded. Do not replay it; show the gate and let the person press the button again.
- `clients/typescript/src/generated/schema.d.ts` is generated: run `make aep-clients` when the work package starts and again after any endpoint change, never edit the file by hand, and resolve a merge conflict in it by regenerating.
- Do not show `missing` or a reason a request was declined: the platform withholds them on purpose (02 §14.3); show only what the result carries.

---

## WP-11.5 — Review: answers, questions, documents, findings

**Goal.** The pages where the people who judge the assistant do it: *Review — Answers* (the queue, one item, the verdict, the week's counts and the
reviewer's own export), *Questions*, *Documents* (what screening kept out) and *Findings* (what the guards found), every journey usable from the
keyboard and no reviewer told what others concluded before they decide.
**Size.** L · **Depends on.** WP-11.3, WP-11.2
**Read first.** deep-dives/09-one-console.md §3.8 and §2.6; deep-dives/08-evaluation-and-observability.md §3.4–§3.6; usecases/02 §3.1; 02 §5.10, §5.11
(all, closely), §6 (every row whose path starts `/v1/admin/quality`, `/v1/admin/understanding`, `/v1/admin/guard-findings` or `/v1/admin/knowledge`),
§14.6, §20.6; 04 §9.6; 05 §10.5; 06 §6.5, §6.7; then, from WP-11.3: `console/web/src/api/client.ts`, `console/web/src/render/`,
`console/web/src/components/Refusal.tsx`, `console/web/src/components/Share.tsx`, `console/web/src/auth/StepUpGate.tsx`,
`console/web/src/lib/download.ts`, `console/web/src/messages/en.ts`, `console/web/src/test/support.tsx`, `console/web/e2e/support/stack.ts`,
`console/web/e2e/support/keyboard.ts`.

### Deliverables

Every file named `<area>` below was created empty by WP-11.3 (`src/api/<area>.ts`, `src/app/routes/<area>.tsx`, `src/messages/<area>.ts`, `e2e/fixtures/<area>.ts`) and is filled here; nothing shared is edited.

| File | Content |
|---|---|
| `console/web/src/api/review.ts` | One function per endpoint: `listAnswerReviews` (`GET /v1/admin/quality/reviews`), `getAnswerReview` (`GET /v1/admin/quality/reviews/{review_id}`; option `reveal` adds `?reveal=true`), `postVerdict` (`POST /v1/admin/quality/reviews/{review_id}/verdict`), `getReviewSummary` (`GET /v1/admin/quality/summary`), `exportAnswerReviews` (`GET /v1/admin/quality/export`), `listQuestionReviews` (`GET /v1/admin/understanding/reviews`), `listIntents` (`GET /v1/admin/understanding/intents`), `labelQuestion` (`POST /v1/admin/understanding/reviews/{review_id}/label`), `listSources` (`GET /v1/admin/knowledge/sources`), `getSourceCheck` (`GET /v1/admin/knowledge/sources/{source_id}/check`), `listHeldDocuments` (`GET /v1/admin/knowledge/sources/{source_id}/documents?held=true`), `decideScreening` (`POST /v1/admin/knowledge/sources/{source_id}/documents/screening`), `listFindings` (`GET /v1/admin/guard-findings`), `postFindingVerdict` (`POST /v1/admin/guard-findings/{finding_id}/verdict`), `listPackFailureModes` (`GET /v1/admin/quality/failure-modes`, for the export's pack list) |
| `console/web/src/pages/review/AnswersPage.tsx` | Route `/review/answers`: the week, the queue, the export |
| `console/web/src/pages/review/AnswerItemPage.tsx` | Route `/review/answers/:reviewId`: one item and the verdict |
| `console/web/src/pages/review/QuestionsPage.tsx` | Route `/review/questions` |
| `console/web/src/pages/review/DocumentsPage.tsx` | Route `/review/documents` |
| `console/web/src/pages/review/FindingsPage.tsx` | Route `/review/findings` |
| `console/web/src/components/review/` | `ReviewRecord`, `VerdictForm`, `FailureModePicker`, `WhyInQueue`, `ReviewWeek`, `ExportPanel`, `IntentLabelForm`, `CheckView`, `HeldDocuments`, `ScreeningForm`, `FindingsTable` |
| `console/web/src/app/routes/review.tsx` | The element of each of the five routes, in place of `Placeholder` (WP-11.3's `navigation.ts` already holds their rows and the permissions that show them: `platform.quality.review`, `platform.understanding.review`, `platform.knowledge.review`, `platform.guards.review`) |
| `console/web/src/messages/review.ts` | Keys under `review.*` |
| `console/web/e2e/review.spec.ts` | Journeys below |
| `console/web/e2e/fixtures/review.ts` | `FIXTURES` of the fake platform API (WP-11.3) per endpoint for `/review/answers`, `/review/answers/rev_fixture`, `/review/questions`, `/review/documents`, `/review/findings`, including one fixture that leaks `stratum`, `reasons` and `signals` before the verdict is final |
| Tests beside each file | Below |

### Specification notes

- **Common.** One `h1` per page; every refusal through `Refusal`; every platform text through `PlainText` (the answer's `output.text` and
  `interpretation` through `Markdown`); every console text from `messages/en.ts`. A page is shown only to its permission (`useMe().permissions`); a
  caller without it who opens the address gets `Refusal` with code `permission.missing` and who grants it, and the page makes no call. This is a
  convenience: every endpoint enforces.
- **Answers — the queue** (`/review/answers`). `listAnswerReviews` with `status` (default `open`) and `capability` filters, labelled selects; no
  `stratum` and no `reason` filter (the platform removed them, 02 §5.11); the order is the platform's — a key fixed per item, which says nothing certain about why an item
  is there — and the page never re-sorts, by age or by anything else. Items the system dismissed (`over_cap`) are never listed to a reviewer, so the page shows none and offers no filter for them. A row shows only what the list carries: the capability, the item's age (from `created_at`), when it expires, and whether the caller
  has judged (`my_verdict`: "Not judged" or the verdict word with its `decided_at`). The list carries ids and labels, no text, and the page adds none:
  a reviewer cannot skim, because opening an item marks it read. The page never shows `stratum` or `reasons` in the list even when an older server
  sends them. The caller's own requests are never listed (the platform sees to it). An item the caller may not review is absent; by address it is
  `404`: "This item is not available to you". `403`: `Refusal` and the sentence "Review is not switched on for this organisation, or you do not hold
  `platform.quality.review`; this page cannot tell which." Cursor: "Show more". Empty: "No answers are waiting for you."
- **Answers — the week** (above the queue). `getReviewSummary` with `weeks=4`: for each capability and ISO week `sampled`, `reviewed`,
  `no_eligible_reviewer`, `expired`, `passed`, `failed`, `unsure`, and `figure` through `Share` (the value with its interval, never a bare
  percentage); beside the week "not closed yet" when `closed` is false and "not complete: fewer than 80 % of sampled answers were reviewed" when
  `complete` is false; the four-week `figure_4w` the same way with `complete_4w`. `figure` null reads "No figure yet". The panel is `ReviewWeek` (a
  table with a caption).
- **Answers — one item** (`/review/answers/{review_id}`). `getAnswerReview` is called once when the page opens and never to prefetch (query:
  `refetchOnWindowFocus: false`, `staleTime: Infinity`, `retry: false` for `403` and `404`); the response
  `{ item, record, failure_modes, modes_version }` is kept in the cache. The page shows "You are judging the part played by `<capability_id>`" and
  `ReviewRecord`:
  - *The question and the conversation*: `record.input.text`, then `record.input.history` — the asker's own earlier turns as text; a turn that is
    `{ "withheld": true }` reads "Withheld: you could not have been given this reply".
  - *The answer*: `record.output.text` through `Markdown`, its citations (title, quote, section as text), each table artifact as a table of text
    cells, and what ran (`interpretation`, and for a metric answer the typed query as text).
  - *The evidence*: for a metric answer the typed query, its interpretation and the rows (up to 200); for a retrieval answer the passages offered and
    which were cited (document id, title, text) and the statements removed with why — every value plain text, and a value marked `untrusted` labelled
    "from untrusted content".
  - *What ran*: `record.steps` as a table (kind, name, status, duration, error code; a tool's redacted arguments as key-values). *Versions*:
    `record.versions` as key-values.
  - A part whose retention has passed (`{ "expired": true }`) reads "no longer kept". The page shows no subject id, no `subject_ref`, no name for the
    asker and no feedback comment (the endpoint does not return them), and none is looked up.
  - **Until the reviewer's verdict is final**: nothing about why the item was chosen and nothing that is an opinion of the answer. The page shows no
    stratum, no reasons, no rating, no implicit signals, no check or judge result — whether `item.my_verdict` is null or the verdict is given but not final, and
    even when the response of an older server contains `stratum`, `reasons` or `signals` other than `{ "withheld": true }`. The platform returns the three only
    once the verdict is final, so `ReviewRecord` reads them only when the response carries `stratum` as a value and `signals` other than `{ "withheld": true }`.
    Where they would be it shows the sentence "The user's rating, the automatic checks and why this was chosen appear once your verdict is final."
  - **Asking to see why.** After the reviewer has given a verdict that is not final, `WhyInQueue` shows a button "Show why this was in my queue" and, before it,
    always visible, the sentence "After this you cannot change your verdict." Pressing it calls `getAnswerReview(review_id, { reveal: true })`
    (`GET /v1/admin/quality/reviews/{review_id}?reveal=true`), puts the answer in the cache, shows the panel, and removes the verdict form ("Your verdict is final").
    A call the platform refuses (`409 conflict.state`, `404`, `403`) is shown with `Refusal`.
  - **When the verdict is final for another reason** (24 hours have passed since it was first given, or the item has all the verdicts it needs) the item response
    already carries the three, and the panel is shown without asking: no button, no sentence.
  - **The panel** `WhyInQueue` "Why this was in your queue" shows, as the platform returned them: `stratum` (random sample or flagged) and `reasons` in words
    (`feedback_down`, `evaluator_failed`, `statements_removed`, `write_rejected`, `reasked`), the user's rating and reason, the implicit signals, the checks and the
    judges' results. The response to the verdict call carries none of them, and the page does not look for them there.
- **Answers — the verdict.** `VerdictForm` (only while the verdict can still be given or changed: before it is given, and until it is final). Three buttons: Pass, Fail, Unsure, nothing selected
  on arrival. Fail asks for exactly one failure mode from `failure_modes` (a radio group of each `title`, with `description` as its hint; the page
  keeps no copy of the pack's list), or `other` with a note of 1 to 500 characters (a counter, `maxLength` 500); "Record Fail" is disabled until that
  is so, and the reason is said under it. An optional labelled text area, "What the right answer would have been" (at most 2000 characters, counter,
  `maxLength` 2000), is sent as `expected`. A button "Cannot be judged" asks for a note (1 to 500 characters) and posts `{ "dismiss": true, "note" }`.
  The body of a verdict is exactly `{ verdict, failure_mode?, note?, expected? }`; the page never posts `modes_version` (the server records it).
  `postVerdict` errors: `409 conflict.state` (the verdict is final — after a reveal, after 24 hours, or because the item has all its verdicts: the form is removed and "Your verdict is final" is shown; this is how a change of verdict after a reveal is refused, in the platform's words), `404` (item
  unavailable), `403` (`Refusal`), `422 request.invalid` (the sentence). A verdict can be changed for 24 hours from its `decided_at`, unless the reviewer has asked to see why or the item is complete: the page shows
  "You can change your verdict until <`decided_at` + 24 h>"; "Change my verdict" opens an empty form (nothing selected; the earlier verdict is shown
  above it as text), and the second call replaces the first. After the window, or after a `409`, the verdict is shown as final; an item that needs two
  verdicts and has both is locked at once, which the page learns from the `409`; it shows nothing of another reviewer's verdict (the platform sends
  none). Verdicts need no recent sign-in (02 §6).
- **Answers — keyboard.** On the item page only, `p` presses Pass, `u` presses Unsure and `f` moves focus to the failure-mode group; none of them acts
  when focus is in a text field, a select or a text area, or a modifier key is held. Pass and Unsure post as their buttons do. Fail never posts from a
  key: after `f` the reviewer chooses a mode and presses Enter on "Record Fail". The shortcuts are listed in a "Keyboard" disclosure. No other page
  has a shortcut.
- **Answers — after a verdict.** The page stays on the item (so that the reviewer can correct a wrong key, or ask to see why) and shows a button "Open the next item" that goes to the
  first item of the queue — in the list's order — that the caller has not judged; when there is none, "That was the last one" and a link to the queue.
  The page does not advance by itself.
- **Answers — the reviewer's own export.** `ExportPanel` on `/review/answers`, with no `StepUpGate`: the export needs no recent sign-in (04 §4.7); it is one audit event. It is the caller's own verdicts and nobody else's. A pack select
  (the distinct `pack_id` of `listPackFailureModes()`, none selected) and a period select (`7d`, `30d`, `90d`, none selected); "Download" is disabled
  until both are chosen. It says first: "This downloads the answers you have judged, as a file. This is recorded."
  `exportAnswerReviews(pack, since)` fetches `GET /v1/admin/quality/export?pack=&since=` with `apiBlob` (WP-11.3), which returns the NDJSON body as a `Blob`
  (`application/x-ndjson`), and saves it with `saveBlob` (WP-11.3) as `aep-quality-export-<pack>-<date>.ndjson`. Errors: `403` (`Refusal`), `404`. The lines are never displayed or parsed.
- **Questions** (`/review/questions`). `listQuestionReviews` with `status` (default `open`), `reason` and `pack` filters; the endpoint orders by
  `occurrences` and the page keeps it. A row shows `text` through `PlainText` (the list carries it; when `null`: "The text is no longer kept"),
  `occurrences` ("asked 14 times"), `reasons`, `routed_intent` ("It was routed to …"), `nearest_intent` with `nearest_similarity` as a number (a
  similarity score, not a share). Labelling: a row's "Label" opens `IntentLabelForm` with a radio group of the intents of the tenant's enabled packs — `listIntents()`
  (`GET /v1/admin/understanding/intents`: `intent_id`, `title`, `description`, `pack_id`), called once when the page opens and shared by every row
  (an item of the queue carries no list of options); each radio shows the `title`, the `description` as its hint and `pack_id`, all `PlainText` —
  then "None of these" and "Dismiss"; nothing selected on arrival. "Save label" posts `{ "expected_intent": <intent id> | "none", "note"? }` (note optional, at most 500
  characters); "Dismiss" posts `{ "dismiss": true }`. The row then shows its label or "Dismissed" and leaves the open list. `403` (the tenant has not
  enabled review, or no permission): `Refusal` and the sentence of the answers queue with `platform.understanding.review`. Empty: "No questions are
  waiting for a label."
- **Documents** (`/review/documents`). `listSources` once; a row per source with what the list carries (02 §14.6): `title` (the heading of the row; `PlainText`), `source_id`, `loader`, `status`,
  `document_count`, `quarantined_count`, `last_indexed_at`, `acl_synced_at` and `stale` ("Stale: its documents are not retrieved" in words).
  Opening a source (a button "Open") fetches, once each, `getSourceCheck(source_id)` and `listHeldDocuments(source_id)`; the list fetches neither.
  `CheckView` shows the check's eight sections — Documents, Readers, Freshness, Approved answers, Parsing and chunks, Screening, Test coverage,
  Calibration — each a disclosure: an object as a two-column list, an array of objects as a table, a scalar as text, all `PlainText`. Held documents
  (`HeldDocuments`): `title`, `status` and `status_reason` in words (`hidden_text`, or "has chunks marked as suspected injection"), `held_chunks`,
  `last_seen_at`, and any earlier `screening_decision` (the word only). Titles only; the page never shows document text. "Release" and "Quarantine"
  are two buttons of `ScreeningForm`, wrapped in `StepUpGate` (every non-`GET` under `/v1/admin` needs a recent sign-in except the four judgement
  calls); a reason field is required with at least 10 characters after trimming and the buttons say so when disabled. `decideScreening` posts
  `{ "document_id", "decision": "release" | "quarantine", "reason" }`. The form states: "Release applies to the stored content only; if the document
  changes it is screened again." and "Quarantine holds the document until someone releases it." Nothing is selected in advance. After `200` the row
  shows the decision and the list is refetched. A disclosure "What screening found" per opened source calls
  `listFindings({ stage: "ingest", source: source_id })` only when opened, and groups the findings by `document_title`, then lists each finding's
  `label`, `heading_path` and score as text — the old screening tab, kept. Empty: "Screening has kept nothing out of this source." Errors: `403`
  (`Refusal`), `404`, `409 conflict.state`, `422` (the sentence).
- **Findings** (`/review/findings`). `listFindings` with filters `stage`, `verdict` (`none`, `correct`, `false_positive`), `guard`, `label`, `action`,
  `source`, `since`; newest first; "Show more" by cursor. `FindingsTable`: time (`created_at`), stage, guard, label, source, the document named —
  `document_title`, its `heading_path`, `external_id` and `source_id` when the finding is about a document (all plain text) — action, mode, score, the
  `excerpt` when present (plain text; null reads "No excerpt kept", which is always so at stage `ingest`), and the verdict. Two buttons per row,
  "Correct" and "False alarm", post `{ "verdict": "correct" | "false_positive" }` through `postFindingVerdict`; the row is updated from the response
  and the button of the verdict already recorded is disabled ("Already recorded as …"). A verdict changes no setting and needs no recent sign-in.
  "Download CSV" builds rows from the findings loaded so far through `csvDownload` (a cell starting `=`, `+`, `-`, `@`, tab or carriage return is
  neutralised). `403`: `Refusal`. Empty: "The guards have found nothing in this period."
- **Nothing else is fetched.** Nothing on these pages sorts, filters or marks by anything the platform withheld; a reviewer's page makes no call to
  `GET /v1/admin/requests/…`.

### Tests

Vitest and Testing Library, a test file beside each page and component, against a fake `fetch`. (refuses) marks the page's refusal test.

`AnswersPage.test.tsx`: `lists the queue with no text, in the order the platform gave, and never re-sorts`; `an item the system dismissed is not listed`; `queue shows capability, age and whether you have judged`;
`queue has no stratum or reason filter and shows neither even when an older server sends them`; `own request is never in the list`;
`403 explains that review is not available` (refuses); `summary shows the figure with its interval and says so when complete is false`;
`summary says a week is not closed`; `page is hidden without platform.quality.review`; `export is not wrapped in the recent sign-in gate`;
`export asks for a pack and a period and says it is recorded`; `export saves the stream as a file and displays none of it`;
`a 403 on the export shows the refusal` (refuses).

`AnswerItemPage.test.tsx`: `opening an item fetches it once`; `item shows question, answer with citations and evidence`;
`item shows no subject id and no comment`; `expired part reads no longer kept`; `evidence and answer render as text, not markup`;
`withheld earlier turn is shown as withheld`; `until the verdict is final no stratum, reasons, rating or judge result is shown`;
`an older server's reasons are not shown before the verdict is final`; `after the verdict the panel is not shown and a button offers it`;
`the button is preceded by the sentence that the verdict can no longer be changed`; `pressing it calls the item with reveal=true and shows the panel`;
`after reveal the verdict form is gone and a replacement answered 409 is shown as final`; `a verdict final for another reason shows the panel without asking`;
`the response to the verdict call carries no stratum and the page shows none after it`; `fail needs a failure mode`;
`other needs a note of at most 500 characters`; `pass posts the verdict and offers the next item`; `the page does not advance by itself`;
`expected answer is sent as expected and is capped at 2000 characters`; `cannot be judged posts dismiss with a note`;
`a changed verdict within 24 hours replaces the first`; `change verdict opens an empty form`; `window end is shown from decided_at`;
`409 shows the verdict as final`; `a locked item cannot be changed`; `page never posts modes_version`;
`failure-mode picker offers the list the item came with`; `404 shows the item as unavailable` (refuses); `shortcut p passes`;
`shortcut u marks unsure`; `shortcut f moves to the failure modes and posts nothing`; `shortcuts are ignored in a text field`;
`nothing is selected on arrival`.

`QuestionsPage.test.tsx`: `page is hidden without platform.understanding.review`; `lists questions by occurrences with text as plain text`; `an expired text reads no longer kept`;
`label offers the tenant's intents, none of these and dismiss`; `intents are fetched once for the whole page`; `label posts the chosen intent`; `none of these posts none`; `dismiss posts dismiss`;
`nothing is selected on arrival`; `403 explains that review is not available` (refuses).

`DocumentsPage.test.tsx`: `page is hidden without platform.knowledge.review`; `lists sources without fetching their documents`; `opening a source fetches its check and held documents once`;
`check sections render as text`; `held document shows title and reason, never text`; `release requires a reason of ten characters`;
`quarantine posts the document id and the reason`; `release and quarantine are behind the recent sign-in gate`;
`ingest findings are listed under their document`; `findings are fetched only when the disclosure opens`;
`empty source says screening kept nothing out`; `403 shows the refusal` (refuses).

`FindingsPage.test.tsx`: `page is hidden without platform.guards.review`; `findings table renders excerpt as plain text`; `finding names the document and the place`;
`verdict button posts and updates the row`; `recorded verdict disables its own button`; `csv export neutralises a formula cell`;
`filters for stage and verdict are sent`; `null excerpt reads no excerpt kept`; `403 shows the refusal` (refuses).

Playwright (`review.spec.ts`), fake platform API of WP-11.3 with the fixtures of `e2e/fixtures/review.ts`, each journey signed in with `login(page, "<user>")`,
keyboard only (`e2e/support/keyboard.ts`): `bob judges alice's answer` (queue, open, read the record with no rating
or reasons, press `f`, choose a mode, Enter, read "After this you cannot change your verdict", press "Show why this was in my queue", see the panel, open the next item); `bob changes his verdict inside the window` (before asking to see why);
`bob cannot change his verdict after asking to see why` (the platform's `409` is shown as final);
`bob downloads his own export` (`signInAgeSeconds: 3600`: no "Confirm it is you" appears); `alice labels a question` (choose an intent; and, on another row, "None of these");
`alice releases a held document with a reason` (open the source, read the check, type the reason, Release); `carol records a finding as a false alarm`
(filter by stage, press the button, see the verdict); and `carol downloads the findings as CSV`.

### Acceptance

Automated proof is `make console-test`. The real-stack steps use `sample_pack` and the seeded users: `kb.policies.search` answers use no tool and are reviewable by `bob`
(usecases/01, T25). The Answers steps create their own state — alice's answer and feedback through the console's *Ask*, then `AEP_ENV=dev uv run aep jobs run quality_review_collect`
(WP-7.9). *Questions*, *Documents* and *Findings* are proved on fixtures only (the journeys of `review.spec.ts` and the Vitest pages): no command of this milestone leaves a
question to label, a held document or a guard finding on the real stack.

```bash
make console-test
make aep-up && make aep-durable-up
# then, in a browser at http://localhost:3100:
#   alice: ask "What is our annual leave policy?" in /ask and press thumbs down with a reason; then run:  AEP_ENV=dev uv run aep jobs run quality_review_collect
#   bob:   /review/answers lists alice's answer with no text, no stratum and no reasons; open it — question, answer, evidence, no name; no rating
#          and no reasons are shown; press f, choose a failure mode, Enter; the verdict is recorded and the panel is not shown;
#          read "After this you cannot change your verdict", press "Show why this was in my queue": the panel appears and the form is gone;
#          "Open the next item" is offered
#   bob:   the week table shows each figure with its interval and "not closed yet" where it applies; Download the export — a file with the item he judged
#          is saved (no "Confirm it is you" is asked)
# Questions, Documents and Findings: proved on fixtures only (review.spec.ts: alice labels a question and releases a held document, carol records a finding)
# Record each journey's result in the report (works / does not, with the request id).
```

### Out of scope

Editing examples, synonyms or verified queries (ADR-018 and ADR-019: they travel by release); a reviewer reading another reviewer's verdict; reading a
request's record or content (the inspector's pages are WP-11.6); changing any guard setting from a verdict; the collections portal's Ingest page and
data pages; a keyboard shortcut for anything but the three verdicts; auto-advancing to the next item.

### Pitfalls

- Opening an item marks it read for this reviewer. Fetch it once when the page opens, never from a list, a hover or a prefetch; do not refetch on
  focus.
- Do not show a judge's result, the user's rating, the stratum or the reasons until the reviewer's own verdict is final — even if the response of an older
  server contains them. Read them only when the response carries them as values (the platform sends them once the verdict is final); test it with a fixture that leaks them.
- "Show why this was in my queue" ends the reviewer's chance to change the verdict. The sentence that says so must stand before the button, and the page must
  never call `?reveal=true` by itself, on load, or on a keyboard shortcut.
- A reviewer who is shown the opinions of others is no longer an independent measurement; for the same reason the page must never display or compute
  anything from another reviewer's verdict.
- A verdict's key list is closed: `verdict`, `failure_mode`, `note`, `expected`. Never post `modes_version`, a subject id or the `stratum`.
- A failure mode comes from the list the item carried; never hard-code a mode or cache the list between items (a different pack version can come with
  the next).
- `{ "expired": true }`, `{ "withheld": true }` and a null `text` are states, not errors: say them in words and show nothing in their place.
- A shortcut must never act from inside a text field, and `f` must never post.
- The export is a deliberate act: it is said to be recorded, it holds only the reviewer's own verdicts, and its lines are never rendered. It needs no recent sign-in (04 §4.7). Never build a file name
  from platform text other than the chosen pack id.
- Release and Quarantine are decisions about what users may find: no default choice, a reason of at least ten characters, the recent sign-in first.
- `clients/typescript/src/generated/schema.d.ts` is generated: run `make aep-clients` when the work package starts and again after any endpoint change, never edit the file by hand, and resolve a merge conflict in it by regenerating.

---

## WP-11.6 — The owner and the auditor: Quality, Requests, Audit

**Goal.** The pages where the use case's owner reads the figures and an auditor or inspector looks into the record: *Quality* (the figure with its
interval against the objective, the weeks, the failure modes, the judges, and the cost, approvals and guards reports), *Requests* (finding one request
and reading its record) and *Audit* (events, an export, and the evidence report), with figures for the owner and content only behind a recorded,
signed-in act.
**Size.** M · **Depends on.** WP-11.3, WP-11.2
**Read first.** deep-dives/09-one-console.md (Quality, Requests, Audit, the `usecase_owner`); deep-dives/08-evaluation-and-observability.md §3.9,
§3.14; 02 §5.11 (`RequestRecord`, `QualityWeek`, `Share`), §6 (the rows for `/v1/admin/quality/summary`, `/v1/admin/quality/failure-modes`,
`/v1/admin/requests`, `/v1/admin/requests/{request_id}/record`, `/v1/admin/audit-events`, `/v1/admin/audit-events/export`, `/v1/admin/reports/…`),
§16.2; 04 §2.3 (`usecase_owner`, `olga`), §4.7 (the table of recent sign-ins), §4.8; 06 §6.3, §8.1, §8.2, §8.4 (objective states, the evidence
report), §7 (cost); then, from WP-11.3: `console/web/src/api/client.ts`, `console/web/src/render/`, `console/web/src/components/Refusal.tsx`,
`console/web/src/components/Share.tsx`, `console/web/src/auth/StepUpGate.tsx`, `console/web/src/app/links.ts`, `console/web/src/lib/download.ts`,
`console/web/src/messages/en.ts`, `console/web/src/test/support.tsx`, `console/web/e2e/support/stack.ts`, `console/web/e2e/support/keyboard.ts`.

### Deliverables

Every file named `<area>` below was created empty by WP-11.3 (`src/api/<area>.ts`, `src/app/routes/<area>.tsx`, `src/messages/<area>.ts`, `e2e/fixtures/<area>.ts`) and is filled here; nothing shared is edited.

| File | Content |
|---|---|
| `console/web/src/api/quality.ts` | `getQualitySummary` (`GET /v1/admin/quality/summary`), `getQualityFailureModes` (`GET /v1/admin/quality/failure-modes`), `getCostReport` (`GET /v1/admin/reports/cost`), `getApprovalsReport` (`GET /v1/admin/reports/approvals`), `getGuardsReport` (`GET /v1/admin/reports/guards`), `getQualityEvidence` (`GET /v1/admin/reports/quality-evidence`; the platform opens it to `platform.audit.read` only) |
| `console/web/src/api/requests.ts` | `searchRequests` (`GET /v1/admin/requests`), `getRequestRecord` (`GET /v1/admin/requests/{request_id}/record`, option `includeContent` adds `?include=content`) |
| `console/web/src/api/audit.ts` | `listAuditEvents` (`GET /v1/admin/audit-events`), `exportAuditEvents` (`GET /v1/admin/audit-events/export`) |
| `console/web/src/pages/quality/QualityPage.tsx` | Route `/quality`: every capability's figure and state |
| `console/web/src/pages/quality/CapabilityQualityPage.tsx` | Route `/quality/:capabilityId` |
| `console/web/src/pages/quality/CostReportPage.tsx`, `ApprovalsReportPage.tsx`, `GuardsReportPage.tsx` | Routes `/quality/cost`, `/quality/approvals`, `/quality/guards` |
| `console/web/src/pages/requests/RequestsPage.tsx`, `RequestPage.tsx` | Routes `/requests` and `/requests/:requestId` |
| `console/web/src/pages/audit/AuditPage.tsx`, `EvidencePage.tsx`, `evidence.css` | Routes `/audit` and `/audit/evidence`; the print stylesheet of the evidence page |
| `console/web/src/components/quality/` | `IntervalChart` (SVG), `WeekTable`, `ObjectiveState`, `FailureModesTable`, `JudgesTable`, `ReportView`, `PeriodSelect` |
| `console/web/src/components/requests/` | `SearchForm`, `RecordTimeline`, `RecordSections`, `ContentReveal`, `RelatedLinks` |
| `console/web/src/components/audit/` | `AuditFilters`, `AuditEventDetail`, `AuditExport` |
| `console/web/src/app/routes/quality.tsx`, `routes/requests.tsx`, `routes/audit.tsx` | The element of each route above, in place of `Placeholder` (WP-11.3's `navigation.ts` already holds their rows and permissions — Quality: `platform.insights.read`, `platform.audit.read` or `platform.quality.review`, the three report pages the first two only; Requests: `platform.requests.inspect`, the search also `platform.audit.read`; Audit: `platform.audit.read`) |
| `console/web/src/messages/quality.ts`, `messages/requests.ts`, `messages/audit.ts` | Keys under `quality.*`, `requests.*`, `audit.*` |
| `console/web/e2e/quality.spec.ts`, `requests.spec.ts`, `audit.spec.ts` | Journeys below |
| `console/web/e2e/fixtures/quality.ts`, `requests.ts`, `audit.ts` | `FIXTURES` of the fake platform API (WP-11.3) per endpoint for `/quality`, `/quality/collections.metrics.query`, `/quality/cost`, `/quality/approvals`, `/quality/guards`, `/requests`, `/requests/req_fixture`, `/audit`, `/audit/evidence` |
| Tests beside each file | Below |

### Specification notes

- **Common.** One `h1` per page; refusals through `Refusal`; platform text through `PlainText` (`output.text` through `Markdown`); console text from
  `messages/en.ts`. A page checks `useMe().permissions` before it fetches; a caller without the permission who opens the address gets `Refusal`
  (`permission.missing`, who grants it) and the page makes no call. What the owner (`platform.insights.read`) sees is figures: the Quality pages and the three reports, never a request, a record, a review item or an audit event; what an auditor (`platform.audit.read`) sees besides is the evidence report, the per-approver section of the approvals report, the search by person, and the audit pages. A figure is drawn with its interval through `Share`, never as a bare percentage; a
  week that is not closed or not complete says so (rule 5).
- **Quality — the overview** (`/quality`). `getQualitySummary({ weeks: 8 })` once. One row per capability, from its newest row: `figure_4w` through
  `Share`, the `objective` ("Aim: at least 90 %"), `ObjectiveState`, and the latest week's `sampled`, `reviewed`, `no_eligible_reviewer`, `expired`.
  `ObjectiveState` shows a word with a shape icon (`aria-hidden`), never colour alone: `objective_state` 0 "Met", 1 "At risk", 2 "Missed"; null reads
  "No objective set", "Not known yet: the week is still open" or "Not known: the four weeks are not all complete", chosen from `objective`, `closed`
  and `complete_4w`. A "not complete" note sits beside `figure_4w` when `complete_4w` is false. Each row links to `/quality/{capability_id}`. Links to
  the three report pages sit above the table. Empty: "No quality figures yet: review is not switched on, or nothing has been sampled." `403` is
  `Refusal`.
- **Quality — one capability** (`/quality/{capability_id}`). `getQualitySummary({ capability, weeks: 8 })` and `getQualityFailureModes(capability)`
  once each. Sections:
  - *The figure*: `figure_4w` through `Share`, the objective, `ObjectiveState`, a sentence per state in words ("The whole interval is below the aim").
  - *Weeks*: `WeekTable`, a real table (caption, header cells with `scope`): `iso_week`, `sampled`, `reviewed`, `no_eligible_reviewer`, `expired`,
    `flagged`, `flagged_reviewed`, `passed`, `failed`, `unsure`, `figure` (`Share`), "closed" and "complete" as words ("Open", "Closed", "Not
    complete").
  - *Chart*: `IntervalChart` draws the same weeks in SVG made by the page itself (no chart library, no image, no font, nothing fetched).
    `viewBox="0 0 640 280"`; weeks oldest to newest on the x axis, 0–100 % on the y axis with ticks every 25 %; each week a point at `figure.value`
    with a vertical bar from `low` to `high` and caps; a dashed horizontal line at `objective`, labelled "Aim". A week that is not closed or not
    complete is drawn with a hollow point and a dashed bar and its tick label ends "(open)" or "(incomplete)"; a week with no figure has a tick and no
    point. State is never by colour alone: filled against hollow points, solid against dashed bars, and the labels. The `<svg>` has `role="img"`,
    `aria-labelledby` the title and `aria-describedby` the id of the week table's caption; the title is a sentence ("Pass share by week with 95 %
    intervals; the aim is 90 %"). Geometry uses SVG attributes and classes from the page's CSS, never a `style` attribute or an inline `<style>`.
  - *Failures by mode*: `FailureModesTable`: for each key of `failures_by_mode` summed over the four newest weeks, the `title` and `description` from
    `getQualityFailureModes` (text), and the count; the key `other` reads "Other"; a key with no title shows the id as text. Sorted by count, largest
    first.
  - *The loop*: the newest week's sampled, reviewed, "no eligible reviewer" ("nobody is allowed to review these"), expired; `fast_verdict_share` ("12
    % of verdicts came within 10 seconds of opening the item; no interval is available for this figure"); `reviewer_agreement` ("Agreement between
    reviewers (kappa, last 8 weeks): 0.71"; null reads "Fewer than 10 items have two verdicts").
  - *Judges*: `JudgesTable` from the newest week's `evaluators`: `evaluator_id`, "Validated" or "Not validated", this week's `results`,
    `corrected_pass_share` (a number; null when not validated), `tpr` and `tnr` through `Share` with their intervals, and `n_pass`, `n_fail`
    ("measured on 41 answers").
  - For a caller holding `platform.tenant.admin`, a link "Capability switch" to `/settings?capability={capability_id}` (WP-11.7 reads the parameter): the switch is one step from this page and, like every administrative change, asks for a recent sign-in there.
  - `404` or an empty list for the capability: "No figures for this capability."
- **Quality — the three reports** (`/quality/cost`, `/quality/approvals`, `/quality/guards`; permission `platform.insights.read` or
  `platform.audit.read`, else `Refusal`). `PeriodSelect` (`7d`, `30d`, `90d`; default `30d`) sends `since`; the approvals report also has an optional
  `capability` text filter. `ReportView` renders the model the endpoint returns (the evidence report is not one of the three: it is the auditor's, on `/audit/evidence`): each top-level key of the response is a section titled from the
  message file's table of known section names (`cost`: per capability, split by purpose, cache share; `approvals`: Confirmations, Approvals, Review,
  Routes, Unknown outcomes, Proposals, and under `routes` the check that every route has someone who can decide; the per-approver section `by_approver` only when the platform returned it, which it does for a holder of `platform.audit.read` — for anyone else it is `null` and the page says "Who decided is shown to people who hold platform.audit.read"; `guards`: Findings, Sources, People,
  Detector, Review, Taint), else the key in words; an array of objects is a table, an object a two-column list, a scalar text, an object with `value`,
  `low` and `high` a `Share`. Every value is `PlainText`: a report holds counts, rates and identifiers, never request text. The page says the period
  and when it was built. Empty: "Nothing to report for this period."
- **Requests — search** (`/requests`). `SearchForm`: `from` and `to` (date inputs, required; the form turns them into `…T00:00:00Z` and `…T23:59:59Z`;
  more than 31 days apart is refused in the form with "A search covers at most 31 days" and not sent), `capability`, `status` (select),
  `conversation_id`, `feedback` (any, `up`, `down`), and — only for a holder of `platform.audit.read` — `subject_id`. `searchRequests` sends
  `GET /v1/admin/requests?from=&to=&…&limit=50&cursor=`. Under a `subject_id` the form says first: "Searching for one person's requests is recorded."
  The result table has no text and no name: `created_at`, `request_id` (a link to `/requests/{request_id}` for a holder of `platform.requests.inspect`; for a caller who may search but not open a record — `platform.audit.read` without `platform.requests.inspect` — the id is shown as text with the link disabled and the reason "You need platform.requests.inspect to open a request"), `status`, `execution_mode`,
  `capability_ids`, `feedback`, `duration_ms`, "Reviewed" yes or no. "Show more" by cursor; the table fetches no record. Empty: "No requests match
  these filters in this period." Errors: `422 request.invalid` (the sentence), `403 policy.denied` for `subject_id` without `platform.audit.read`,
  `403 permission.missing`.
- **Requests — one record** (`/requests/{request_id}`). `getRequestRecord(id)` once on opening; the page says under the `h1` "Opening a request is
  recorded." `404` shows "This request is not available to you." `RecordSections`:
  - *Header*: `request` (id, `created_at`, channel, locale, origin, status, `execution_mode`, `capability_id`, `capability_version`, `trace_id`, `workflow_id`); `subject_ref` as
    an opaque reference; no subject id and no name.
  - *Steps*: `RecordTimeline`, an ordered list of `record.steps` (kind, name, status, error code) with a bar per step drawn in SVG from `started_at`
    and `duration_ms`, and the duration as text; a tool step's redacted arguments and a model call's profile, provider model, prompt id and version
    and tokens as key-values. A table of the same steps is the text alternative.
  - *Input and understanding*: `input.text`, the `history` turns as plain text (`{ "withheld": true }` reads "Withheld"), `understanding` as
    key-values.
  - *Output*: `output.text` through `Markdown`, its citations and tables as text.
  - *Evidence*: the typed query, its interpretation and up to 200 rows; the passages offered and cited; statements removed and why; an
    `{ "expired": true }` part reads "no longer kept".
  - *Signals*: the user's rating and reason, implicit signals, deterministic checks, evaluator results. *Versions*: `versions` as key-values.
    `RelatedLinks`: the links of `GET /console/config` (through `useConsoleLinks`, `linksFor` and `expandLink` of `src/app/links.ts`, WP-11.3) whose `context` is
    `request`, `trace` or `workflow`, filled from the record header's `request_id`, `trace_id` and `workflow_id`; a link whose placeholder has no value (`trace_id` or
    `workflow_id` null) is not offered. Each opens in a new context with `rel="noopener noreferrer"` and names its host; absent when the server returned none.
  - *Content*: `ContentReveal` shows the button "Show what the model was shown", and before it, always visible, the sentence "This is recorded." The
    button sits inside `StepUpGate` (limit `admin_max_age_seconds`): while the sign-in is too old the page shows "Confirm it is you" in place of the
    button. Pressing it calls `getRequestRecord(id, { includeContent: true })` once and shows `content` — per model call its messages (role and text)
    and its reply, all `PlainText` in labelled blocks — and the user's feedback comment, which is in this version only. When the tenant keeps no
    content (`content` empty) it says "This tenant does not keep what the model was shown." `auth.step_up_required` shows the gate; nothing is
    replayed.
- **Audit — events** (`/audit`). `AuditFilters`: `event_type`, `request_id`, `outcome`, `from`, `to`, `subject_id`, `capability_id`, `approval_id`;
  `listAuditEvents` with `GET /v1/admin/audit-events?…&cursor=`, in `seq` order as returned; "Show more". Columns: `seq`, `occurred_at`, `event_type`,
  `outcome`, `actor`, `capability_id`, `target`, `request_id` (a link to `/requests/{id}` only when the caller holds `platform.requests.inspect`, else
  text). "Details" opens `AuditEventDetail` in a drawer from the row already loaded (`event_id`, `subject_id`, `tool_id`, `agent_id`, `workflow_id`,
  `approval_id`, and `details` as key-values, all `PlainText`) and the links of `GET /console/config` whose context is `workflow` or `request`, filled
  from the event's `workflow_id` and `request_id` (an event with neither offers none); it makes no call of its own. Empty: "No events match."
- **Audit — export.** `AuditExport`, with no `StepUpGate` (the export needs no recent sign-in, 04 §4.7; it is one audit event): `from` and `to` (at most 31 days, checked in the form) and an optional `event_type`; it says
  "This downloads the events as a file. This is recorded." `exportAuditEvents` fetches `GET /v1/admin/audit-events/export?from=&to=&event_type=` and
  saves the NDJSON with `saveBlob` as `aep-audit-<from>-<to>.ndjson`; the lines are not shown. Errors: `422 request.invalid` (range), `403` (`Refusal`).
- **Audit — the evidence report** (`/audit/evidence`; `platform.audit.read` only — an owner gets `Refusal` and the page makes no call). `PeriodSelect` (`30d`, `90d`, `365d`; default `90d`); `getQualityEvidence(since)` renders
  through `ReportView` the six sections of 06 §8.4 in order: what was live; what each release was let through on; what the judges are worth; what the
  experts found; whether the loop ran; what went wrong and what was done. A "Print" button calls `window.print()`. `evidence.css` holds the print
  stylesheet: under `@media print` the navigation, header, sidebar, period select and buttons are hidden (class `no-print`), a print-only block (class
  `print-only`) shows the tenant's name, the period, the time the report was built and "Counts and identifiers only; no content", tables do not break
  across pages (`break-inside: avoid`), links print their text, `@page` has a margin of 18 mm, and nothing loads from outside. The page links to the
  access report (`/access`) and the approvals report (`/quality/approvals`), which are read with it.

### Tests

Vitest and Testing Library, a test file beside each file, against a fake `fetch`. (refuses) marks the page's refusal test.

`QualityPage.test.tsx`: `lists each capability with its four-week figure and interval`; `states met, at risk and missed in words`;
`an unknown state says why`; `says when four weeks are not complete`; `empty state is said in words`;
`a holder of insights.read only makes no review or record call`; `403 shows the refusal with who can grant it` (refuses).

`CapabilityQualityPage.test.tsx`: `weeks table shows each figure with its interval`; `an open week says it is not closed`;
`chart draws an interval bar per week and the aim line`; `chart has a title, a description and the table as its text alternative`;
`open weeks are hollow and dashed`; `chart uses no style attribute and no external resource`; `failure modes show titles from the failure-modes call`;
`an unknown mode shows its id`; `judges show measured rates with intervals and validation in words`;
`reviewer agreement says when there are too few items`; `fast verdict share says no interval is available`;
`tenant administrator sees the switch link`; `no switch link without platform.tenant.admin`; `404 says no figures` (refuses).

`ReportPages.test.tsx`: `cost report renders sections as tables`; `approvals report sends since and capability`;
`approvals report shows the routes check`; `approvals report without by_approver says who decided is shown to auditors`; `approvals report with by_approver shows it`; `guards report renders counts only`; `a share object is drawn with its interval`;
`period select defaults to 30 days`; `a report value is plain text`; `403 without reports.read` (refuses).

`RequestsPage.test.tsx`: `search sends from, to and filters`; `result ids are links only with platform.requests.inspect`; `a searcher without inspect sees the id as text with the link disabled and the reason`; `search of more than 31 days is refused in the form`;
`result table shows no text and no name`; `subject filter is offered only with platform.audit.read`; `subject search says it is recorded`;
`a 403 for subject_id shows the refusal` (refuses); `empty state is said in words`; `table fetches no record`; `show more follows the cursor`.

`RequestPage.test.tsx`: `opening fetches the record once and says it is recorded`; `steps are a timeline with a text table`;
`shows header, input, evidence, signals and versions`; `shows no subject id`; `expired part reads no longer kept`;
`evidence renders as text, not markup`; `content is not fetched until the button is pressed`; `the sentence this is recorded is above the button`;
`button is behind the recent sign-in gate`; `content call sends include=content once`; `feedback comment appears only with the content`;
`a tenant that keeps no content says so`; `links of context request, trace and workflow are filled from the record header`; `a null trace_id or workflow_id offers no such link`;
`404 says it is not available to you` (refuses); `a step-up challenge shows confirm it is you and replays nothing`.

`AuditPage.test.tsx`: `lists events in seq order and follows the cursor`; `filters are sent`; `details open from the loaded row without a call`;
`a workflow link is built from the event's workflow_id and none when it has none`;
`request link only with platform.requests.inspect`; `details render as text`; `export is not wrapped in the recent sign-in gate`;
`export refuses a range of more than 31 days`; `export says it is recorded and saves a file`; `403 shows the refusal` (refuses).

`EvidencePage.test.tsx`: `renders the six sections in order`; `period select sends since`; `print button prints`;
`print-only block carries tenant, period and time`; `an owner with platform.insights.read only gets a refusal and the page makes no call` (refuses).

Playwright, fake platform API of WP-11.3 with the fixtures of `e2e/fixtures/quality.ts`, `requests.ts` and `audit.ts`, each journey signed in with
`login(page, "<user>")`, keyboard only (`e2e/support/keyboard.ts`): `quality.spec.ts`: `olga reads the quality figure of a capability` (overview, open a
capability, see the table, the chart and the judges; follow a report); `olga cannot open requests or the review queue` (the address answers with a
refusal; the navigation has no entry). `requests.spec.ts`: `carol finds a request and reads its record` (search with a 7-day range, open a row, read
the timeline, press "Show what the model was shown" after confirming it is her, see the content). `audit.spec.ts`:
`carol filters the audit trail and opens one event`; `carol exports a week of events`; `carol prints the evidence report`
(`page.emulateMedia({ media: 'print' })`: navigation hidden, the print-only block visible).

### Acceptance

Automated proof is `make console-test`. The real-stack steps use `sample_pack` and the seeded users: alice's requests exist once she has asked the sentences of
usecases/01 (T01, T02) in the console's *Ask* (WP-11.4) or through `POST /v1/requests`; the audit trail holds events from them; usage for the cost report comes
from the same requests. The weekly figures with intervals, the chart, failures by mode with titles, judges and the `by_approver` section need reviewed answers, validated
judges and decided approvals, which no command of this milestone leaves on the stack in bulk: they are proved on fixtures only (the journeys of `quality.spec.ts`
and the Vitest pages). On a fresh stack the Quality pages show their empty states.

```bash
make console-test
make aep-up && make aep-durable-up
# then, in a browser at http://localhost:3100:
#   alice: ask "What is the weather in Hanoi today?" in /ask (state for the steps below)
#   olga:  /quality — the empty state ("No quality figures yet …") or, if WP-11.5's steps were run, the figure with its interval; /quality/cost,
#          /quality/approvals, /quality/guards open (no per-approver section); /audit/evidence — a refusal; /requests — a refusal; the navigation has no Requests, Audit or Review
#   carol: /requests — search the last 7 days; open alice's request; read the steps; press "Show what the model was shown": "This is
#          recorded." is above it; after "Confirm it is you" the content, or "This tenant does not keep what the model was shown."
#   carol: /audit — filter by event type, open an event; export a week (no "Confirm it is you" is asked); /audit/evidence — print preview shows no navigation
# Record each journey's result in the report (works / does not, with the request id).
```

### Out of scope

A chart library or any chart beyond the interval chart; the Grafana dashboard (it stays the operator's); editing anything; reading a reviewer's
verdicts; `?scope=platform` audit events (an operator's); saving or scheduling reports; a person's name or any request text in a search result;
translating the console.

### Pitfalls

- A share without its interval is a defect, and so is a week that is open or incomplete drawn like a finished one. Test both.
- `style-src 'self'` forbids inline styles: the chart and the timeline set geometry through SVG attributes and CSS classes. A `style="…"` string or an
  inline `<style>` is blocked and reports a violation.
- No state is told by colour alone: every state has a word, and every mark in the chart differs by shape or line style.
- A list never fetches an item's detail. The search table, the audit table and the quality overview make no call per row; the record is fetched when
  its page opens, and its content only after the sign-in check and the button.
- "Show what the model was shown" must never be prefetched, defaulted on, or placed outside `StepUpGate`; the sentence "This is recorded." must stand
  before it.
- The search result has no text, no subject id and no username; do not add them from another call. `subject_id` is only for `platform.audit.read`, and
  a search with it is itself recorded.
- The owner (`platform.insights.read`) reads figures and nothing else: the Quality pages must make no call to a review, record or audit endpoint, and
  an owner who types such an address sees a refusal.
- The print stylesheet must not rely on a web font or an external file; hide controls with a class, not by removing the nodes.
- The evidence report is the auditor's: `platform.insights.read` does not open it. The approvals report's `by_approver` is `null` for an owner; say so in words and never fill it from another call.
- `clients/typescript/src/generated/schema.d.ts` is generated: run `make aep-clients` when the work package starts and again after any endpoint change, never edit the file by hand, and resolve a merge conflict in it by regenerating.

---

## WP-11.7 — Tenant administration: Access, Settings, Changes, Outcomes

**Goal.** The pages where a tenant's administrators work: *Access* (the report of what nobody has decided, the bindings and how to change them, the
people and their locks, and *Explain*), *Settings* (the tenant's settings, packs and capability switches), *Changes* (what waits for a second person)
and *Outcomes* (writes whose result nobody knows), each saying before it sends whether a change takes effect now or waits for someone else.
**Size.** L, two parts · **Depends on.** WP-11.3, WP-11.2
**Read first.** deep-dives/09-one-console.md (Access, Settings, Changes, Outcomes); deep-dives/07-identity-policy-and-tenant-isolation.md; 02 §3.4
(`TenantSettings`), §6 (the rows for role bindings, settings, changes, subjects, capabilities, packs, access, unknown outcomes), §11.7, §21.1–§21.4,
§21.8; 04 §2.3, §4.7 (the table of recent sign-ins), §4.8; then, from WP-11.3: `console/web/src/api/client.ts`, `console/web/src/render/`,
`console/web/src/components/Refusal.tsx`, `console/web/src/auth/StepUpGate.tsx`, `console/web/src/auth/useMe.ts`, `console/web/src/messages/en.ts`,
`console/web/src/test/support.tsx`, `console/web/e2e/support/stack.ts`, `console/web/e2e/support/keyboard.ts`.

**Parts.** Two parts; a part merges when its own tests pass.

- **Part A** — *Access*: `api/access.ts`, the four access pages and `components/access/`, `messages/access.ts`, `e2e/fixtures/access.ts`, `access.spec.ts`. Tests:
  `AccessPage.test.tsx`, `BindingsPage.test.tsx`, `PeoplePage.test.tsx`, `ExplainPage.test.tsx` and the access journeys. Acceptance: the `carol` steps on `/access`,
  `/access/bindings`, `/access/people` and `/access/explain`; the link to a held change leads to the `Placeholder` of `/changes/{change_id}` until part B merges.
- **Part B** — *Settings*, *Changes* and *Outcomes*: `api/settings.ts`, `api/changes.ts`, `api/outcomes.ts`, their pages and components, `settingsLayout.ts`, the three message and
  fixture files, `settings.spec.ts`, `changes.spec.ts`, `outcomes.spec.ts`. Tests: `SettingsPage.test.tsx`, `ChangesPage.test.tsx`, `ChangePage.test.tsx`, `OutcomesPage.test.tsx` and their
  journeys. Acceptance: the `frank` steps on `/changes`, the `/settings` steps and the `/outcomes` step.

### Deliverables

Every file named `<area>` below was created empty by WP-11.3 (`src/api/<area>.ts`, `src/app/routes/<area>.tsx`, `src/messages/<area>.ts`, `e2e/fixtures/<area>.ts`) and is filled here; nothing shared is edited.

| File | Content |
|---|---|
| `console/web/src/api/access.ts` | `getAccessReport` (`GET /v1/admin/access/report`), `explainAccess` (`POST /v1/admin/access/explain`), `attestAccessReview` (`POST /v1/admin/access/reviews`), `listBindings` (`GET /v1/admin/tenants/{tenant_id}/role-bindings`), `changeBindings` (`POST /v1/admin/tenants/{tenant_id}/role-bindings`; option `dryRun` adds `?dry_run=true`), `listSubjects` (`GET /v1/admin/subjects`), `lockSubject` (`POST /v1/admin/subjects/{subject_id}/lock`), `unlockSubject` (`POST /v1/admin/subjects/{subject_id}/unlock`) |
| `console/web/src/api/settings.ts` | `getSettings` (`GET /v1/admin/tenants/{tenant_id}/settings`; returns `{ settings, settings_version }`), `patchSettings` (`PATCH …/settings` with `If-Match`; option `dryRun` adds `?dry_run=true`), `listTenantPacks` (`GET /v1/admin/tenants/{tenant_id}/packs`), `setPack` (`PUT /v1/admin/tenants/{tenant_id}/packs/{pack_id}`), `setCapability` (`PUT /v1/admin/tenants/{tenant_id}/capabilities/{capability_id}`) |
| `console/web/src/api/changes.ts` | `listChanges` (`GET /v1/admin/changes`; option `scope: "operator"` adds `?scope=operator`), `getChange` (`GET /v1/admin/changes/{change_id}`, option `tenantId` adds `?tenant_id=`), `decideChange` (`POST /v1/admin/changes/{change_id}/decision`, option `tenantId`) |
| `console/web/src/api/outcomes.ts` | `listUnknownOutcomes` (`GET /v1/admin/unknown-outcomes`), `resolveOutcome` (`POST /v1/admin/tool-executions/{tool_execution_id}/resolution`) |
| `console/web/src/pages/access/AccessPage.tsx` | Route `/access`: the report and its attestation |
| `console/web/src/pages/access/BindingsPage.tsx` | Route `/access/bindings`: the bindings and *Propose a change* |
| `console/web/src/pages/access/PeoplePage.tsx` | Route `/access/people`: subjects, lock, unlock |
| `console/web/src/pages/access/ExplainPage.tsx` | Route `/access/explain` |
| `console/web/src/pages/settings/SettingsPage.tsx` | Route `/settings`: settings, packs, capability switches |
| `console/web/src/pages/settings/settingsLayout.ts` | Display only: the order and the labels of the members of `settings` (`default_locale`, `budget`, `retention`, …) as the platform returns them, and the kind of control for each leaf (text, number, switch, choice) read from the value's type. It holds no rule: no class, range, ceiling or tightening |
| `console/web/src/pages/changes/ChangesPage.tsx`, `ChangePage.tsx` | Routes `/changes` and `/changes/:changeId` |
| `console/web/src/pages/outcomes/OutcomesPage.tsx` | Route `/outcomes` |
| `console/web/src/components/access/` | `ReportSection`, `AttestForm`, `BindingsTable`, `ProposalForm`, `ProposalPreview`, `LockForm`, `ExplainForm`, `ExplainResult` |
| `console/web/src/components/changes/` | `ChangeSummary` (one renderer per kind), `ChangeDecision` |
| `console/web/src/components/outcomes/` | `ResolveForm` |
| `console/web/src/app/routes/access.tsx`, `routes/settings.tsx`, `routes/changes.tsx`, `routes/outcomes.tsx` | The element of each route above, in place of `Placeholder` (WP-11.3's `navigation.ts` already holds their rows and permissions — Access: `platform.access.admin` or `platform.audit.read`, and `/access/bindings` `platform.access.admin` only; Settings and Outcomes: `platform.tenant.admin`; Changes: `platform.access.admin`, `platform.tenant.admin` or (operator) `platform.tenants.manage`) |
| `console/web/src/messages/access.ts`, `messages/settings.ts`, `messages/changes.ts`, `messages/outcomes.ts` | Keys under `access.*`, `settings.*`, `changes.*`, `outcomes.*` |
| `console/web/e2e/access.spec.ts`, `settings.spec.ts`, `changes.spec.ts`, `outcomes.spec.ts` | Journeys below |
| `console/web/e2e/fixtures/access.ts`, `settings.ts`, `changes.ts`, `outcomes.ts` | `FIXTURES` of the fake platform API (WP-11.3) per endpoint for `/access`, `/access/bindings`, `/access/people`, `/access/explain`, `/settings`, `/changes`, `/changes/chg_fixture`, `/outcomes` |
| Tests beside each file | Below |

### Specification notes

- **Common.** One `h1`; refusals through `Refusal`; platform text through `PlainText`; console text from `messages/en.ts`. The tenant id for paths is
  `useMe().tenant.tenant_id`; the page never takes it from the address. Every `POST`, `PUT` and `PATCH` here is under `/v1/admin` and none is an
  exempt judgement, so each form is wrapped in `StepUpGate` (limit `admin_max_age_seconds` from `useMe().recent_sign_in`), except `explainAccess`. A
  control the caller could use but cannot now is disabled with the reason in words. A `401 auth.step_up_required` shows the gate and replays nothing.
  `409 conflict.state` and `403` show their `details.reason` in the sentence of the table the page's code holds for it.
- **Access — the report** (`/access`). `getAccessReport(since)` (`since` select: `30d`, `90d`, `365d`; default `90d`) once. The sections of 04 §4.8 in
  this order, the first always open and first on the page: **What nobody has decided** (sensitive bindings no second person confirmed; sensitive
  bindings on a principal the tenant lists as broad) with the words "Each one: remove it, or accept it knowingly", and when empty "Nothing is waiting
  for a decision."; then Administrators ("fewer than two people" is said in words), Roles and groups, Sensitive permissions, Subjects, Machines,
  Shared credentials, Unused, Changes (the nine sections of 04 §4.8; `report_sha256` is a member beside them, not a section). A toggle "By
  permission" / "By person" (a labelled radio pair, default by permission) chooses which of the later sections show: by permission — Roles and
  groups, Sensitive permissions, Shared credentials, Unused; by person — Administrators, Subjects, Machines; Changes shows in both.
  `ReportSection` renders a section's JSON: an array of objects as a table, an object as a two-column list, a scalar as text, all `PlainText`; the
  section titles come from the message file, else the key. `403` is `Refusal`. Links: to `/access/bindings`, `/access/people`, `/access/explain`.
- **Access — attesting a review.** Under the report, `AttestForm` (only for holders of `platform.access.admin` or `platform.audit.read`; inside
  `StepUpGate`): a period select (the current and the previous quarter as `YYYY-Qn`, none selected), an optional note (at most 500 characters), and
  "Record that I reviewed this report". It posts `{ "period", "since", "report_sha256", "note" }`; `since` is the value the report was read with and `report_sha256` is the
  member of the report's response that quotes its hash (02 §21.8), sent as received and never computed in the browser. `200` says "Recorded." `409 conflict.state` says "The report changed since you read it.
  Read it again." and refetches the report; nothing else is sent. It is disabled until a period is chosen.
- **Access — bindings** (`/access/bindings`; `platform.access.admin` only — the platform lets no other permission read the bindings, so an
  auditor reads them through the report's *Roles and groups*). `listBindings` once: `version` and `bindings` (`principal`, `permission`, `source`, `pack_id`, `status`,
  `sensitive`, `changed_by`, `changed_at`) in `BindingsTable` with a text filter on principal and permission, the sensitive ones marked by the word
  "Sensitive". Each row has one action by its kind: a `tenant_admin` row — "Remove"; a row of any other source that is active — "Suppress"; a
  suppressed row — "Restore". An action adds a line to the **proposal** (it sends nothing). *Propose a change* (`ProposalForm`) also adds `add` lines:
  a principal field (with a `datalist` of principals already seen) and a permission field (with a `datalist` of permissions already seen), "Add to the
  change". The proposal shows its four lists, each line with a "Take out" button, a comment field (`comment`, at most 500 characters), and
  `ProposalPreview`. No row has a checkbox and no action applies to several rows at once. "Send" is disabled while the proposal is empty.
- **Access — the preview.** Before sending, the page calls `changeBindings(body, { dryRun: true })` (`POST …/role-bindings?dry_run=true`, same body) and says, from
  the answer, "This takes effect at once." for `would: "apply"` or "This will wait for a second person to confirm." for `would: "hold"`, with the `summary` the
  platform returns (each entry with `sensitive` and `impact`) as `PlainText`. The page keeps no list of sensitive permissions and no rule of its own; a
  refusal of the dry run (`stale`, `last_admin`, `principal`, `machine`, `exists`, `not_grantable`, `broad_principal`) is shown with its sentence below and
  "Send" is disabled until the proposal changes. The dry run changes, holds and audits nothing; the real call may still differ if something moved in
  between, and what its response says (`200` or `202`) is what is shown afterwards.
- **Access — sending.** `changeBindings` posts `{ "base_version": <version read>, "add", "remove", "suppress", "restore", "comment" }` (each entry
  `{ "principal", "permission" }`). `200`: "Applied. Version is now N." and the table reloads. `202` with `change_id`: "Waiting for a second person"
  with a link to `/changes/{change_id}`. Errors: `409 conflict.state` with `details.reason` `stale` ("Someone else changed the bindings since you read
  them. Read them again"; the table reloads and the proposal is kept), `last_admin` ("This would leave nobody able to administer access");
  `422 request.invalid` with `details.reason` `principal`, `machine`, `exists`, `not_grantable`, `broad_principal`, each its own sentence; `403`
  (`Refusal`). A caller without `platform.access.admin` (an auditor) never gets this far: the address answers `Refusal` with `permission.missing`
  and the page makes no call.
- **Access — people** (`/access/people`). `listSubjects` once with filters `role`, `group`, `dormant_days` and `locked` (labelled), cursor "Show
  more". Columns: `username` (text), `subject_type`, `roles`, `groups`, `first_seen_at`, `last_seen_at`, locked yes or no. Controls per row, never
  hidden, disabled with the reason: **Lock** (`platform.subjects.lock`; disabled for the caller's own row, "You cannot lock yourself"; disabled when
  already locked, "Already locked"; disabled without the permission); **Unlock** (`platform.access.admin`; disabled for the caller's own row, "You
  cannot unlock yourself"; disabled when not locked). The list does not say who set a lock (an item has no `locked_by`), so the page cannot disable
  Unlock for a lock the caller set: it sends the call and shows the platform's `403 policy.denied` with `details.reason = "lock.self"` as the sentence
  "Nobody locks or unlocks themselves, and the one who locked a subject does not unlock it; someone else must do this." `LockForm` (inside `StepUpGate`): a
  reason of 10 to 500 characters and a checkbox "Also cancel this person's running work" (unticked), posting `{ "reason", "cancel_running" }`; unlock
  posts `{ "reason" }`. When the answer carries `"leaves_no_administrator": true` the page shows "This leaves the tenant with nobody holding
  platform.access.admin. The operator has been told." A row links to `/access/explain?subject_id=…`. Empty: "No people match."
- **Access — Explain** (`/access/explain`). `ExplainForm`: either a `subject_id` or roles, groups and attributes, and a `capability_id` (text). It
  says "A question about someone's access is recorded." `explainAccess` posts `{ "subject_id", "capability_id", "arguments_summary": {} }` (or the
  roles form). `ExplainResult`: "Allowed" or "Not allowed", `reasons` in words (`permission.missing`: "The person does not hold <`permission`>"),
  `obligations` as key-values, `granted_by` and `would_be_granted_by` as lists of `principal`, `source`, `status` ("Binding <principal> would grant
  it"). No step-up is needed (an exempt call). `404 resource.not_found` for an unknown capability or subject: "Nothing found".
- **Settings** (`/settings`). `getSettings` once: the body is `{ "settings", "settings_version" }` (02 §21.3); `settings_version` is held and sent back as
  `If-Match` exactly as received. The page shows `settings` as the platform returns it — `notifications.webhook_url` arrives masked
  (`scheme://host sha256:<16 hex>`, 02 §21.3) and is shown as such with a "Replace" action that asks for a new address; the page never
  sends the masked value back (the platform refuses it, `422 invalid`), and a patch that does not replace it leaves the key out — one section per member (`default_locale`, `default_timezone`,
  `budget`, `rate_limits`, `retention`, `approvals`, `notifications`, `planning`, `content_capture`, `model_policy`, `guards`, `routing`,
  `understanding`, `quality`, `access`), each leaf with its label and current value and a control of the kind its value has. The page holds no copy of the
  platform's rules: no class of a setting, no range, no ceiling, no list of tightenings. It does not say which keys wait for a second person (the dry
  run below does, for the change at hand), and a value the platform refuses shows the platform's refusal. A key the tenant may not change — the operator's
  `budget` and `rate_limits` — is refused in the same way, with the platform's sentence.
- **Settings — changing.** Each section is a form (inside `StepUpGate`) with labelled fields; only changed keys go in the patch. "Review changes" lists
  each changed key old to new and calls `patchSettings(patch, { dryRun: true })` (`PATCH …/settings?dry_run=true` with `If-Match`), which changes nothing; the
  page then says, in the platform's words from the answer, "This takes effect at once." for `would: "apply"` or "This will wait for a second person." for
  `would: "hold"`, with the `summary` it returns (each changed key old to new; a secret by name only) as `PlainText`. A refusal of the dry run (`422
  request.invalid` with the field named when `details` names one, `409`, `403`) is shown with `Refusal` and nothing can be saved until the patch changes.
  "Save" sends the same patch without `dry_run`. `200`: "Saved." and the page reloads the settings; `202` with `change_id`: "Waiting for a second person"
  and the link to `/changes/{change_id}`; what the real call answers, not the dry run, is what is shown afterwards. Errors: `409 conflict.state` or `412`
  (the version moved: reload, keep the edits), `422`, `403`.
- **Settings — packs and switches.** `listTenantPacks(tenant_id)` once (`GET /v1/admin/tenants/{tenant_id}/packs`; unlike `GET /v1/capabilities` it
  also lists what is switched off). Each pack is a section: `title`, `pack_id`, `version`, "Enabled" or "Disabled", and its capabilities —
  `title`, `capability_id`, `execution_type`, `risk_tier` and the state of the switch in words: "On"; or "Off: switched off by <`switched_off.by`> on
  <`switched_off.at`>: <`switched_off.reason`>" (all `PlainText`). A capability whose `status` is `suspended` says "The operator stopped this
  capability for every tenant" and offers no switch, whatever `enabled` says. Otherwise a capability that is on has "Switch off", which asks for a
  reason (at least 10 characters) and calls `setCapability(capability_id, { enabled: false, reason })`; one that is off has "Switch on", which asks for
  a reason in the same way and calls `setCapability(capability_id, { enabled: true, reason })` (the platform accepts `true` only to undo an earlier
  `false`); after `200` the list is fetched again. `404` or `409 conflict.state` is shown in words. An enabled pack has "Disable pack"
  (`setPack(pack_id, { enabled: false })`, after a dialog naming the pack's capabilities that stop); "Enable pack" is not offered and the page says
  "Enabling a pack is done by the operator". The page opens at the capability named in `?capability=` in the address (the link of the Quality page) by
  scrolling to it and moving focus to its switch. All inside `StepUpGate`.
- **Changes — list** (`/changes`). The platform's list is what the caller may see — the changes they requested or could decide (02 §21.3); the page never shows a change the platform did not return. *Waiting for me* and *Waiting for an operator* follow `next_cursor` with `status=pending` until it ends (`listChanges({ status: "pending" })`, `listChanges({ scope: "operator", status: "pending" })` — held changes are few); *Mine* calls `listChanges()` with any status and a "Show more" by cursor. The operator call is made only for an operator holding `platform.tenants.manage`. Three lists in labelled regions.
  **Waiting for me**: `status` `pending`, `requested_by` not the caller (`useMe().subject_id`), and the permission the kind needs held by the caller
  (`role_bindings` and `pack_enable`: `platform.access.admin`; `settings`: `platform.tenant.admin`; `tenant_purge`: `platform.tenants.manage`).
  **Mine**: `requested_by` is the caller, any status. **Waiting for an operator** (operators only): the pending changes of every tenant of kinds
  `tenant_purge` and `pack_enable`, each row with its `tenant_id` and, when `requested_by` is the caller, "Asked by you: a second operator must decide"; a
  row links to `/changes/{change_id}?tenant_id=<its tenant_id>`, because deciding one sends that `tenant_id`. A purge asked for on the tenant page of
  *Operations* (WP-11.8) is found here by the second operator. A row: kind in words, `requested_at`, `expires_at` ("lapses in 2 days"), `status`, a link to
  `/changes/{change_id}`. A pending change past `expires_at` reads "Lapsed". Empty: "Nothing is waiting for you.", "You have asked for nothing that is
  still open." and "No tenant is waiting for an operator."
- **Changes — one change** (`/changes/{change_id}`). `getChange` once (with `?tenant_id=` when the address has it). It shows who asked (`requested_by`), when, `status`, when it lapses, `comment`,
  `base_version`, and `ChangeSummary` — the effect as the platform gives it in `summary`, rendered by kind: for `role_bindings` the four lists, each
  line with principal, permission, "Sensitive" and `impact` ("12 people seen in the last 30 days would gain this"); for `settings` each changed key
  old to new (a secret by name only); for `pack_enable` the sensitive defaults each with principal and count; for `tenant_purge` the tenant,
  `purge_after`, the export manifest hash and the row counts. When the response carries `change` (the requester's own) it is shown as "What you asked
  for". `ChangeDecision` (inside `StepUpGate`): Confirm (`approve`), Reject, each with an optional comment field, and Cancel (`cancel`, for the
  requester). Confirm and Reject are disabled with the reason when the caller is the requester ("You asked for this change; a second person must
  decide"), when the status is not `pending` ("This change is <status>"), when it has lapsed, and when the caller lacks the permission ("You need
  <permission>"; an operator holding `platform.tenants.manage` may decide a change of any tenant). Cancel is disabled unless the caller is the requester ("Only the person who asked can cancel"). Nothing is pre-selected.
  `decideChange` posts `{ "decision", "comment" }` (with `?tenant_id=` when the address has it). `200`: the change is shown in its new status.
  `409 conflict.state`: "This change can no longer be applied: it is <status>" (a change whose version moved is `superseded`). `403 change.self` and
  `change.not_requester`: their sentences. `404`: "This change is not available to you".
- **Outcomes** (`/outcomes`). `listUnknownOutcomes` once, oldest first. The page opens with: "A write was sent and its result is not known. Look in
  the system of record before you answer. Do not ask the assistant to repeat it." Each row: `capability_id`, `tool_id`, the redacted arguments
  (`args_redacted`, key-values as text), `started_at`, `idempotency_key`, and `request_id` (a link to `/requests/{id}` only with
  `platform.requests.inspect`). "Settle" opens `ResolveForm` (inside `StepUpGate`): a radio pair "Done" and "Not done" (neither selected), a checkbox
  "I have looked in the system of record" (unticked), and a note of 10 to 500 characters (counter); "Record" is disabled until all three are given. It
  posts `{ "outcome": "done" | "not_done", "note" }`. `200` removes the row. `409 conflict.state` says "Already settled" and reloads. Empty: "No write
  is waiting for you to settle."

### Tests

Vitest and Testing Library, a test file beside each file, against a fake `fetch`. (refuses) marks the page's refusal test.

`AccessPage.test.tsx`: `what nobody has decided is the first section`; `empty first section says nothing is waiting`;
`sections follow the order of the report`; `by person and by permission show the right sections`;
`attest sends the hash it received and does not compute one`; `attest needs a period and says a changed report must be read again`;
`attest is behind the recent sign-in gate`; `403 shows the refusal with who can grant it` (refuses).

`BindingsPage.test.tsx`: `an auditor without platform.access.admin gets a refusal and the page makes no call` (refuses);
`shows bindings with source, status and sensitivity`; `row actions follow the binding's source and status`;
`an action adds to the proposal and sends nothing`; `there is no multi-select`; `add builds the body against the version read`;
`preview calls the dry run and sends nothing else`; `preview says it takes effect at once for would apply`; `preview says it waits for a second person for would hold and shows the summary`; `a dry run refusal is shown and blocks send`; `the page holds no list of sensitive permissions`;
`200 says applied and reloads`; `202 links to the change`; `stale version keeps the proposal and reloads`; `last administrator is refused in words`;
`each 422 reason has its sentence`; `403 shows the refusal` (refuses).

`PeoplePage.test.tsx`: `lists people with filters`; `lock sends reason and cancel_running`; `lock reason needs ten characters`;
`own row has lock and unlock disabled with the reason`; `a row carries no locked_by and the page asks for none`; `unlock is disabled when not locked`;
`lock is disabled without platform.subjects.lock`; `leaves_no_administrator is shown`; `unlocking a lock you set shows the platform's lock.self sentence` (refuses);
`lock and unlock are behind the recent sign-in gate`.

`ExplainPage.test.tsx`: `explains a refusal with who would grant it`; `explains an allow`; `says the question is recorded`; `needs no recent sign-in`;
`404 says nothing found` (refuses).

`SettingsPage.test.tsx`: `sections follow the members of the response`; `the page holds no class, range or ceiling`; `only changed keys are sent`;
`if-match carries the settings_version of the response`; `review calls the dry run and sends nothing else`; `dry run apply says it takes effect at once`;
`dry run hold says it waits for a second person and shows the summary`; `a dry run refusal shows the platform's refusal and blocks save`;
`save sends the same patch without dry_run`; `a refused value shows the platform's 422 sentence`; `202 links to the change`; `409 keeps the edits and reloads`;
`switching a capability off needs a reason`;
`a switched-off capability shows who, when and why and offers Switch on`; `switch on needs a reason and posts enabled true`;
`a suspended capability says the operator stopped it and offers no switch`; `the page opens at the capability named in the address`;
`enabling a pack is not offered`; `a disabled pack is listed`; `disable pack names what stops`; `the capability list is not read from GET /v1/capabilities`;
`403 shows the refusal` (refuses).

`ChangesPage.test.tsx`: `waiting for me excludes my own requests`; `waiting for me needs the permission the kind needs`;
`mine lists my changes in any status`; `a lapsed change reads lapsed`; `empty states are said in words`; `a tenant administrator makes no operator call`;
`an operator sees a third list from ?scope=operator with each row's tenant`; `a row of that list links with its tenant id`;
`the operator list marks a change the caller asked for and a second operator is needed`; `a purge asked for in Operations is found in that list`.

`ChangePage.test.tsx`: `shows who asked, when, and the effect by kind`; `bindings summary shows sensitive and impact`;
`settings summary shows old and new`; `confirm and reject are disabled for the requester with the reason`; `cancel is enabled only for the requester`;
`confirm posts approve`; `deciding a change of another tenant sends its tenant id`; `an operator may decide any tenant's change`; `reject posts reject`; `a lapsed change cannot be decided`; `decisions are behind the recent sign-in gate`;
`409 says the change can no longer be applied`; `change.self shows its sentence` (refuses); `404 says it is not available to you` (refuses).

`OutcomesPage.test.tsx`: `lists unknown outcomes oldest first with redacted arguments as text`;
`record is disabled until outcome, look-in-the-system and a note are given`; `nothing is selected on arrival`;
`note needs ten to five hundred characters`; `resolve posts outcome and note`; `409 says already settled and reloads`;
`request link only with platform.requests.inspect`; `empty state is said in words`; `403 shows the refusal` (refuses).


Playwright, fake platform API of WP-11.3 with the fixtures of `e2e/fixtures/access.ts`, `settings.ts`, `changes.ts` and `outcomes.ts`, each journey signed in with
`login(page, "<user>")`, keyboard only (`e2e/support/keyboard.ts`): `access.spec.ts`: `carol reads the report and proposes a sensitive binding` (the first
section is "What nobody has decided"; propose `platform.approvals.decide` for a group; the preview says it will wait; send; see "Waiting for a second
person" and the link); `carol locks erin and cannot unlock her` (Unlock is sent and the platform's `lock.self` refusal is shown in words; on carol's own row both controls are disabled); `frank unlocks erin`;
`carol explains why alice cannot use a capability that needs hr_staff`. `settings.spec.ts`: `carol changes an ordinary setting and a tightening and both apply`;
`carol asks for a security change and it waits` (`guards.review_enabled` to true; a link to the change);
`carol switches a capability off with a reason and switches it on again` (the list shows who, when and why while it is off); `carol sees a suspended capability with no switch`. `changes.spec.ts`: `frank confirms carol's change` (Waiting for me, open, the effect shown, confirm);
`carol cannot confirm her own change` (disabled with the reason); `carol cancels her own change`; `frank, an operator, finds a purge carol asked for under Waiting for an operator and confirms it with the tenant id of the change`. `outcomes.spec.ts`:
`carol settles an unknown outcome` (open the row, choose Done, tick that she looked, type the note, Record).

### Acceptance

Automated proof is `make console-test`. The real-stack steps use the seeded users and `sample_pack`; each creates its own state through the page itself (a proposal makes a held
change) or needs users that have called the API (a subject is listed once it has: sign in as `erin`, or `make aep-token USER=erin` and call `GET /v1/me`). An unknown outcome is
not producible on the stack — no command leaves a write unknown, and usecases/01 T18 makes one with a test double inside the test process — so *Outcomes* is proved on fixtures only
(`outcomes.spec.ts`, `OutcomesPage.test.tsx`).

```bash
make console-test
make aep-up && make aep-durable-up
# then, in a browser at http://localhost:3100, carol (and frank as the second person), each step by keyboard:
#   carol: /access — "What nobody has decided" is the first section; open /access/bindings, add a binding of
#          platform.approvals.decide to a group; the preview says it will wait for a second person; Send; follow the link          (part A; the change page is part B)
#   frank: /changes — the change is under "Waiting for me" with its effect and the number of people it would reach; Confirm        (part B)
#   carol: /access/bindings — the new row is there, and the version has gone up                                                  (part A)
#   carol: /access/people — lock erin with a reason; Unlock for carol answers with the platform's refusal in words; frank unlocks her   (part A)
#   carol: /access/explain — ask why `alice` can or cannot use `procurement.purchase_order.create`: "Allowed" or "Not allowed", with who would grant it   (part A)
#   carol: /settings — change quality.review_target_per_week (applied); set approvals.r3_dual_control to on (applied, a tightening);
#          set guards.review_enabled to on (waits, link to the change); switch `kb.policies.search` off with a reason (the list shows who, when and why), then back on   (part B)
# /outcomes: proved on fixtures only
# Record each journey's result in the report (works / does not, with the change id).
```

### Out of scope

Provisioning a tenant, changing a tenant's status, enabling a pack and the operator's keys (`budget.*`, `rate_limits.*`) — those are the operator's
(WP-11.8 and the interface itself); registering service clients; editing the policy; bulk changes; reading the audit trail (WP-11.6); re-running a
held change; the `aep` break-glass commands.

### Pitfalls

- "Now or a second person" comes from the platform's dry run, never from a rule kept in the page. Show it before sending and the real response (`200` or `202`)
  after, and never claim "applied" from a dry run.
- Send `base_version` and `If-Match` exactly as read. On a stale version reload and keep what the person typed; never resend with the new version
  automatically.
- Nobody locks or unlocks themselves and the one who locked does not unlock: the controls of the caller's own row are disabled with the reason, but
  the list does not say who set a lock, so the second rule reaches the page only as the platform's `lock.self` refusal, which it shows in words.
- A lock that leaves nobody administering is never refused; say so loudly when the answer carries `leaves_no_administrator`.
- Confirming one's own change is `change.self`; the control is disabled with the reason for the requester, and `Cancel` is for the requester only.
- `report_sha256` is the platform's value, sent as received. Never hash anything in the browser.
- A mixed patch of the operator's and the tenant's own keys is refused by the platform; the page holds no list of which keys are whose and shows the refusal.
- Arguments in an unknown outcome are redacted but are platform text: render them as text, and never offer to retry the write; the only actions are
  *Done* and *Not done* after the person has looked.
- Nothing is pre-selected in a form that decides something, and no control decides several rows at once.
- `clients/typescript/src/generated/schema.d.ts` is generated: run `make aep-clients` when the work package starts and again after any endpoint change, never edit the file by hand, and resolve a merge conflict in it by regenerating.

---

## WP-11.8 — The operator: releases, evaluation, models, tenants, tools

**Goal.** The pages where the operators run the platform: *Releases* (the list, one release with its review bundle, and the transitions with the
review comment composed from what the reviewer ticked), *Evaluation* (runs, one run, compare, approve as a baseline), *Judges*, *Models*, *Tenants*
(state, status changes, the purge request, service clients) and *Tools* (links to the other consoles) — every page saying "Operator" and none offering
a tenant's content.
**Size.** M · **Depends on.** WP-11.3, WP-11.2
**Read first.** deep-dives/09-one-console.md (Operations); 08 §9 (the lifecycle and what a review comment must contain), §10; implementation/M8-domain-packs.md WP-8.1 ("Trust tier": the body of the approving transition); 06 §6.3, §6.8; 02 §6
(the rows for registry, evaluations, evaluators, models, tenants, service clients, kill switch), §15, §21.5, §21.6; 03 §4 (`evals.evaluation_runs`,
`control.model_profiles`); 04 §4.7, §5.3; then, from WP-11.3: `console/web/src/api/client.ts`, `console/web/src/render/`,
`console/web/src/components/Refusal.tsx`, `console/web/src/components/Share.tsx`, `console/web/src/auth/StepUpGate.tsx`,
`console/web/src/app/links.ts`, `console/web/src/messages/en.ts`, `console/web/src/test/support.tsx`, `console/web/e2e/support/stack.ts`,
`console/web/e2e/support/keyboard.ts`.

### Deliverables

Every file named `<area>` below was created empty by WP-11.3 (`src/api/<area>.ts`, `src/app/routes/<area>.tsx`, `src/messages/<area>.ts`, `e2e/fixtures/<area>.ts`) and is filled here; nothing shared is edited.

| File | Content |
|---|---|
| `console/web/src/api/operations.ts` | `listReleases` (`GET /v1/registry/releases`), `getRelease` (`GET /v1/registry/releases/{release_id}`), `transitionRelease` (`POST /v1/registry/releases/{release_id}/transitions`), `listEvaluationRuns` (`GET /v1/admin/evaluations/runs`), `getEvaluationRun` (`GET /v1/admin/evaluations/runs/{run_id}`), `compareRuns` (`GET /v1/admin/evaluations/runs/{run_id}/compare/{other_run_id}`), `approveBaseline` (`POST /v1/admin/evaluations/runs/{run_id}/baseline`), `listEvaluators` (`GET /v1/admin/evaluators`), `listModelProfiles` (`GET /v1/admin/models/profiles`), `listTenants` (`GET /v1/admin/tenants`), `setTenantStatus` (`POST /v1/admin/tenants/{tenant_id}/status`), `requestPurge` (`POST /v1/admin/tenants/{tenant_id}/purge`), `listServiceClients` (`GET /v1/admin/tenants/{tenant_id}/service-clients`), `putServiceClient` (`PUT /v1/admin/tenants/{tenant_id}/service-clients/{client_id}`), `listTenantChanges` (`GET /v1/admin/changes?tenant_id=`), `listTenantPacks` (`GET /v1/admin/tenants/{tenant_id}/packs`; the same endpoint as WP-11.7's function of that name, wrapped again here because the two work packages do not depend on each other) |
| `console/web/src/pages/operations/ReleasesPage.tsx` | Route `/operations/releases` |
| `console/web/src/pages/operations/ReleasePage.tsx` | Route `/operations/releases/:releaseId` |
| `console/web/src/pages/operations/EvaluationsPage.tsx`, `RunPage.tsx` | Routes `/operations/evaluations` and `/operations/evaluations/:runId` (with compare) |
| `console/web/src/pages/operations/EvaluatorsPage.tsx` | Route `/operations/evaluators` |
| `console/web/src/pages/operations/ModelsPage.tsx` | Route `/operations/models` |
| `console/web/src/pages/operations/TenantsPage.tsx`, `TenantPage.tsx` | Routes `/operations/tenants` and `/operations/tenants/:tenantId` |
| `console/web/src/pages/operations/ToolsPage.tsx` | Route `/operations/tools` |
| `console/web/src/components/operations/` | `OperatorLabel`, `ReleaseReviewView`, `GatesTable`, `FlipsView`, `ReviewComposer`, `composeReviewComment.ts`, `TransitionButtons`, `RunCases`, `CompareView`, `BaselineForm`, `StatusForm`, `PurgeForm`, `ServiceClientsTable`, `ServiceClientForm` |
| `console/web/src/app/routes/operations.tsx` | The element of each route above, in place of `Placeholder` (WP-11.3's `navigation.ts` already holds their rows: operator plane only, `useMe().plane === "operator"`, and the permission `platform.registry.read` for releases, runs, judges and models, `platform.tenants.manage` for tenants, none for tools) |
| `console/web/src/messages/operations.ts` | Keys under `operations.*` |
| `console/web/e2e/operations.spec.ts` | Journeys below |
| `console/web/e2e/fixtures/operations.ts` | `FIXTURES` of the fake platform API (WP-11.3) per endpoint for the nine routes of the area (`/operations/releases`, `/operations/releases/rel_fixture`, `/operations/evaluations`, `/operations/evaluations/evr_fixture`, `/operations/evaluators`, `/operations/models`, `/operations/tenants`, `/operations/tenants/globex`, `/operations/tools`) |
| Tests beside each file | Below |

### Specification notes

- **Common.** Every page here shows `OperatorLabel` ("Operator") above its `h1` and is shown to the operator plane only; on a tenant-plane session the
  address answers with `Refusal` (`scope.operator_only`) and the page makes no call. One `h1`; refusals through `Refusal`; platform text through
  `PlainText`; console text from `messages/en.ts`. No page here calls an endpoint that returns a tenant's requests, records, conversations, documents,
  review items, findings or audit events, and none links to a page that would; the only tenant data shown is administrative state. A form that sends a
  non-`GET` is wrapped in `StepUpGate` (limit `admin_max_age_seconds`), as is the release transition (02 §6: `POST …/transitions` needs a
  recent sign-in).
- **Releases — list** (`/operations/releases`). `listReleases` with filters `status` (the lifecycle's states; also read from the address, `?status=security_review`, the link of *My work*) and `pack`; newest first; "Show more" by
  cursor. Columns: `release_id` (link), `pack_id`, `version`, `status` in words, `trust_tier`, `submitted_by`, `submitted_at`, `status_changed_at`.
  The list fetches no release. Empty: "No releases match."
- **Releases — one release** (`/operations/releases/{release_id}`). `getRelease` once. Header: pack, version, status, trust tier, submitter, dates,
  and the transition history as returned (from, to, who, when, comment as text). `ReleaseReviewView` shows `review`: **Validation** (errors, then each
  warning: `rule`, `path`, `message`); **Evaluation runs** (`GatesTable` per run: `suite_id`, `mode`, `case_count`, "Passed" or "Failed", each gate's
  `metric`, `op`, `threshold`, `actual`, and the interval through `Share` when `low` and `high` are given, plus the run id as a link to
  `/operations/evaluations/{run_id}`; `FlipsView`: against `baseline_run_id` the cases that `to_fail`, `to_pass`, were `removed` and `added`, counts
  first, ids as text; `critical_to_fail` in a labelled box, "Critical cases that now fail: …"); **Baselines approved since the last active release**
  (run id, suite, mode, `approved_at`, `reason`, what it removed and how many turned to fail, and who approved: `approved_by` starting `sub:` reads
  "Approved by a person (<id>)", starting `cli:` reads "Approved by the command line (<name>)" and is marked "Not checked against the reviewer: the command records a name, not a person"); **Containment** (`stored`, `failed_checks`); **What
  changes** (capabilities added, removed, changed; `permissions_added`; `sensitive_permissions_added`; `egress_hosts_added`; `default_bindings_added`;
  the trust tier from and to). A release with no recorded runs says "No evaluation run is recorded for this release." Links with context `release`
  from `GET /console/config` are shown below (via the helper of WP-11.3). `404` is `Refusal`.
- **Releases — the review comment.** `ReviewComposer` appears when `status` is `security_review`, `review.cannot_review` is `null` and the caller holds
  `platform.registry.review`; when `cannot_review` is `"submitter"` it shows the form disabled with "You submitted this release; someone else must review it", and when it is
  `"approved_a_baseline"` disabled with "You approved a baseline this release must name; someone else must sign the release off" (the platform refuses the transition for the same reason, `baseline.self_approval`). It
  holds: one checkbox per warning, "Accept warning <rule> (<path>)" (all unticked); one checkbox per baseline, "I have seen the baseline <run_id>: it
  removed <n> and turned <m> to fail" (unticked); a select "Trust tier decided" listing `trusted_in_process` and `isolated_remote` with none selected;
  a labelled text area "Your review" (the checklist, the control owner's and the system-of-record owner's sign-offs, in the reviewer's words). The
  composed comment, shown in a read-only block before sending, is exactly: line 1 `Trust tier decided: <tier>`; then one line per ticked warning
  `Warning <rule> accepted`; then one line per ticked baseline `Baseline <run_id> seen: removed <n>, turned to fail <m>`; then an empty line and the
  free text. `composeReviewComment(inputs)` builds it (pure, tested). "Approve" is disabled until every warning is ticked and every baseline is
  ticked, a tier is chosen and the text is not empty, and says what is missing; the page does not decide that a warning may be left unaccepted — the
  platform does, and its refusal (`422` or `409`) is shown in its own words. "Reject" needs only the free text. The page composes the comment; the
  platform still checks it.
- **Releases — transitions.** `TransitionButtons` shows only the moves the caller's permissions allow from the release's status, each a button:
  `draft`→`validated` is automatic (no button); `validated`→`security_review` ("Submit for review", `platform.registry.submit`, only for the
  submitter); `security_review`→`approved` and →`rejected` (the composer above; `platform.registry.review`); `approved`→`active`,
  `active`→`deprecated`, `deprecated`→`retired`, `suspended`→`active`, `deprecated`→`active` ("Reinstate", offered only when the release's pack has no active release; comment required; the same recent-sign-in rule as any transition) (`platform.registry.activate`; the person who suspended may not lift it: the
  platform says so and the page shows it); `active` or `deprecated`→`suspended` (`platform.killswitch`, reason required). A move that exists but is
  not allowed to this caller is shown disabled with the reason ("You need platform.registry.activate"). A button posts `{ "to", "comment" }`, and for `to: "approved"` also `"trust_tier"` — the tier the reviewer chose in the composer (the body of the approving transition, M8 WP-8.1 "Trust tier"; the comment still carries the line `Trust tier decided: <tier>`); moves
  other than approve and reject take a comment field (required for `rejected`, `suspended`, `retired`, `suspended`→`active`, `deprecated`→`active`). The `approved`→`active`
  button states the platform's preconditions in a sentence (signature, a passing run recorded for this release, a stored containment report with no
  failed check, no collision, the policy file); the platform checks them and the page shows what it answers. Errors: `409 conflict.state` (`details`
  in words), `403 policy.denied` ("You submitted this release", "You set this stop"), `403 permission.missing`, `422 request.invalid`,
  `401 auth.step_up_required` (the gate; nothing replayed). After `200` the release is shown in its new status.
- **Evaluation — runs** (`/operations/evaluations`). `listEvaluationRuns` with `suite`, `release_id`, `mode`, `since` and a checkbox "Only approved
  baselines" (`approved_baseline=true`); newest first; "Show more". Columns: `run_id` (link), `suite_id`, `suite_type`, `mode`, `release_id`, "Passed"
  or "Failed", `case_count`, `finished_at`, and "Baseline" with the approver ("a person" or "the command line") when `baseline_approved_at` is set.
  Fetches no run.
- **Evaluation — one run** (`/operations/evaluations/{run_id}`). `getEvaluationRun` once: the run row (`suite_id`, `suite_version`, `mode`, `git_sha`,
  `registry_revision`, `model_profiles`, `prompt_versions`, `metrics`, `started_at`, `finished_at`, `release_id` with a link, `passed`, `baseline_run_id` and, when set, `baseline_approved_at` and `baseline_approved_by`) and `GatesTable` over the row's `gates`
  (`metric`, `op`, `threshold`, `actual`, `passed`: the run row carries no interval, so none is drawn on this page);
  `RunCases`: the `cases` (`case_id`, `trial`, `passed`, `outcome`, `critical`, `details` as text) with a filter "Failed only" — ids and outcomes
  only, never a case's text (it is in the pack's repository, and the page says so). **Compare**: a labelled field for a second run id (or a pick from
  the runs of the same suite loaded when "Compare" is opened), `compareRuns(run_id, other_run_id)` calls the endpoint once when pressed; `CompareView`
  shows `to_fail`, `to_pass`, `removed`, `added`, `critical_to_fail` (counts and ids) and `sign_test_p` ("p = 0.03"; null reads "Not computed for a
  mock run").
- **Evaluation — approve as baseline.** `BaselineForm` (inside `StepUpGate`; only for holders of `platform.registry.review`, else disabled with "You
  need platform.registry.review"): a reason of 10 to 500 characters (counter) and "Approve as baseline", which says "This run becomes what later runs
  of this suite are compared with. This is recorded under your name." It is disabled with the reason when the run did not pass ("Its own gates did not
  pass"), when it is already a baseline ("Approved by …, <date>"), and — when the run has a `release_id` — when the caller submitted that release (the
  page reads the release once, when the run page opens, to know; `baseline.self_approval` from the platform shows the same sentence). It posts
  `{ "reason" }`. `409 conflict.state` ("Only a run whose own gates passed can be approved"), `403 policy.denied` with
  `details.reason = "baseline.self_approval"`, `403 permission.missing`, `401` gate. After `200` the run shows who approved it and when.
- **Judges** (`/operations/evaluators`). `listEvaluators` once: `evaluator_id`, `evaluator_version`, `pack_id`, prompt id and version, `profile`,
  `provider_model`, `mode`, "Passed" or "Failed", `tpr` and `tnr` through `Share` beside their minimums `min_tpr` and `min_tnr`, `n_pass`, `n_fail`
  ("measured on 41 verdicts"), `validated_at`, and `valid_now`: false reads "Not valid now: the pinned model or the prompt version is no longer the
  one validated". Empty: "No judge is defined by an active pack."
- **Models** (`/operations/models`). `listModelProfiles` once: `profile`, `version`, `provider_model`, `retires_on`. A profile with `retires_in_days`
  of 60 or fewer says in words "Retires on <date>, in <n> days: move the profile to another model before then" (and "Retired on <date>" when
  negative); a profile with `served_mismatch_yesterday` above 0 says "Yesterday <n> calls were served by a model other than the one pinned". Neither
  is colour alone; both are text in the row and in a summary above the table ("2 profiles retire within 60 days; 1 was served a different model
  yesterday"). No retirement date reads "No retirement date known".
- **Tenants — list** (`/operations/tenants`). `listTenants` once, with the item of 02 §6: `tenant_id`, `display_name`, `status` in words with `status_reason` and `status_changed_at`, `purge_after` when set, `data_residency`, and `provisioning` (the provisioning checklist: each step with its result, as text), with a link
  to the tenant's page. (System tenants are not listed: the page does not send `include_system`.) Empty: "No tenants."
- **Tenants — one tenant** (`/operations/tenants/{tenant_id}`). From the list's cache (or one `listTenants` call) the administrative state only:
  `tenant_id`, `display_name`, `status`, `status_reason`, `status_changed_at`, `purge_after`, `data_residency` and the `provisioning` checklist; links with context `tenant` from `GET /console/config` (`useConsoleLinks`
  and `expandLink` of WP-11.3). `listTenantPacks(tenant_id)` once: the packs enabled for the tenant (`title`, `pack_id`, `version`, "Enabled" or "Disabled") and
  each capability's switch in words ("On", or "Off: switched off by <`by`> on <`at`>: <`reason`>", and "Stopped for every tenant" for `status` `suspended`),
  read-only: an operator switches nothing here (the tenant's switch is the tenant administrator's, WP-11.7). `listTenantChanges(tenant_id)` (`GET /v1/admin/changes?tenant_id=`) lists the tenant's held changes (kind, status, requested by,
  lapses) each linking to `/changes/{change_id}?tenant_id={tenant_id}` (WP-11.7). `listServiceClients(tenant_id)` once.
  - *Status* (`StatusForm`, inside `StepUpGate`): only the moves the platform makes — from `active`: Suspend; from `suspended`: Reactivate and Start
    offboarding; from `provisioning`, `offboarding` and `purged`: none, with the reason in words. A reason (at least 10 characters) is required;
    nothing is pre-selected. "Start offboarding" says "This sets the purge date and cancels the tenant's running workflows." It posts
    `{ "to": "suspended" | "active" | "offboarding", "reason" }`; `409 conflict.state` says the move is not allowed from this state.
  - *Purge* (`PurgeForm`, shown for an `offboarding` tenant): it says "A purge is authorised by two operators and carried out by the command
    `aep tenants purge` within seven days of the confirmation." "Request the purge" is disabled with the reason until `purge_after` has passed ("Not
    before <date>"). It posts `{ "reason" }` to `requestPurge`; `202` with `change_id` shows "Waiting for a second operator" and the link
    `/changes/{change_id}?tenant_id={tenant_id}`, where the second operator confirms (the decision belongs to WP-11.7's page; an operator cannot
    confirm their own request, `change.self`); `409 conflict.state` (not offboarding, `purge_after` not reached, or no export exists) is shown in
    words. The second operator finds the request under *Waiting for an operator* on `/changes` (WP-11.7: the list of `?scope=operator`, each row with its
    tenant) or by the link; nothing queues a notice for it, so the page tells the requester to ask a second operator to look there.
  - *Service clients* (`ServiceClientsTable`): `client_id`, `purpose`, `status`, `changed_by`, `changed_at`, `created_at` (the list item of 02 §21.5). `ServiceClientForm` (inside `StepUpGate`): a
    client id, a purpose of 10 to 200 characters and a status (`active` or `disabled`, none selected), `putServiceClient`; `409 conflict.state` ("This
    client id is registered to another tenant"), `422 request.invalid` ("This id is a sign-in application, not a machine client"). Disabling a client
    asks first ("Its callers are locked out at once").
- **Tools** (`/operations/tools`). `GET /console/config` through WP-11.3's hook: each link with `context` `none` as a title, its host in brackets,
  opening in a new context with `rel="noopener noreferrer"`. Links whose context needs an id (`tenant`, `request`, `trace`, `workflow`, `release`,
  `run`) are not offered here: they appear on the page that has the id. Which links the caller sees is the server's decision (their permission); the
  page filters nothing further. Empty: "No links are configured for you."

### Tests

Vitest and Testing Library, a test file beside each page and component, against a fake `fetch`. (refuses) marks the page's refusal test.

`ReleasesPage.test.tsx`: `lists releases newest first with status in words`; `filters by status and pack`; `the status is read from the address`; `list fetches no release`;
`names the operator plane`; `a tenant-plane session gets a refusal and no call` (refuses); `empty state is said in words`.

`ReleasePage.test.tsx`: `shows validation errors and each warning with rule and path`; `shows each run's gates with intervals`;
`shows flips against the baseline and critical ones in a box`; `shows baselines with who approved: person or command line, the command line marked as not checked against the reviewer`;
`shows containment and what changes`; `says when no run is recorded`; `404 shows the refusal` (refuses);
`links of context release are shown where the server returned them`.

`ReviewComposer.test.tsx`: `nothing is ticked or chosen on arrival`;
`approve is disabled until every warning and baseline is ticked, a tier is chosen and text is written`; `the composed comment is exact`;
`the comment names each accepted warning by rule id`; `the comment names each baseline by run id with what it removed`;
`the comment carries the trust tier decided and the free text`; `reject needs only the free text`;
`cannot_review submitter disables the form with its reason`; `cannot_review approved_a_baseline disables the form with its own reason`; `approve sends trust_tier with to approved`; `a refusal of the comment by the platform is shown in its words` (refuses);
`the transition needs the recent sign-in gate`. `composeReviewComment.test.ts`: `orders the lines tier, warnings, baselines, text`;
`omits nothing and invents nothing`; `a release with no warnings and no baselines still carries the tier and the text`.

`TransitionButtons.test.tsx`: `offers only the moves the caller's permissions allow`; `a move the caller may not make is disabled with the reason`;
`suspend needs a reason`; `activate states the preconditions`; `submitter and a reviewer who approved a baseline cannot review`; `409 shows the state error in words` (refuses);
`step-up challenge shows confirm it is you and replays nothing`.

`EvaluationsPage.test.tsx`: `lists runs with filters`; `only approved baselines filter sends approved_baseline`;
`baseline column says person or command line`; `list fetches no run`. `RunPage.test.tsx`: `shows gates and cases without any case text`; `gates carry no interval on the run page`;
`failed only filter`; `compare calls the endpoint once when pressed`; `compare shows flips and the sign test`;
`sign test null reads not computed for a mock run`; `approve needs a reason of ten characters`; `approve is disabled when the run did not pass`;
`approve is disabled for the submitter of the run's release`; `baseline.self_approval from the platform shows its sentence` (refuses);
`approve is behind the recent sign-in gate`; `approve shows who approved and when`; `an already approved run says so`.

`EvaluatorsPage.test.tsx`: `shows measured rates with intervals beside the minimums`; `valid_now false says why in words`; `empty state`.
`ModelsPage.test.tsx`: `a retirement within 60 days is said in words`; `a served mismatch is said in words`; `neither depends on colour`;
`no retirement date says so`; `summary counts both`.

`TenantsPage.test.tsx`: `lists tenants with status in words`; `system tenants are not requested`. `TenantPage.test.tsx`:
`shows administrative state only`; `offers only the moves the platform makes`; `status change needs a reason and posts to and reason`;
`offboarding warns what it does`; `purge is disabled until purge_after has passed`;
`purge request shows the change link and says a second operator must confirm and where to find it`;
`shows the tenant's packs and each capability's switch read-only`; `a suspended capability reads stopped for every tenant`; `no switch control is offered`; `purge 409 is shown in words` (refuses);
`service client form posts purpose and status`; `service client conflict is shown in words`; `disabling a client asks first`;
`every form is behind the recent sign-in gate`; `no call is made to a tenant's content`.

`ToolsPage.test.tsx`: `lists links of context none with their host`; `opens in a new context with noopener noreferrer`;
`links needing an id are not offered`; `empty state`.

Playwright (`operations.spec.ts`), fake platform API of WP-11.3 with the fixtures of `e2e/fixtures/operations.ts`, each journey signed in with `login(page, "<user>")`, keyboard only (`e2e/support/keyboard.ts`): `frank reviews carol's release` (open the release in
`security_review`, read the warning, the run with its interval and the baseline, tick each, choose the tier, write the text, read the composed
comment, Approve after confirming it is him, see `approved`); `carol cannot review her own release` (the form is disabled with the reason); `frank cannot approve a release whose baseline he approved` (disabled with its own reason);
`carol activates the approved release`; `frank approves a baseline for a passing run` (reason, Approve as baseline; the run shows "Approved by a
person"); `carol compares two runs`; `carol reads judges and models` (a retirement within 60 days is in words);
`carol suspends globex and asks to purge it` (the purge is disabled until the date; after it the change link); `carol registers a service client`;
`carol opens the tools page`. The suite also asserts, with `recordedRequests()`, that none of these journeys sends a request to a path under `/requests`, `/audit-events`,
`/guard-findings` or `/quality/reviews`.

### Acceptance

Automated proof is `make console-test`. The real-stack steps use the seeded users, `sample_pack` and commands of earlier milestones; each names the command that creates its state. A release in
`security_review` is made by building and submitting a copy of `domain_packs/sample_pack` with a higher `version` (`aep pack build`, `aep registry submit`) and moving it to
`security_review` (`aep registry transition`, WP-8.1). Evaluation runs, baselines, flips and containment results *for a release*, a purge request (it needs an offboarding tenant
with an export), and a retirement within 60 days are proved on fixtures only (`operations.spec.ts` and the Vitest pages); the release page of a fresh submission shows its validation report
and says "No evaluation run is recorded for this release."

```bash
make console-test
make aep-up && make aep-durable-up
AEP_ENV=dev uv run aep eval run --suite sample.routing --mode mock        # a run for the evaluation pages (WP-7.2)
# then, in a browser at http://localhost:3100 (carol and frank are operators of the local stack), each step by keyboard:
#   carol: every page says "Operator" above its heading; /operations/releases lists releases; open the one in security_review
#   frank: open it — the validation report and its warnings; tick the warning, choose a tier, write the review; the comment block reads
#          "Trust tier decided: …", "Warning <rule> accepted", then the text; Approve after "Confirm it is you"; status approved
#          (whoever submitted the release sees the form disabled with "You submitted this release; someone else must review it")
#   carol: activate it; open /operations/evaluations, open the mock run — its gates; if it passed, Approve as baseline with a reason (the run shows "Approved by a person")
#   carol: /operations/evaluators and /operations/models — the judges (an empty list is "No judge is defined by an active pack." until validated) and the profiles with their retirement dates
#   carol: /operations/tenants/globex — suspend with a reason, reactivate; register a service client
#   carol: /operations/tools — links to Keycloak's console, Grafana, Temporal and LiteLLM (the collections-portal entry is listed, and is not opened here)
#   olga or alice: type /operations/releases — a refusal, and no Operations entry in the navigation
# Record each journey's result in the report (works / does not, with the release or run id).
```

### Out of scope

Submitting a release (a pipeline's job: `POST /v1/registry/releases`); validating a manifest; the kill switch outside a release's `suspended`
transition (`POST /v1/admin/kill-switch`); provisioning a tenant; an operator reading or changing a tenant's settings, requests or audit events;
confirming a purge (WP-11.7's change page) and carrying it out (the command); editing a model profile; a dashboard builder; embedding other consoles.

### Pitfalls

- The release page composes the comment but the platform still checks it. Never decide in the page that a release may be approved, and show the
  platform's refusal in its own words.
- Nothing is ticked and nothing is chosen in advance; the reviewer is the second person a change of baseline needs, and a pre-ticked box defeats that. A person who approved a baseline the release must name does not sign the release off: show `cannot_review`, and show the platform's refusal if it comes.
- An operator's page must say "Operator" and must never offer a tenant's content: no request, record, conversation, document, review item, finding or
  audit event, and no link to one. A test records every call the pages make.
- The baseline's approver is `sub:<id>` for a person and `cli:<name>` for the command; say which, in words.
- A run's cases are ids and outcomes only; do not look for a case's text or try to fetch it.
- A model retirement within 60 days and a served mismatch are said in words, not only coloured or iconised.
- `clients/typescript/src/generated/schema.d.ts` is generated: run `make aep-clients` when the work package starts and again after any endpoint change, never edit the file by hand, and resolve a merge conflict in it by regenerating.
- A purge is requested here and confirmed by a different operator elsewhere; never offer the requester a confirm control, and never claim a purge was
  carried out: the command does that.
- Transitions and every form here need a recent sign-in: wrap them in `StepUpGate`, and never replay a refused call.
