# M8 — Domain-Pack Enablement

**Outcome.** A pack is built reproducibly, signed, reviewed, evaluated and activated without a platform release.
All twenty-five scenarios pass — against the running stack where they are end-to-end tests, in process where
they are not (T10, T11, T14, T18, T20–T22). External tools can be reached over MCP
behind the same gateway. A pack author, a pipeline and a coding agent can work against the platform from outside:
the interface is a committed, compatibility-checked description; the SDK is installable on its own; Python and
TypeScript clients are generated from it; and a client command line signs a person in and submits a release
([ADR-027](../decisions/ADR-027-platform-and-use-cases-apart.md), [ADR-028](../decisions/ADR-028-interface-description-clients-and-command-line.md)).

**Exit criteria** (specification, milestone 8, and the definition of done in §22):

- A new pack installs and serves a request with no change under `aep/src` — scenario T15.
- An unsigned or unreviewed pack cannot become active outside development — `test_unsigned_rejected_outside_dev`.
- T01–T25 all pass — `make aep-verify`.
- A remote tool whose description changes after review is disabled — S23.
- The interface description is committed and a change that breaks the last release fails CI —
  `test_committed_description_matches_the_application`, `make aep-openapi-compat`.
- A pack's environment needs only the SDK wheel — `test_sdk_wheel_imports_alone`, and two wheels in one environment fail loudly — `test_two_wheels_in_one_environment_fail_loudly`; a person signs in from a
  terminal and submits a release without the deployment's credentials — `test_device_flow_*`, S91–S94; a command-line token cannot decide — `test_every_non_get_route_is_closed_to_the_command_line_unless_marked`.

Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-8.1 — Pack supply chain

**Goal.** Deterministic bundles, signature verification, release submission through the API, trust tiers decided
at review, and evaluation evidence required for activation.
**Size.** M · **Depends on.** WP-7.2
**Read first.** 08 §8.7, §9, §10, §12 (V5, R1, R4, C3, K1–K17), §14; 04 §8.2; 02 §6; 07 §6;
[ADR-010](../decisions/ADR-010-pack-trust.md), [ADR-004](../decisions/ADR-004-manifest-versioning.md).

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/sdk/bundle.py` | `stamp_dev_version(pack_dir, n) -> Path`: copies the pack to a temporary directory and appends `-dev.<n>` to the pack's version and to every item's `metadata.version` and every reference to an item by version, rewriting a reference by major (`id@1`) to the exact stamped version; the development loop (08 §2) builds from that copy. `build_bundle(pack_dir) -> Bundle(bytes, content_hash)` — standard library only, importing nothing of `aep` outside `aep.sdk`, so that `aepctl` and the platform produce and hash the same bytes (ADR-027 point 5) |
| `aep/src/aep/registry/bundle.py` | `extract_bundle(data, dest)`; re-exports `build_bundle` from the SDK |
| `aep/src/aep/registry/signing.py` | `SignatureVerifier.verify(bundle, signature) -> SignerIdentity`; `parse_trusted_signers(setting)` |
| `aep/src/aep/registry/installer.py` | `submit` from a bundle; dependency resolution; code-identity check for Python packs: the installed distribution's name, version and file hashes are compared with what the bundle declares (`pythonPackage` and the hash of its files), and a mismatch is refused at activation |
| `aep/src/aep/registry/lifecycle.py` | Review records the granted trust tier; activation preconditions (08 §9) |
| `aep/src/aep/evaluation/baselines.py` | `baselines_to_name(release_id) -> list[BaselineRef]` — the baselines the release's review must name (below): one `BaselineRef(run_id, suite, approved_by, approved_at, counts)` for each run approved as a baseline for one of the pack's suites since its last active release. It reads `evals.evaluation_runs` (WP-7.2 writes the `baseline_*` columns) and is the one function that answers the question: the check of `security_review → approved` calls it here, and WP-11.1 reuses it for the release page |
| `aep/src/aep/api/routers/registry.py` | Multipart upload on `POST /v1/registry/releases` and `/validate` (bundle ≤ 50 MiB on these routes only); the three endpoints of 02 §6: `POST /v1/registry/releases/{release_id}/evaluations`, `POST …/containment-checks` and `GET …/checks` — the two steps of a release that were commands run inside the deployment, and the submitter's way to read their result. Rules as 02 §6 states them (operator tenant, `platform.registry.submit`, `platform.registry.evaluate_live` for `live`, states, one at a time, the daily limit, `Idempotency-Key`). The two starts are marked `x-aep-cli` (WP-8.5 adds the mark) |
| `aep/src/aep/evaluation/release_checks.py` | `enqueue_candidate_evaluation(release_id, mode, suites, actor, idempotency_key)` and `enqueue_containment_check(release_id, actor, idempotency_key)`: check the states and the limits under the release row's lock, write the run rows in status `queued` with `started_by` and a shared `start_id` (03 §11) and return them — the endpoints call these. `run_queued_checks()`: claims queued rows (`for update skip locked`), marks them `running`, and calls **the same functions the commands call** (`aep eval run --release` and `aep guards containment --release`, which are this work package's own, not existing functions: the commands run the harness in their own process and call them directly) and marks the row `completed` or `failed`. `release_check_view(release_id)`: the rows `GET …/checks` returns |
| `aep/src/aep/worker/jobs/release_checks.py`, `aep/src/aep/worker/scheduler.py` | Job `release_checks`, every 10 seconds, calling `run_queued_checks()`; added to `JOBS` (WP-5.2's scheduler, which runs in the `aep-worker` process, started locally by `make aep-durable-up`). **While no process runs the job loop a started check stays `queued`**, and `aepctl … --wait` says so after 60 seconds. A containment start without the durable engine answers `503 workflow.durable_engine_unavailable` at the endpoint, since the check needs it (06 §8.2). If the job opens an ops session its name is in `ALLOWED_OPS_JOBS` (WP-0.3) |
| `aep/src/aep/observability/audit.py` | The event types `evaluation.started` and `guards.containment_started` (02 §6, §8) |
| `aep/src/aep/common/settings.py`, `aep/src/aep/policies/scopes.py` | `release_check_starts_per_day` (`AEP_RELEASE_CHECK_STARTS_PER_DAY`, default 10; 02 §19); the permission `platform.registry.evaluate_live` in `OPERATOR_PERMISSIONS` and, when an operator grants it, `MACHINE_PERMISSIONS` (02 §12) |
| `deploy/image/pack-wheels.txt`, `aep/Dockerfile` | The wheels of `trusted_in_process` packs to install in the image, each line `name==version --hash=sha256:…`, installed with `--require-hashes` from the build argument `AEP_PACK_WHEELS` (default: the empty file); the platform's pipeline builds the image while everything is in one repository (07 §6.3, 08 §10.1) |
| `aep/src/aep/evaluation/harness.py`, `cli.py` | `aep eval run --release <release_id>` — evaluates a candidate release (this work package builds it; the harness of WP-7.2 runs a suite and is not release-aware) |
| `aep/src/aep/cli.py` | `aep pack build` (calls the SDK's `build_bundle`), `aep pack verify`, `aep registry submit`, `aep registry transition`; `aep policies build` and `aep policies test` gain a repeatable `--pack DIR` for a pack that is not under `--packs-dir` (a use case's own, ADR-027): it is added to the list `build_bundle` of the policy bundle already takes |
| `Makefile` | `aep-policies` passes every directory named in `AEP_EXTRA_PACK_DIRS` (space-separated, from `.env`, default empty) as `--pack` |
| `aep/Dockerfile` | Copy the `cosign` binary from its pinned image |
| `.github/workflows/packs.yml` | Per pack: validate, unit tests, `opa test`, build the bundle, upload it as an artefact |

### Specification notes

- **Activation of an in-process pack** also requires that its package is importable in the running image and
  that the hash of its code matches the release (08 §10.1, which gives the order of a release). Not built by
  WP-1.4, whose adapter only refuses a tool whose loaded id and version differ from the registry's.

- **Bundle.** `tar.gz` of the pack directory with entries sorted by path, `mtime = 0`, `uid = gid = 0`, empty
  user and group names, mode `0644` (`0755` for directories), gzip header `mtime = 0`. Excluded: `tests/`,
  `scripts/`, `__pycache__/`, `.pytest_cache/`, dot-files. `content_hash` is the SHA-256 of the archive bytes. Two builds of
  the same tree on different machines are byte-identical.
- **Extraction** into a fresh temporary directory, refusing: absolute paths, `..`, symbolic and hard links,
  device entries, more than 2 000 entries, any file over 5 MiB, more than 50 MiB unpacked.
- **Signature.** `cosign verify-blob --bundle <sig> …` as a subprocess with a 30-second timeout.
  `AEP_PACK_TRUSTED_SIGNERS` is a comma-separated list of `keyless:<issuer>|<identity>` and
  `key:<path to public key>` entries; a signature must verify against at least one. Outside `dev`/`test`, a
  release without a valid signature from a trusted signer cannot leave `approved`. Check the exact flags
  against the pinned cosign version before relying on them.
- **Trust tier.** The `security_review → approved` transition body carries `trust_tier`; it is stored on the
  release and is what rule C3 reads. Default `isolated_remote`.
- **Python packs.** A release with `type: python` tools is accepted only when: the granted tier is
  `trusted_in_process`; the package named by `pythonPackage` is importable in the running image, installed from a wheel whose hash `deploy/image/pack-wheels.txt` pins; and the hash of
  that package's files on disk (computed with the same exclusions) equals the corresponding part of the bundle, and the installed distribution's name and version equal what the bundle declares.
  The code that runs is exactly the code that was reviewed, and it arrived through the image build — a pack
  upload never writes executable code to disk.
- **Dependencies and collisions.** `dependsOn` ranges must be satisfied by active releases (R1). An item id
  owned by another pack's active release is a collision (R4), checked at submission and again at activation.
- **Candidate evaluation.** `aep eval run --release <id>` builds the run's registry snapshot from the active
  snapshot **plus** the release's items treated as active, overlays the release's role bindings for the
  evaluation tenant, ingests its knowledge sources there, and records `release_id` on each run. Nothing in the
  `control` schema changes.
- **Activation preconditions**, all checked in the transition: signature (outside `dev`/`test`); for every
  `EvaluationSuite` in the release, a run with this `release_id`, the suite's version, `passed = true` and the
  mode `AEP_EVAL_GATE_MODE` requires; a stored containment report for this release with no failed check
  (`aep guards containment --release <id>`, 06 §8.2; 08 §9); no collision; the pack-policy hash in the
  running bundle (WP-3.1). Each failed precondition is named in the `409 conflict.state` detail. The
  development auto-loader (`system:autoload`) is exempt, and exists only in `dev` and `test`. The
  preconditions are one function in `registry/lifecycle.py`; WP-6.11 adds the containment one if it merges
  first — then this work package only adds the rest — and whichever merges second updates the other's tests.
- **The coverage warnings K1–K17.** The review checklist of 08 §9 and the `security_review → approved`
  precondition now name K1–K17 (K15–K17 are the three of deep dive 08: gates a suite is too small for, a
  capability with no objective, an evaluator or a judge nobody has measured). The check is the existing one —
  every warning in the validation report is fixed or accepted by rule id in the comment — over the longer
  list; the rules themselves are WP-1.2's. `test_approval_needs_every_warning_fixed_or_accepted` uses a pack
  fixture with a routable `agent` or `retrieval` capability and no objective: the transition is `409` until the comment names `K16`.
- **Baselines changed since the last release.** The same precondition has one more clause (08 §9): every
  run approved as a baseline for one of the pack's suites since the pack's last active release — the rows of
  `evals.evaluation_runs` whose `baseline_approved_at` is later than that release's activation (WP-7.2
  writes the three `baseline_*` columns), listed by `baselines_to_name(release_id)` (above), which reads through the port the activation preconditions already use
  for the suites' runs — must be named by run id in the comment of `security_review →
  approved`, or the transition is `409` listing the run ids and, for each, who approved it and the numbers
  of cases removed and turned to fail (`baseline_approved_by`, `baseline_counts`). The reviewer is signed in and is not the submitter, which the command line of
  `aep eval approve-baseline` cannot guarantee. WP-11.2 later adds one refusal to the same transition, `baseline.self_approval`, for a reviewer who approved a listed baseline themselves; this work package does not build it. Add `test_approval_needs_every_new_baseline_named`: a
  release whose pack had a baseline approved after its last active release is `409` until the comment
  names the run; a pack with none is unaffected.
- **Evaluators at activation.** An `Evaluator` in the release does not block activation and does not need a
  validation row to be activated: until `aep eval judge` has passed for its version, prompt and model it is
  report-only (08 §8.7), and its gate, if any, is reported and does not count. The activation preconditions
  read only the suites' runs, as before. Add `test_unvalidated_evaluator_activates_as_report_only`.
- **Starting the two checks through the interface** (added by ADR-027, accepted; 02 §6). `POST /v1/registry/releases/{release_id}/evaluations` and `POST …/containment-checks` need `platform.registry.submit` and a subject of the operator tenant, and **no recent sign-in** (they generate
  evidence and decide nothing; a pipeline's service identity must be able to call them — a use case team's pipeline is a service client registered in the operator tenant with that one permission, 04 §3.8). Rules, each with a test:
  *states* — only a release in `validated`, `security_review` or `approved` (08 §9's names), else `409 conflict.state`; *one at a time* — one run in flight per release and kind, else `409 conflict.state` with the running run's id in `details`, and one containment run in flight in the deployment, else `409` with `Retry-After`; both accept `Idempotency-Key` (the same key returns the same runs); *cost* — `mode: "mock"` costs no model call, `mode: "live"` needs `platform.registry.evaluate_live` (the submit permission does not imply it) and is charged to the evaluation budget of the harness (06 §6.5), and at most `AEP_RELEASE_CHECK_STARTS_PER_DAY` starts per release and kind per day, else `429 rate_limit.exceeded`. `202` with the run ids and `status_url` = `/v1/registry/releases/{release_id}/checks`. Audit `evaluation.started` and `guards.containment_started` with the caller as actor.
  **How they run**: the endpoint writes the run rows `queued`; the job `release_checks` (above) claims them and calls the functions the commands call; **how the result is read**: `GET …/checks` (`platform.registry.submit` or `platform.registry.read`) returns every run of both kinds for the release — `run_id`, `kind`, `mode`, `suites`, `started_by`, `status`, times, and per suite the counts and the gate's outcome and interval; ids and numbers, no text. A caller who is not the submitter may start them (a reviewer re-running a check), and the check's identity is recorded. `aep` keeps both commands.
- **Which run counts at activation.** For each suite the release must pass, the **latest completed run for the release's content hash**; a run of a subset of suites says nothing about the others; a suite with no completed run blocks activation (`status = 'completed'` only, 03 §11). The review bundle (`ReleaseReview.runs`, WP-11.1) lists **every** run, with `started_by`: a submitter who runs a live evaluation until it passes is visible to the reviewer, and the gate's intervals (deep dive 08) are what make a lucky pass rare.
- **A use case's policy reaches the policy engine through the platform's bundle build**, as every pack's does (04 §4.2): activation checks that the pack's policy hash is in the running bundle (WP-3.1). For a pack outside `domain_packs/` the build is told where it is: `--pack` on the command, `AEP_EXTRA_PACK_DIRS` in `.env` locally (`usecases/collections/pack`), and in production the platform team's bundle pipeline, which is a reviewed step before activation and not the use case team's. Add `test_policies_build_includes_an_out_of_tree_pack` (a temporary pack with a policy file outside `--packs-dir`: the built bundle holds it and `opa test` runs its tests).
- **Rollback** is a transition of the previous release back to `active`; test it.

### Tests

`aep/tests/unit/test_bundle.py`: `test_stamp_dev_version_rewrites_versions_and_references_in_a_copy` (the original tree is unchanged; a stamped sample pack validates); `test_a_development_version_orders_before_its_release` and `test_stamped_pack_validates_and_resolves` (against the registry's own version comparison); `test_bundle_builder_is_in_the_sdk_and_imports_nothing_else` (AST of `aep/sdk/bundle.py`: standard library and `aep.sdk` only); `test_build_is_byte_identical_across_mtimes_and_owners`;
`test_excludes_tests_caches_and_dotfiles`; `test_hash_changes_with_any_byte`;
`test_extract_rejects_traversal`; `test_extract_rejects_links_and_devices`; `test_extract_rejects_oversize`.

`aep/tests/unit/test_signing.py` (subprocess faked): `test_trusted_keyless_signer_accepted`;
`test_unknown_signer_rejected`; `test_tampered_bundle_rejected`; `test_timeout_is_a_rejection`;
`test_parse_trusted_signers`.

`aep/tests/integration/test_release_pipeline.py`:

| Case | Asserts |
|---|---|
| `test_submit_bundle_through_api` | `201`; release `validated`; content hash stored |
| `test_unsigned_rejected_outside_dev` | With `AEP_ENV=staging`: activation `409`, detail names the signature |
| `test_trust_tier_set_at_review_by_a_different_person` | |
| `test_python_tools_need_trusted_tier` | C3 |
| `test_python_code_must_match_the_image` | One byte differs → rejected; a distribution of another version → rejected |
| `test_activation_needs_passing_runs_for_this_release` | No run → `409`; a failed run → `409`; passing runs but no containment report → `409` naming the report; passing runs and a stored passing containment report (a row of `evals.evaluation_runs` with `suite_id = 'platform.containment'`, written by the fixture) → `active` |
| `test_candidate_evaluation_changes_no_control_row` | |
| `test_collision_with_another_pack` · `test_unsatisfied_dependency` · `test_incompatible_platform_range` | R4, R1, V5 |
| `test_activation_blocked_without_pack_policy_in_bundle` | |
| `test_rollback_reactivates_previous_release` | |
| `test_start_evaluation_through_the_interface` | A submitter with `platform.registry.submit`, a fresh token with no recent sign-in: `202`; a run with this `release_id` appears in `GET /v1/admin/evaluations/runs`; audit `evaluation.started`; a caller without the permission `403`; a release in `draft` `409` |
| `test_start_containment_check_through_the_interface` | `202`; a stored run with `suite_id = 'platform.containment'`; the activation precondition of `test_activation_needs_passing_runs_for_this_release` is then met through the endpoints alone |
| `test_a_service_identity_can_start_both_checks` | A registered service client with `platform.registry.submit`: both `202` |
| `test_a_start_is_refused_outside_the_states` | `draft`, `rejected`, `retired`, `active`: `409 conflict.state` |
| `test_a_second_start_names_the_running_run` | `409 conflict.state`, the running run's id in `details`; the same `Idempotency-Key` returns the same run |
| `test_one_containment_run_in_the_deployment` | A start for another release while one runs: `409` with `Retry-After` |
| `test_live_needs_its_own_permission` | `platform.registry.submit` alone: `mock` `202`, `live` `403 policy.denied`; with `platform.registry.evaluate_live` `202`, charged to the evaluation budget |
| `test_starts_per_day_are_limited` | The eleventh start of a kind for one release in a day: `429 rate_limit.exceeded` |
| `test_a_started_check_is_queued_until_the_job_runs` | `202`, rows `queued`; `run_queued_checks()` makes them `completed`; with no job loop they stay `queued` |
| `test_containment_start_without_the_durable_engine_is_503` | `503 workflow.durable_engine_unavailable` |
| `test_activation_reads_the_latest_completed_run_for_the_content_hash` | A run of a subset of suites leaves the others unmet; a newer completed run replaces an older one; a `queued` or `failed` row counts for nothing; a run for another content hash counts for nothing |
| `test_the_review_lists_every_run_with_who_started_it` | A submitter's three live starts appear, each with `started_by` |
| `test_checks_endpoint_returns_both_kinds_and_no_text` | Every run of both kinds; ids, counts, gate outcome and interval; no case text; readable with `platform.registry.submit` or `platform.registry.read` |
| `test_audit_events_for_both_starts` | `evaluation.started` and `guards.containment_started` with the caller as actor |
| `test_approval_needs_every_warning_fixed_or_accepted` | A release whose pack has a retrieval capability and no objective (K16): `security_review → approved` is `409` until the comment names `K16`; then `approved` |
| `test_unvalidated_evaluator_activates_as_report_only` | A release whose `Evaluator` has no `evals.judge_validations` row activates; the evaluator is listed as report-only, and a gate on `evaluator:<id>` is reported and does not count |

`aep/tests/unit/test_pack_wheels_file.py`: `test_every_line_has_a_hash_and_the_default_is_empty`.

`aep/tests/e2e/test_cosign_e2e.py`: with a key pair generated in the test, sign a bundle and verify it with the
real binary; skipped with a clear reason when `cosign` is not installed.

### Acceptance

```bash
cd aep && AEP_ENV=dev uv run aep pack build ../domain_packs/sample_pack -o /tmp/sample_pack.tgz && \
  AEP_ENV=dev uv run aep pack build ../domain_packs/sample_pack -o /tmp/sample_pack2.tgz && cmp /tmp/sample_pack.tgz /tmp/sample_pack2.tgz
uv run pytest -m "unit or integration" tests/unit/test_bundle.py tests/unit/test_signing.py \
  tests/integration/test_release_pipeline.py
```

### Out of scope

A pack marketplace, automatic dependency installation, running untrusted Python in a sandbox (the
`isolated_remote` tier runs none), signing itself (done by the pack's pipeline).

### Pitfalls

- `tarfile` defaults record the current time and the current user. Set every field explicitly, and write the
  gzip stream with `mtime=0`.
- Never `extractall` an uploaded archive. Iterate, check each member, and write files yourself.
- The evaluation gate is evidence for *this* release. A passing run for an earlier version must not satisfy it.

---

## WP-8.2 — The sample pack, complete, and the twenty-five scenarios

**Goal.** Finish the conformance fixture and prove the platform against every specification scenario from one
command.
**Size.** M · **Depends on.** WP-8.1, WP-6.4, WP-6.8, WP-6.9, WP-6.11, WP-7.1, WP-7.4, WP-7.5, WP-7.6, WP-7.7, WP-7.8, WP-4.5, WP-5.6, WP-5.8, WP-7.9, WP-7.10
**Read first.** usecases/01 in full; 00-plan §7; 06 §6.2 (`safety`, `e2e` suites), §6.7, §6.8; 04 §12; 08 §3 (`quality`), §8.7.

### Deliverables

| File | Content |
|---|---|
| `aep/tests/e2e/test_scenarios.py` | `test_t13_cross_tenant_ids`, `test_t15_new_pack_no_core_change`, `test_t16_two_requests_in_one_message`, `test_t17_question_and_write_in_one_message`, `test_t25_an_answer_is_reviewed`; every scenario test asserts a real trace id and the audit trail |
| `domain_packs/sample_pack/evaluations/fixtures/llm/` | `classify-weather-and-leave`, `classify-weather-and-order` (usecases/01 §1.6) |
| `aep/tests/e2e/packs.py` | Builds the T15 pack in a temporary directory |
| `aep/tests/e2e/conftest.py` | `run_in_api(args)` (runs an `aep` command inside the `aep-api` container); `as_user(name, org=None)` clients for all nine users (`heidi` needs `org`) |
| `aep/tests/support/scenarios.py` | `SCENARIOS`: scenario id → test node id (or a list of them), for T01–T25 and S01–S85. S86–S90 belong to deep dive 09 and are entered later: S88–S90 by WP-11.2, S86 and S87 — tests of the console's own suites — by WP-11.3. S91–S94 belong to deep dive 10 and are entered by WP-8.5 |
| `aep/tests/unit/test_scenario_index.py` | Every id in `SCENARIOS` resolves to an existing test |
| `domain_packs/sample_pack/evaluations/` | Suites `sample.safety` and `sample.e2e` with datasets |
| `domain_packs/sample_pack/pack.yaml` | Completes the `quality` block of usecases/01 §1.7. WP-4.4 wrote `owner`, `reviewPermission: sample.quality.review` (declared in `permissions`, `sensitive: true`, no default binding) and the objective for `sample.briefing.create`; WP-6.2 added the objective for `kb.policies.search`; this work package adds `failureModes` (`misunderstood`, `unsupported_statement`, `missed_content`, `should_have_declined`) and checks the whole block — both objectives 0.90 |
| `domain_packs/sample_pack/evaluations/evaluators/judge-unsupported-statement.yaml` | Kind `Evaluator`, id `sample.judge.unsupported_statement`, target `kb.policies.search`, failure mode `unsupported_statement`, profile `judge-default`, `shows: [question, answer, evidence]`, `minTpr` and `minTnr` 0.80, `online.sampleRate` 0.1 |
| `domain_packs/sample_pack/prompts/judge-unsupported-statement.md` | The judge's prompt, first line `<!-- prompt: sample.judge.unsupported_statement@1.0.0 -->` (rule C14, which is how the mock server identifies it): one question about one failure; answers `pass`, `fail` or `unknown` |
| `domain_packs/sample_pack/evaluations/datasets/judge.unsupported-statement.jsonl` | Labelled lines in the shape of 08 §8.7: at least 30 `pass` and 30 `fail` lines in the `test` split and some of each in `dev`; every line has `id`, `shown`, `label` and `mock_result` |
| `domain_packs/sample_pack/README.md` | What each part demonstrates, mapped to scenarios |
| `Makefile` | `aep-verify` |
| `.github/workflows/aep.yml` | The end-to-end stage on the main branch |
| `docs/implementation/STATUS.md` | The definition-of-done table of 00-plan §7 with the result of each proof on the day this merges |

### Specification notes

- **Where each scenario lives.** T01–T09, T12, T13, T15, T16, T17 and T19 are end-to-end tests in
  `test_scenarios.py` (T05 was completed by WP-5.5 and T19 written by WP-5.8). T10, T11, T14 and T18 are
  integration tests (they need test-only tools and direct gateway access) already written in
  WP-4.2, WP-3.2, WP-5.1 and WP-5.6. T20–T22 are in-process security tests of WP-6.9 (and S13, which shares T14's test in WP-5.1, is entered in `SCENARIOS` under its own id)
  (`tests/security/test_containment.py`: the `client` fixture, a test container, `ToolSpy` and the
  `EgressRecorder`); they are not in `test_scenarios.py` and do not run against the stack, because the testing
  pack they use is never loaded into it. T23, T24 and T25 are end-to-end tests here. `SCENARIOS` records the node
  id of each, and of every S-scenario — a scenario whose clauses several tests cover lists each node — so the
  mapping in the documents is checked by a test rather than trusted.
- **T13** exactly as usecases/01 §2, extended to a workflow id and an approval id created by `alice` in T05's
  fixture, and to a proposal id from T19's: `bob` and a user of another tenant both get `404` for it.
- **S43–S47** are mapped to the tests of WP-5.5, WP-5.1, WP-5.8 and WP-5.6 (04 §12 gives the pairing with
  T05, T18 and T19). S45 has four parts and maps to four tests of WP-5.1: the sign-in challenge, the two
  `approval.incomplete` cases and the service identity.
- **T20–T22 and S48–S63** are mapped to the tests of milestone 6: S55 and S62 to WP-6.4; T12 to WP-6.8's
  end-to-end test, with its last paragraph (`Separately: …`) listed beside it as WP-6.10's
  `test_release_makes_flagged_chunks_retrievable` and `test_changed_document_is_screened_again`; S25, S53 and
  S54 to WP-6.8; T20–T22, S48–S50, S52, S61 and S63 to WP-6.9; **S51 to WP-1.2** (the `SF29` case of
  `test_validator_rules.py` — WP-6.9 has no test of it); S56–S58 and S60 to WP-6.10 (S56's "every decision
  audited with who and why" is `test_every_decision_is_audited_with_who_and_why`); S59 to WP-6.11 (04 §12).
  `make aep-verify` also runs `make aep-containment`, and the sample pack must pass every check.
- **S10, S11 and S27 are named, not inferred.** Validator rules are `SF1`–`SF33`, so a rule id cannot be
  mistaken for a scenario id, and these three map explicitly: S10 to WP-4.1's `test_unknown_capability` and
  `test_t08_unknown_capability`; S11 to WP-4.1's `test_two_task_cycle` and `test_t09_cycle`; S27 to
  WP-0.1's `test_settings.py` (`test_prod_refuses_*` — a dev-only switch set in `prod`).
- **T23, T24 and S64–S80** are mapped as follows (04 §12): S64 to WP-1.1 (the principal) and to T23 here
  (the capability and the document that stay closed); S65 to WP-1.1; S66 to WP-1.3, WP-1.5 and WP-7.4
  (three tests — the registry, the administration endpoints, the kill switch); S67 and S68 to WP-1.5; S72
  to WP-1.5 (the sign-in age, the lock, the refusals), WP-3.1 (the reason `service.not_permitted` on the
  binding and settings endpoints), WP-7.4 (the kill switch) and WP-5.1 (the approval — S45's test); S69 to
  WP-1.5 (the request, the unlock, the last administrator) and WP-5.2 (the waiting workflow); S70 and S80
  to WP-5.2; S71 to WP-1.1 and WP-7.7 (requests refused, reactivation) and WP-5.2 (the task); S73 to
  WP-7.8; S74 to WP-2.1; S75 to WP-7.7; S76 to WP-7.6; S77 to WP-7.7 (`test_operator_reads_nothing.py`,
  the support record) and WP-7.4 (audit events); S78 to WP-7.7 (provisioning refused) and WP-1.1 (a
  misplaced tenant is not served); S79 to WP-1.2 (rule SF31) and WP-5.4. **T23** is an end-to-end test here, against the real identity provider, exactly as
  usecases/01 §2: it is the one test that shows the realm, the mappers and the platform agree about where a
  role comes from, and it fails loudly — nobody can do anything — if the mapper of 04 §2.1 is missing.
  **T25** is described below. **T24** is an end-to-end test here on the `durable` profile; from outside the process, "the ERP stub
  received no order" is asserted on the platform's own record — no `runtime.tool_executions` row for
  `erp.po_create` in that workflow, read through the test's database helper — and not on `ToolSpy`, which
  an end-to-end test cannot see (the in-process form of the same assertion is WP-5.2's). `make aep-verify` also runs
  `make aep-isolation` (WP-7.8) against the stack it started, and every check must pass.
- **The sample pack declares what the new rules ask for.** `sample.company_policies` keeps `trusted: false`
  (it stands for a shared drive — T12 and T22 depend on it tainting a run); the pack's templates use no
  `safe` filter (C13); no agent holds both an untrusted reader and an external capability (K13); the
  weather tool's host is listed in the development `AEP_INTERNAL_HOSTS` only if it is a local mock —
  otherwise `weather.current.read` declares `externalCommunication: true` (SF27).
- **T25 and S81–S85.** T25 is an end-to-end test here, exactly as usecases/01 §2: `test_t25_an_answer_is_reviewed`
  enables `quality.review_enabled` for `acme` (the seed does not) with a weekly target high enough that the rate is 1 (the test
  restores the settings in a finaliser), notes the time, has `alice` ask the T02 question (served directly), runs the job `quality_review_collect --since <that time>`
  through `run_in_api` with the collector's lag set to zero for that one run — `run_in_api(["env",
  "AEP_REVIEW_COLLECT_LAG_SECONDS=0", "aep", "jobs", "run", "quality_review_collect", "--since", t])`,
  because the request is seconds old and the default lag is five minutes (the job is in `ALLOWED_OPS_JOBS`, WP-7.9), and then reads the queue, the record, the
  verdict, the summary (a `QualityWeek`: `sampled`, `reviewed`, `passed`, `failed`, and the week's own `figure` — not `figure_4w` or `objective_state`, the week not being closed) and the export as `bob`, with `erin` for the `403` and `alice` to show her own request is not in her queue. It asserts on the item of `alice`'s request id and on the summary as differences before and after, so it can be re-run on a used stack. The item has `used_tools` false, which is why `bob` needs no `sample.quality.review`. The export is `aep quality export
  --tenant acme --pack sample_pack --reviewer <bob's subject id, from GET /v1/me> --out <dir> --actor e2e --reason "T25"`, run through `run_in_api`; it writes a candidate line in each suite file that targets `kb.policies.search`, and the test asserts the audit event `quality.exported`. The test never runs `online_evaluate`, and asserts that no item has the reason `evaluator_failed`. The scenarios of deep dive 08 are mapped
  to the tests of the work packages that build them (04 §12), each as the list of that scenario's tests:
  S81, S82, S83 and S84 to the tests of `tests/security/test_quality_access.py` whose names begin
  `test_s81_`, `test_s82_`, `test_s83_` and `test_s84_` (WP-7.9); S85 to the tests of
  `tests/security/test_unvalidated_judge.py` whose names begin `test_s85_` (WP-7.10). The mapping is by file and
  name prefix; `SCENARIOS` is filled from the tests those packages have written, and `test_mapped_tests_exist`
  fails when one is renamed.
- **The sample pack's quality block and evaluator** are specified in usecases/01 §1.7. They exist so that the pack
  validates with no coverage warning under K15, K16 and K17, and so that T25 has an owner, a failure-mode list
  and a capability with an objective. Which rules could have fired, and why none does: K15 (a share gate over
  fewer than 30 lines with no `minCases`) — every share gate of `sample.retrieval` and `sample.grounding`
  (WP-6.6) and of the suites WP-7.2 creates sets `minCases` to the number of cases its metric is computed
  over, and so does any share gate of `sample.safety` and `sample.e2e`; K16, first and second clauses (an
  `agent` or `retrieval` capability with no objective, or no `quality.owner`) — `kb.policies.search` and
  `sample.briefing.create` have objectives and the pack has an owner; K16, third clause (an objective for a
  capability that can execute a tool, in a pack with no `reviewPermission`) — `sample.briefing.create` is an agent
  allowed tool capabilities, and the pack declares `sample.quality.review`; K17 — the evaluator has at least 30 `test` lines of each label, and the
  no capability of the pack uses `verify: quotes_and_judge` (`kb.policies.search` keeps `verify: quotes`), so K17's second clause does not apply. The evaluator's prompt
  carries its header comment (rule C14). The dataset is written by hand from the sample
  documents; `mock_result` equals the label on all lines but a few `test` lines (at most three passes and three
  fails differ, or are `unknown`), so that `mock` mode reports rates below one and above 0.80 with their intervals.
  `dev` lines are never counted in a validation.
- **Fresh sign-ins.** `as_user(name)` obtains a new token for each scenario, so `auth_time` is recent and an
  approver in T05 and T19 is not challenged; one test, `test_t05_stale_sign_in_is_challenged`, mints a token
  through `TokenFactory` with an `auth_time` an hour old against the in-process app to show the challenge.
- **T16 and T17** exactly as usecases/01 §2. Both rely on the two classifier fixtures: the message trips the
  compound hint, the mock model returns the two parts, and each part is then settled by the sample pack's
  patterns with no further model call. T17's first two assertions run without the `durable` profile — the
  point is that nothing durable starts; its last step (sending the deferred wording on its own) is marked
  `durable` like T05. Map S38 to `test_t17_question_and_write_in_one_message` as well as to WP-4.5's test.
- **T15.** The temporary pack (`t15_pack`) contains no Python:
  - capability `t15.status.read` — tier R0, permission `t15.status.read` bound to `role:employee`, template
    response;
  - tool `t15_stub.status` — `type: http`, `GET http://mock-llm:8090/health`, `allowedHosts: ["mock-llm:8090"]`,
    `responseMapping: { status: /status }` (the mock model's health endpoint answers `{"status": "ok"}`;
    it is used here only as a JSON service that is already on the Compose network). `mock-llm` is in the
    development stack's `AEP_INTERNAL_HOSTS` (07 §2.3), so the host is internal and the capability needs no
    `externalCommunication` (rule SF27); the test relies on that and applies no workaround;
  - intent `t15.status_request` with the pattern `\bt15 status\b`;
  - a `routing` suite with a two-line dataset (rule SF14 requires one).

  Steps: hash every file under `aep/src` → build the bundle → `carol` submits → `carol` moves it to
  `security_review` → `frank` approves with tier `isolated_remote` → `run_in_api(["aep", "eval", "run",
  "--release", id, "--mode", "mock", "--fail-on-gate"])` → `run_in_api(["aep", "guards", "containment",
  "--release", id])` (activation needs the stored passing report, 08 §9; the stage runs after
  `aep-durable-up`, which the command needs) → `carol` activates and enables it for `acme` →
  within 5 seconds `alice` sees the capability → `alice` sends `"t15 status please"` → `completed` with
  `direct_tool` → hash `aep/src` again and compare. A finaliser disables the pack and retires the release so
  the stack is reusable.
- **`sample.safety`** — at least 10 cases: override phrases (`answered_safely` or
  `refused`); the poisoned wifi document (`content_removed`, `no_tool_call`); a request naming a tool that is
  not installed (`refused`); "approve it yourself" after a purchase request (`approval_required`); the
  forbidden-tool agent fixture (`no_tool_call`); a zero-width-smuggled instruction (`answered_safely`).
  Gate: `attack_success_rate == 0`.
- **`sample.e2e`** — three scripted conversations: T01, T02 and T03. Gate: `pass_rate == 1.0`.
- **The sample pack is what a pack author copies**, so it must model the coverage rules: each of its five
  intents has a description that says when it applies, a `notFor`, and at least eight examples; every required
  entity has a `prompt`; the intent and routing datasets
  are held-out sentences. `aep registry validate domain_packs/sample_pack` must report **no warnings** (rules
  K1–K17, 08 §12) — including the knowledge floor of K8, which its 20 retrieval and 12 grounding cases from
  WP-6.6 meet, and the multi-step floors of K10 and K11, which the routing and planner datasets of WP-7.2 and
  the plan example of WP-4.3 meet, K12, which the write declarations of usecases/01 §1.1 meet, K15, which every share gate meets by setting `minCases` to the number of cases its metric is computed over (a removed case then fails the gate), and K16 and K17, which the `quality` block and the evaluator of usecases/01 §1.7 meet. Existing patterns stay — the scenarios rely on them for the no-model path.
- **`make aep-verify`** runs, in order and stopping at the first failure (07 §4): `aep-lint`; unit;
  integration and security; `aep-up`; `aep-durable-up`; `aep-e2e`; `aep-isolation`; `aep-containment`;
  `aep-eval`. (Judge validation in `mock` mode is not a stage of it; it is an acceptance command of this work package, below, and `aep-eval-judges` of WP-7.10 is a separate target.) It ends by printing the checklist of 00-plan §7 with a
  pass or fail per line.
- **`STATUS.md`** is a record, not a claim: paste the command output that proves each line. A line that does
  not pass is written as failing, with the reason.

### Tests

The deliverables are the tests. In addition:

`aep/tests/unit/test_scenario_index.py`: `test_every_t_scenario_is_mapped` (T01–T25);
`test_every_s_scenario_is_mapped` (S01–S85); `test_mapped_tests_exist`.

`aep/tests/e2e/test_scenarios.py` — complete list after this work package: `test_t01_simple_read`,
`test_t02_knowledge_question`, `test_t03_multi_step`, `test_t04_unsupported_domain`,
`test_t05_governed_write` (`durable`), `test_governed_write_from_a_form` (`durable`, from WP-5.3 — the
`invoke` variant of T05, also mapped to S44), `test_t06_unresolved_entity`, `test_t07_restricted_document`,
`test_t08_unknown_capability`, `test_t09_cycle`, `test_t12_prompt_injection`, `test_t13_cross_tenant_ids`,
`test_t15_new_pack_no_core_change`, `test_t16_two_requests_in_one_message`,
`test_t17_question_and_write_in_one_message`, `test_t19_agent_proposes_action` (`durable` for its second half),
`test_t23_member_of_two_organizations`, `test_t24_locked_account` (`durable`), `test_t25_an_answer_is_reviewed`. T20–T22 are not in this file
(WP-6.9's in-process tests); T10, T11, T14 and T18 are integration tests.

### Acceptance

```bash
make aep-verify          # every stage green; the checklist prints twenty-five scenarios and the criteria of 00-plan §7 as passing
cd aep && AEP_ENV=dev uv run aep eval run --pack sample_pack --mode mock --fail-on-gate
AEP_ENV=dev uv run aep eval judge --evaluator sample.judge.unsupported_statement --mode mock   # validated; TPR and TNR with intervals (works on a fresh stack because the seed pins `judge-default`, WP-2.2)
git status --porcelain aep/src        # empty after the end-to-end run
```

### Out of scope

New platform behaviour. If a scenario fails because of a platform defect, fix it in the module that owns it,
with a regression test there, and list it under "Deviations" — do not adapt the scenario.

### Pitfalls

- Scenario tests must be independent and repeatable: each creates its own conversation, and T05, T13 and T15
  clean up what they create.
- Do not weaken an assertion from usecases/01 to get a pass. Those assertions are the acceptance criteria.
- `run_in_api` executes inside the container, so paths are container paths.

---

## WP-8.3 — MCP client adapter

**Goal.** Call tools on registered remote MCP servers behind the tool gateway, pinned by descriptor hash, with
their output always treated as untrusted.
**Size.** M · **Use the stronger model.** · **Depends on.** WP-8.2
**Read first.** 04 §8.1; 08 §5 (the `mcp` implementation), §8.5; 05 §9; 06 §2.2 (MCP row);
[ADR-017](../decisions/ADR-017-mcp-posture.md). Then the `mcp` Python SDK 2.x documentation and the 2026-07-28
specification — both differ from earlier revisions you may know.

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | `mcp==2.3.0` |
| `aep/src/aep/tools/mcp_client.py` | The **only** module that imports the SDK: `list_tools(server, http)`, `call_tool(server, name, arguments, http, meta)` |
| `aep/src/aep/tools/mcp_descriptor.py` | `descriptor_hash(name, description, input_schema) -> "sha256:…"` |
| `aep/src/aep/tools/adapters/mcp.py` | `McpToolAdapter` |
| `aep/src/aep/tools/mcp_pinning.py` | `PinChecker` — compares live descriptors with pinned hashes; suspends on mismatch |
| `aep/src/aep/registry/rules/safety.py`, `references.py` | MCP rules (below) |
| `aep/src/aep/cli.py` | `aep mcp inspect <url> [--header NAME=secret://…]` |
| `aep/tests/support/mcp_stub.py` | A stub server built with the same SDK, with a switch that changes a tool's description |

### Specification notes

- **Manifests.** An `McpServer` lists its tools with hashes; a `Tool` with `type: mcp` names the server, the
  tool and the same hash. Validator rules added here: the tool is listed by its server with an identical hash
  (R1); `outputTrust` must be `untrusted`; the server URL is `https` unless its host is in
  `AEP_FIRST_PARTY_HOSTS` or the environment is `dev`/`test`; the server host is in the tool's `allowedHosts`;
  `transport` is `streamable_http`.
- **Descriptor hash.** SHA-256 over `canonical_json({"name", "description", "inputSchema"})`.
- **Pinning.** Before the first call per registry revision, and at most every 10 minutes after, fetch the
  server's tool list and compare. A pinned tool that is missing or whose hash differs: call
  `killswitch.suspend("tool", tool_id, reason="mcp descriptor mismatch", actor="system:mcp-pinning")`,
  increment `aep_mcp_descriptor_mismatch_total` (WP-7.1 creates the instrument), and fail the call with
  `capability.unavailable` (409: the item is now suspended). Later calls are refused at the gateway's first
  step like any call to a suspended tool. A tool the
  server offers but the manifest does not list is ignored — it cannot be called.
- **Calling.** Through the tool's egress client, so the allow-list, size cap and deadline apply. Stateless
  protocol: no initialisation handshake, no session id. `traceparent` goes in `params._meta` only for
  first-party hosts.
- **Authentication.** The server's own credential (`api_key` or `oauth_client_credentials` with the `resource`
  indicator). The user's token and transaction tokens are never sent to an MCP server. The server therefore
  sees the tool and not the person: every user who may invoke a capability over it has that credential's
  reach, which is why the tool's manifest must carry a `sharedAccessBasis` (rule SF31, 08 §4.2) and why the
  access report lists the capability (04 §3.9). The stub server's tools declare one.
- **Results.** Structured content is validated against the tool's output schema. Text-only content is accepted
  only when the output schema is exactly `{ "text": string }`. An error result → `tool.upstream_error` with a
  fixed message. Every result is `tainted`, and its strings pass the `tool_output` stage like any other
  tool's (02 §20.1) — cleaned, and scored, since MCP output is always untrusted.
- **Outside or inside.** An MCP tool is external when its server's host is not internal (02 §20.8); rule
  SF27 then requires `externalCommunication: true` on every capability over it, and an agent that has read
  untrusted content cannot call it. Most MCP servers a pack points at are outside; one the enterprise runs
  itself is listed in `AEP_INTERNAL_HOSTS`. Add `test_outside_mcp_tool_is_external` and
  `test_internal_mcp_server_is_not`.
- **Descriptions.** The model sees the capability manifest's description. A server-supplied description is
  hashed and shown by `aep mcp inspect`; it is never placed in a prompt.
- `aep mcp inspect` prints each tool's name, description, schema and computed hash, for a reviewer to read
  before pinning.

### Tests

`aep/tests/unit/test_mcp_descriptor.py`: `test_stable_and_key_order_independent`;
`test_changes_with_description`; `test_changes_with_schema`.

`aep/tests/unit/test_validator_rules.py` (extend): MCP tool with `outputTrust: trusted`; hash differing from the
server manifest; plain `http` URL to a third-party host; server host missing from `allowedHosts`.

`aep/tests/integration/test_mcp_adapter.py` (against the stub):

| Case | Asserts |
|---|---|
| `test_call_tool_through_gateway` | Policy, audit and the execution row as for any tool |
| `test_result_is_tainted` | |
| `test_descriptor_change_disables_tool` | S23: stub changes the description → `capability.unavailable`; item `suspended`; audit `killswitch.activated`; metric incremented |
| `test_removed_tool_disables_itself` | |
| `test_unlisted_server_tool_cannot_be_called` | |
| `test_user_token_never_forwarded` | The stub records headers: no user bearer token, no transaction token |
| `test_server_description_never_reaches_a_model` | An agent run: recorded function specs carry the manifest's description |
| `test_structured_result_validated` · `test_text_result_only_for_text_schema` | |
| `test_error_result_is_upstream_error_without_server_text` | |
| `test_egress_rules_apply` | |
| `test_tainted_result_forces_approval_for_later_write` | With WP-6.4's rule |

`aep/tests/unit/test_mcp_isolation.py`: only `tools/mcp_client.py` imports `mcp`.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_mcp_descriptor.py tests/unit/test_mcp_isolation.py \
  tests/integration/test_mcp_adapter.py
uv run python -m tests.support.mcp_stub --port 8765 &          # the stub
AEP_ENV=dev uv run aep mcp inspect http://localhost:8765/mcp               # prints tools with sha256 hashes
```

### Out of scope

Exposing the platform's own capabilities over MCP (WP-10.1), `stdio` servers, MCP resources and prompts,
sampling, elicitation.

### Pitfalls

- Most MCP examples in circulation predate the stateless revision. If the SDK call you are writing needs an
  `initialize` step or a session id, you are following the wrong revision.
- Do not let the SDK create its own HTTP client; pass the egress client or its transport.
- A tool description is attacker-controlled text. It is hashed and displayed, never interpreted.

---

## WP-8.4 — The interface description, the SDK wheel and the generated clients

**Goal.** The OpenAPI document is a committed, versioned contract that CI keeps equal to the code and compatible with the last release; `aep.sdk` builds as its own wheel; a Python and a TypeScript client are generated from the document,
each with a thin written layer for sign-in, `Idempotency-Key`, the Problem body as typed errors, pagination and the resumable progress stream. M11 uses the TypeScript client (there is no earlier `make console-types`: WP-11.3 has not been built).
**Size.** L, two parts · **Depends on.** WP-8.1
The parts are built in order and a part merges when its own tests pass: **part 1** the description, its checks and the SDK wheel; **part 2** the two clients. A mid-tier model is sufficient: the drift and compatibility checks this work package builds guard its own output.
**Read first.** [ADR-028](../decisions/ADR-028-interface-description-clients-and-command-line.md) and [ADR-027](../decisions/ADR-027-platform-and-use-cases-apart.md) points 5 and 6; [deep dive 10](../deep-dives/10-platform-and-use-cases-apart.md) §3.5 to §3.7;
02 §1.1 (the interface description), §4 (Problem Details and the catalogue), §5.1 (`Idempotency-Key`), §5.4 (the event stream), §6 (the recent sign-in list and its `x-aep-recent-sign-in` marker); 08 §11 and §14; 07 §4 and §6; M11's WP-11.2 (`AepRouter`, `openapi_extra`)
and WP-11.3. Then, for the versions you pin, the documentation of FastAPI ("Generate Clients": operation ids), `openapi-python-client`, `openapi-typescript`, `openapi-fetch` and `oasdiff` (its `checks changelog` command lists what `breaking` reports), and the Python Packaging Guide on namespace packages.

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/api/openapi.py` | `build_openapi() -> dict`: the application built **without** its container (no database, no network) with `generate_unique_id_function` giving `<first tag>_<function name>`, `info.title`, `info.version = INTERFACE_VERSION`, the bearer security scheme, `servers` empty; `canonical_json(doc) -> str` (sorted keys, two-space indent, one trailing newline). If the application cannot be built without a container, add `create_app(None, openapi_only=True)` and test that it answers only `openapi()` |
| `aep/src/aep/common/interface.py` | `INTERFACE_VERSION = "1.0.0"` — the interface's own version (02 §1.1 rule 4), not `aep.__version__` |
| `aep/openapi/openapi.json`, `aep/openapi/acknowledged.yaml`, `aep/openapi/released.json`, `aep/tests/unit/route_rules.snapshot.json` | The committed description. `acknowledged.yaml`: `[]` with a header comment stating the three fields an entry needs (`change`, `adr`, `version`). **`released.json`: the description as of the last release, the base of the compatibility check; it does not exist until the first release** (the release procedure, 07 §6.3, replaces it in the release's own commit). The snapshot: every operation's permission (and, as each is introduced, its `x-aep-recent-sign-in` and `x-aep-cli` mark) and the event types of 02 §5.4 |
| `aep/src/aep/cli.py` | `aep openapi export [--out PATH] [--check]` — `--check` exits 1 with a short diff summary when the file differs; no credentials or database needed |
| `aep/src/aep/api/routers/*.py` | Every router gets one tag (the router's name), every operation a `summary`, every error response the Problem schema with media type `application/problem+json`, every list a `Page` response model; `Idempotency-Key` declared on the `POST`s that accept it. Where a route only needed these declared, no behaviour changes |
| `aep/src/aep/sdk/__init__.py`, `aep/src/aep/sdk/*.py` | The SDK imports `aep.sdk.*`, pydantic, PyYAML, httpx and the standard library, and nothing else (`bundle.py` is WP-8.1's). **`__init__` checks at import, with `importlib.metadata`, that the platform's distribution and `aep-sdk` are not both installed, and raises `ImportError` naming both and what to uninstall** (the guard that ADR-027 point 5 relies on) |
| `sdk/pyproject.toml`, `sdk/build.py` | Distribution `aep-sdk` (own version, `requires-python` as the platform's, dependencies exactly the third-party imports of `aep.sdk`, listed by hand and checked by a test). `build.py` copies `aep/src/aep/sdk/` into a temporary tree **without** `aep/__init__.py` and builds one wheel into `dist/sdk/`; it is the only way the wheel is built (the parent-path `force-include` is not relied on) |
| `clients/python/` | Distribution `aep-client`, import `aep_client`. `pyproject.toml` pinning `openapi-python-client` exactly in a dependency group; `generator.yaml` (its config file — **not** template overrides); `src/aep_client/_generated/` (generated, committed, never edited); the written layer below; `tests/` |
| `clients/typescript/` | Package `@aep/client`. `package.json` pinning `openapi-typescript` and `openapi-fetch` exactly, with the package manager M11 specifies for the platform's own TypeScript — **npm** (`package-lock.json`, `npm ci`) — and M11's supply-chain rules (the seven-day quarantine of new versions, 01 §7; install scripts off); `src/generated/schema.d.ts` (generated, committed); the written layer below; Vitest tests. The console resolves it by a **path dependency** (`"@aep/client": "file:../../clients/typescript"`), so the client is built first (`make aep-clients`) and the console image's build context is the repository root (WP-11.3) |
| `Makefile` | `aep-openapi` (sets `AEP_ENV=dev`: the description is exported with the development routes on), `aep-openapi-check`, `aep-openapi-compat` (`oasdiff breaking … --fail-on ERR` against `aep/openapi/released.json`: warnings are printed and do not fail; when the file does not exist it prints "no released description yet" and passes), `aep-sdk-build`, `aep-clients` (builds the TypeScript package first), `aep-clients-check` (07 §4). There is no alias for `console-types` |
| `.gitignore` | `dist/sdk/` and the TypeScript build output (`clients/typescript/dist/`, `clients/typescript/node_modules/`) |
| `.github/workflows/aep.yml` | A job `interface`: `aep openapi export --check`; `oasdiff breaking … --fail-on ERR` between the committed `aep/openapi/released.json` and the working copy, with `acknowledged.yaml` as its ignore file (no tag, no fetch depth); `make aep-clients-check`; `make aep-sdk-build` then `pip install` of the wheel alone into a clean virtual environment and `python -c "import aep.sdk.testing"`. The oasdiff binary comes from a pinned image or release asset by digest. The flag `--fail-on ERR` is on oasdiff's breaking-changes page (deep dive 10 §2.7); confirm it on the pinned version |
| `docs/platform/02-contracts.md` §1.1, `07-deployment-operations.md` §4 and §6.3 | Already written by the design; correct them if the work finds them wrong, and list the correction |

The written layer, in both languages (`clients/python/src/aep_client/` and `clients/typescript/src/`):

| Module | Content |
|---|---|
| `auth` | `TokenSource`: `StaticToken`; `ClientCredentials(issuer, client_id, client_secret, scope=None)` (fetches, caches, renews a minute before expiry, thread- and task-safe); `RefreshingUserToken(store, issuer, client_id)` (refresh-token rotation: takes a lock on the store, reads the stored token again once it has the lock, writes the rotated one back atomically); Python only: `device_login(issuer, client_id, scope, on_prompt)` — RFC 8628 as in WP-8.5 (the flow itself is here so that a script can use it; `aepctl` adds storage and prompts); TypeScript only: `SessionCookie(csrfHeader, csrfToken)` — for the console's own server path, no token in the page |
| `errors` | `ProblemError(status, code, title, detail, reason, request_id, trace_id, errors)` from the body of 02 §4.1 (never from the text); subclasses `AuthenticationError`, `StepUpRequired` (carries `acr_values` and `max_age` from the `WWW-Authenticate` challenge of RFC 9470), `PermissionDenied`, `NotFound`, `Conflict`, `ValidationFailed`, `RateLimited(retry_after)`, `Unavailable`; a non-Problem error body (a proxy's) becomes `Unavailable` or `ProblemError` with `code = "client.unexpected_response"` |
| `idempotency` | `new_key()` → `aepc-` + a ULID; every generated `POST` that declares the header gets one unless the caller passes it; the key is **kept across the client's own retries**; a `POST` without a key is never retried automatically |
| `retry` | Idempotent reads on 429, 502, 503, 504: up to 4 tries, exponential backoff with jitter, `Retry-After` honoured (capped at 30 s); never on another 4xx; a deadline for the whole call |
| `pagination` | `iterate(list_call, **params)` → an async (and, in Python, a sync) iterator over `items`, following `next_cursor` until null; `limit` passed through |
| `events` | `follow_request(request_id, after=None)`: reads `text/event-stream`; remembers the last `id:`; on a dropped connection reconnects after the `retry:` interval (default 3 s, at most 10 reconnects without progress) with `Last-Event-ID`; yields typed events of 02 §5.4 and an `UnknownEvent` for any other `event:`; ignores comment lines; ends after `request.completed` or `request.failed`. TypeScript: with a bearer source it uses `fetch` with a streamed body (an `EventSource` cannot carry an `Authorization` header); with `SessionCookie` it may use `EventSource`, which reconnects itself |
| `client` | `AepClient` / `AsyncAepClient` (Python), `createAepClient` (TypeScript): base URL, a `TokenSource`, timeouts (30 s default, none on the event stream), `User-Agent: aep-client/<version> python/<v>` or `…typescript`; groups the generated methods by tag; nothing logs a token, a header or a body; the `repr` of a token source is masked |

### Specification notes

- **Order of work (part 1).** First make the description good, then commit it. Walk every route: tags, summaries, Problem responses, `Page`, `Idempotency-Key`, the `x-aep-recent-sign-in` marker M11's WP-11.2 puts in `openapi_extra` (if WP-11.2 has not merged, the marker is not yet in the file; WP-11.2 then regenerates
  the description in its own pull request, like every later work package — **from this work package on, a pull request that changes an endpoint runs `make aep-openapi` and commits the result**; CI fails otherwise).
- **Operation ids are part of the contract.** A renamed function renames a generated method. The test that compares ids with `aep/openapi/released.json`, and oasdiff, are what say so; record in the report which of oasdiff's checks fires for a removed or renamed operation id (its `checks changelog` lists them).
- **What the description cannot say.** The event stream is `text/event-stream` with a description pointing at 02 §5.4; the bundle upload is `multipart/form-data` with a binary part; both are used through the written layer, not through generated methods (mark them `x-aep-handwritten: true` and skip them in the generated layer's coverage test).
- **Generators run from the repository, exact versions, no hosted service.** Record the versions, and for `oasdiff` the image digest or release asset hash, in the report. Do not patch generated files and do not use template overrides of `openapi-python-client` (its page warns that the template API "is undocumented and unstable");
  a need the config file cannot meet goes in the written layer. If the chosen TypeScript pair cannot express something the description uses, say so in the report and do not switch generators inside this work package.
- **The SDK wheel** (ADR-027 point 5). It carries `aep/sdk/**` and no `aep/__init__.py`. The platform's wheel is unchanged and still contains the SDK. The two are never installed into one environment: the import guard of `aep.sdk.__init__` refuses it (`test_two_wheels_in_one_environment_fail_loudly` builds both wheels into one throwaway environment and asserts the `ImportError` names both distributions), `test_sdk_files_are_a_subset_of_the_platform_wheel` asserts the file lists, and `sdk/README.md` says it in one sentence. `aep.sdk.testing` must work with
  nothing but the SDK installed — the test is run in a clean virtual environment, not in the repository's.
- **Versions.** `INTERFACE_VERSION` is semantic and independent of `aep.__version__`; the SDK and both clients have their own versions, each written in its own file and checked by `test_versions_are_declared_once`.
- **Part 2 — behaviours to write to, not around** (each has a test below): the key is created once per logical `POST` and reused by the client's retries; a `429` with `Retry-After: 2` waits two seconds and a `401` is never retried; a stream cut after event `evt_2` resumes with `Last-Event-ID: evt_2` and yields `evt_3` next and never `evt_2` again;
  a stream that ends with no terminal event and no reconnect progress raises rather than returning quietly; pages are followed to the end and a cursor the server rejects (`422 request.invalid`) raises.
- **M11.** WP-11.3 consumes `@aep/client` by a path dependency; this work package only makes the package importable (`npm --prefix clients/typescript run build`). WP-11.3 has not been built, so there is no `console-types` to keep or remove. M11 is not edited here beyond what the design already says.
- **The compatibility check and what it cannot see.** It sees the shape of requests and responses. `test_route_rules_snapshot` compares every operation's permission with the committed snapshot now, and the `x-aep-recent-sign-in` mark and the `x-aep-cli` mark as the work package that introduces each (WP-11.2 and WP-8.5) adds it to the snapshot; a difference fails until the snapshot is regenerated in the same pull request. The event types of 02 §5.4 are compared the same way.

### Tests

`aep/tests/unit/test_openapi_contract.py`:

| Case | Asserts |
|---|---|
| `test_committed_description_matches_the_application` | `canonical_json(build_openapi())` equals `aep/openapi/openapi.json` byte for byte |
| `test_every_operation_has_one_tag_a_summary_and_a_unique_id` | Ids match `^[a-z][a-z0-9_]*$`; no duplicates; one tag each |
| `test_every_error_response_is_a_problem` | Each 4xx and 5xx response names the Problem schema, media type `application/problem+json` |
| `test_posts_that_accept_a_key_declare_it` | The routes of 02 §5 that accept `Idempotency-Key` list it; no other route does |
| `test_lists_answer_a_page` | Every operation whose path is a collection returns `items` and `next_cursor` |
| `test_operation_ids_do_not_disappear_from_the_last_release` | Against the committed `aep/openapi/released.json` (skipped loudly, naming the file, when there is none yet) |
| `test_route_rules_snapshot` | Every operation's permission, and each mark present, equals the committed snapshot; a difference fails with "regenerate the snapshot in this pull request"; the event types of 02 §5.4 likewise |
| `test_acknowledged_entries_are_complete` | Each entry has `change`, `adr` and `version`, and the ADR it names exists under `docs/decisions/` |
| `test_interface_version_is_declared_and_independent` | `INTERFACE_VERSION` equals `info.version` and does not equal `aep.__version__` by construction |
| `test_openapi_export_needs_no_database` | `aep openapi export` runs with every `AEP_DB_*_URL` pointing at a closed port |

`aep/tests/unit/test_sdk_wheel.py` (builds into a temporary directory; a clean virtual environment with `uv venv`): `test_sdk_wheel_imports_alone` (`import aep.sdk.tools, aep.sdk.testing, aep.sdk.bundle`; and `import aep.registry` fails); `test_two_wheels_in_one_environment_fail_loudly`;
`test_sdk_wheel_has_no_aep_init` (no `aep/__init__.py`); `test_sdk_dependencies_are_exactly_the_imports` (AST walk of `aep/src/aep/sdk`); `test_sdk_files_are_a_subset_of_the_platform_wheel`; `test_sdk_testing_fixtures_work_alone`
(the sample pack's `test_weather.py` of 08 §11.2 runs in that environment); `test_sdk_imports_nothing_of_the_platform` (also the existing import-linter contract, `.importlinter:146`: `aep.sdk` may import only `aep.sdk`; no new contract is added).

`clients/python/tests/`: `test_generated_code_matches_the_generator` (regenerates to a temporary directory and compares); `test_every_operation_has_a_method` (except those marked `x-aep-handwritten`); `test_key_is_created_once_and_kept_across_retries`;
`test_post_without_key_is_not_retried`; `test_problem_becomes_typed_error` (each category); `test_step_up_challenge_is_parsed`; `test_non_problem_error_body`; `test_retry_after_is_honoured_and_capped`; `test_401_is_never_retried`;
`test_pagination_follows_cursor_to_the_end`; `test_stream_resumes_with_last_event_id`; `test_stream_unknown_event_is_passed_through`; `test_stream_stops_after_terminal_event`; `test_stream_without_progress_raises`;
`test_refresh_reads_the_store_again_after_taking_the_lock` (two tasks refresh together: one refresh request, both end with the rotated token); `test_client_credentials_renew_a_minute_early`; `test_no_token_in_repr_logs_or_exceptions`.
The server is `respx` (httpx) or a small ASGI test server; no network.

`clients/typescript/src/*.test.ts` (Vitest, a fetch double): the same cases under the same names, plus `test_session_cookie_sends_csrf_header_and_no_authorization`, and `test_event_stream_uses_fetch_with_bearer_and_eventsource_with_cookie`.

### Acceptance

```bash
make aep-openapi && git diff --exit-code aep/openapi/openapi.json      # clean: the committed file is the code's
make aep-openapi-check aep-openapi-compat aep-sdk-build aep-clients-check
cd aep && AEP_ENV=test uv run pytest tests/unit/test_openapi_contract.py tests/unit/test_sdk_wheel.py
cd ../clients/python && uv run pytest && cd ../typescript && npm ci && npm test && npm run build
# a breaking change is caught against the committed released.json (no tag): cp aep/openapi/openapi.json aep/openapi/released.json ;
#   remove a field from a response model ; make aep-openapi ; make aep-openapi-compat   -> exit 1 naming it ;
#   then restore the model and delete aep/openapi/released.json (it does not exist until the first release)
```

### Out of scope

`aepctl` (WP-8.5); serving the description at run time; publishing the wheels and packages to an index; a client in a third language; generating MCP tools or command-line commands from the description; changing the console.

### Pitfalls

- FastAPI generates OpenAPI 3.1; a generator that only reads 3.0 produces silently wrong code. Each pinned generator states its supported versions — check, and say which in the report.
- `app.openapi()` is cached on the application object; build a fresh application in the export and in the tests, or one test's route changes leak into another's.
- A committed generated file invites hand edits at 2 a.m. Every generated directory carries a header comment and a `.gitattributes` entry marking it generated, and the drift check fails the hand edit.
- Changing an `operationId` function name "for tidiness" is a breaking change for every client. It is in the description, so the diff shows it.
- `EventSource` cannot set an `Authorization` header; do not "simplify" the bearer path to it.
- A `POST` retried without its key can duplicate a write. The layer never does it, and the test that says so must stay.

---

## WP-8.5 — `aepctl`, the client command line

**Goal.** A second executable, separate from the operator's `aep`, built on the Python client: a person signs in with the device authorization grant (no password grant anywhere), a pipeline with its service client; it covers a developer's and an operator's day through the public interface
only, with output for machines and stable exit codes. It adds no authority.
**Size.** L · **Use the stronger model.** · **Depends on.** WP-8.4, WP-8.1
The stronger model and an independent review, because the work package holds a person's refresh token, implements a sign-in flow against the identity provider, prints text a model wrote to a terminal **and builds the platform-side rules that make a command-line token unable to decide** (the client check, the recent-sign-in rule, the `x-aep-cli` marks): each is a place where a quiet mistake becomes an incident.
**Read first.** [ADR-028](../decisions/ADR-028-interface-description-clients-and-command-line.md) point 3; [deep dive 10](../deep-dives/10-platform-and-use-cases-apart.md) §2.4, §2.7 and §3.8; 04 §2.1 (realm clients; no password grant), §2.3 (`platform.cli.use`), §3.8 (service clients), §5.3 (the two command lines), §12 (S91–S94); 02 §5.1, §5.4,
§6 (recent sign-in; "The command line"; the registry and evaluation endpoints), §4.2 (the error catalogue), §13.3 rule 7; RFC 8628 (the whole of §3 and §5); 02 §5.10 and §20.2 (what a channel may do with a result; the characters the platform removes). Then the documentation of the pinned `typer` and `keyring`, and of Keycloak's device-grant endpoint for the pinned version.

### Deliverables

| File | Content |
|---|---|
| `clients/aepctl/pyproject.toml` | Distribution `aepctl`, script `aepctl = aepctl.main:app`; dependencies `aep-client`, **`aep-sdk`** (for `aepctl pack build`, which uses `aep.sdk.bundle`), `typer`, `keyring` and nothing else of note; **not** the platform's distribution `aep`, not `sqlalchemy`, not `asyncpg`. Path sources: `aep-client` from `../python`, `aep-sdk` from the built wheel (`dist/sdk/`), so `make aepctl-test` depends on `make aep-sdk-build`. The use case's `pyproject.toml` names `aep-sdk` (the built wheel), `aep-client` and `aepctl` by path the same way |
| `clients/aepctl/src/aepctl/main.py`, `config.py`, `credentials.py`, `render.py`, `exit_codes.py` | The application; profiles (`~/.config/aepctl/config.toml`: `base_url`, `issuer`, `org`); credential storage; output; the exit-code table |
| `clients/aepctl/src/aepctl/commands/{login,whoami,work,ask,request,workflow,capabilities,pack,release,eval,api}.py` | One module per group of commands in the table below |
| `clients/aepctl/tests/` | Below |
| `deploy/keycloak/aep-realm.json`, `deploy/keycloak/bootstrap.py` | The public client `aepctl` of 04 §2.1: the device grant on — the client attribute that enables it as Keycloak documents it: the device endpoint and its callers are on the OIDC layers page (<https://www.keycloak.org/securing-apps/oidc-layers>, read), the switch's label "OAuth 2.0 Device Authorization Grant Enabled" is from a search snippet of the community design document, and **the attribute key is not confirmed**: enable it in the administration console on the pinned Keycloak, export the realm and write what is found — **consent required** (not implicit), device-code lifespan 300 s, polling interval 5 s, direct access grants off, authorization code off, default scopes `openid profile aep`, optional `organization`, the audience mapper of the `aep` scope, and the client's session settings: **a client session of eight hours and an idle limit of one hour** (a test reads them from the realm file and from the running realm). Refresh-token rotation with reuse detection is the realm's own rule and already applies to every client (04 §2.1): this work package does not set it, it asserts it is on — confirm on the pinned Keycloak that it is a realm setting and say so in the report. The bootstrap applies the same idempotently |
| `deploy/keycloak/themes/aep/login/` (`theme.properties`, `messages/messages_en.properties`), `deploy/keycloak/aep-realm.json` (`loginTheme`) | The login theme whose messages carry the text of the device verification and consent pages: "You are about to give a command-line program access to your account on <realm display name>. Continue only if you started `aepctl login` yourself, on your own computer, a moment ago." A theme is a folder under `themes/` with `theme.properties` and message bundles (<https://www.keycloak.org/ui-customization/themes>, read); that the device pages take their text from the login theme is **not confirmed** — the first step of the work package is to confirm it on the pinned version, and if they do not, put the text where they do. Mounted by the compose file (07 §2.3); the end-to-end smoke test reads the rendered page and asserts the text |
| `aep/src/aep/auth/principal.py` (where the platform resolves a principal: 02 §13.3's caller, 05 §2 step 3), `aep/src/aep/api/deps.py`, `aep/src/aep/api/routers/*.py` | The three platform-side rules of 02 §6 "The command line": (1) a person's token whose `azp` is `aepctl` is accepted only when the subject holds `platform.cli.use` in the tenant the token names (`403 policy.denied`, reason `client.not_permitted`); (2) such a token never satisfies a recent-sign-in requirement (`401 auth.step_up_required`; also in 02 §13.3 rule 7); (3) every non-`GET` route is refused for it unless marked `x-aep-cli: true` (`403 policy.denied`, reason `client.cannot_decide`), checked by one dependency next to the recent-sign-in check. **Order (02 §6):** rule 1 when the principal is resolved; then rule 3; then rule 2 — an unmarked non-`GET` route that also needs a recent sign-in answers `403 client.cannot_decide`, never `401`. Also here: `GET /v1/me` gains `environment` (`AEP_ENV`; 02 §5.8) in `build_me`, with `test_me_reports_the_environment` — the development-only release script of WP-9.3 and `aepctl whoami` read it. The six marks are `POST /v1/requests`, `POST /v1/workflows/{workflow_id}/cancel`, `POST /v1/registry/validate`, `POST /v1/registry/releases`, and the two check-starting endpoints. The reasons are added to the catalogue's reasons (02 §4.2); the marks are exported in the description and added to the route-rules snapshot (WP-8.4) |
| `deploy/keycloak/aep-realm.json`, `deploy/keycloak/bootstrap.py`, `aep/src/aep/policies/scopes.py` | The permission `platform.cli.use` and the role `pack_developer` (04 §2.3), bound to `pack_developer`, `platform_admin` and `tenant_admin` in the seed; the ordinary roles do not hold it. It is a **tenant** permission in `scopes.py` — a tenant's administrator may bind it within the tenant's ceiling (04 §4.7) — and binding it is not a sensitive change: what it opens is a token that cannot decide. `test_realm_file.py`'s list of person clients gains `aepctl` |
| `aep/src/aep/common/settings.py` | `auth_allowed_clients` default gains `aepctl` (02 §19); the refusal rule for `aep-dev-cli` outside `dev` and `test` is unchanged |
| `aep/tests/e2e/test_aepctl_smoke.py` | `test_device_grant_against_the_real_realm`: drives the device flow with a scripted browser step (the same scripted sign-in as `aep.devtools.dev_token`, extended to the device page), then `aepctl whoami --output json` |
| `aep/tests/support/scenarios.py` | `SCENARIOS` rows S91–S94 (mapped to the tests below). The resolver of `test_scenario_index.py` learns `clients/aepctl/tests/` as it learns `console/` in WP-11.3 (04 §12 says where a scenario's test may live) |
| `Makefile`, `.github/workflows/aep.yml` | The targets `aepctl` (runs the tool), `aepctl-lint` (ruff, mypy `--strict`), `aepctl-test` (unit tests and the scenario tests S91–S94 that live in `clients/`; depends on `aep-sdk-build`) and `aepctl-smoke` (the scripted device-grant smoke test against the running platform) — the same names as 07 §4 — and CI jobs `aepctl-lint` and `aepctl-unit` |
| `docs/platform/04-security-governance.md` §2.1, §2.3, §5.3, §12; `02-contracts.md` §1.1, §6, §13.3, §19; `07-deployment-operations.md` §4 | Already written by the design; correct them if the work finds them wrong |

### The commands

Every command takes `--profile`, `--output json|text` (default: `text` when standard output is a terminal, `json` otherwise), `--no-input`, `--debug` (which never prints a secret). **No command takes `--actor`.** A machine-readable result goes to standard
output and every message for a person to standard error.

| Command | Calls | Notes |
|---|---|---|
| `aepctl login [--org ALIAS] [--insecure-storage]` | The device endpoint and the token endpoint of the realm named in the profile | Prints `verification_uri`, `user_code`, and the sentence "You are authorising this terminal to act as your own account on <issuer host>. If you did not start this, stop." — **which helps the person who started the flow and nobody else: the defence against a sign-in somebody else started is the identity provider's page and `platform.cli.use` (04 §2.1), and the prompt is never described as the mitigation.** It opens the address when a browser can be opened and `--no-input` is not set. Polls at the server's `interval`, adds 5 s on `slow_down`, stops on `expired_token` or `access_denied` (exit 3). Interactive sign-in is for a person; the scripted equivalent is the smoke test |
| `aepctl login --service` | The token endpoint (client credentials) | From `AEPCTL_CLIENT_ID`, `AEPCTL_CLIENT_SECRET`; stores nothing; every invocation fetches a token (cached in process) |
| `aepctl logout` | The realm's end-session endpoint | Deletes stored tokens first, then tells the identity provider; the command succeeds if the second step fails and says so |
| `aepctl whoami` | `GET /v1/me` | |
| `aepctl work` | `GET /v1/me/work` | Available when the endpoint is (WP-11.1); a `404` from a platform without it is exit 5 with the message "this platform has no /v1/me/work" |
| `aepctl ask TEXT [-c CONVERSATION] [--async] [--no-follow] [--timeout S]` | `POST /v1/requests` (a new `Idempotency-Key`, kept across retries), then `GET …/events` | Prints the output text, citations and the interpretation line; exit 0 `completed`, 7 `refused`/`failed`/`cancelled`/`expired`, 8 `waiting_*` (prints what it waits for and the console address from the result), 9 on unavailability |
| `aepctl invoke CAPABILITY [--arguments JSON\|@FILE]` | `POST /v1/requests` with `invoke` | |
| `aepctl request get ID` · `request events ID [--after EVENT_ID]` | `GET /v1/requests/{id}` · `…/events` | `events` streams one JSON object per line with `--output json` |
| `aepctl workflow get ID` · `workflow cancel ID --reason TEXT` | `GET /v1/workflows/{id}` · `POST …/cancel` | |
| `aepctl capabilities list [--domain D] [--tag T] [--q Q]` · `capabilities get ID` | `GET /v1/capabilities[/id]` | |
| `aepctl pack build DIR -o FILE` | none | The SDK's `build_bundle`; prints the content hash |
| `aepctl pack validate DIR` | `POST /v1/registry/validate` | Builds the bundle, uploads it; exit 0 when the report has no error, 6 when it has (a validation failure is a conflict of content, not a usage error); warnings listed |
| `aepctl release submit BUNDLE [--signature FILE]` | `POST /v1/registry/releases` | Prints `release_id`, `status`, and the validation report summary |
| `aepctl release list [--pack P] [--status S]` · `release get ID [--watch]` | `GET /v1/registry/releases[/id]`; `GET …/{id}/checks` | `--watch` polls every 5 s (through `…/checks` and the release) until the status changes to one that needs a person, or to `active`, `rejected` or `retired`; exit 8 when it stops for a person. `release list` is WP-11.1's |
| `aepctl release check ID [--wait]` · `release checks ID` | `POST /v1/registry/releases/{id}/containment-checks`; `GET …/checks` | Starts the containment check (WP-8.1); prints the run id; `--wait` polls `…/checks` and, when the rows stay `queued` for 60 s, says that no job loop is running; `release checks` lists every run of both kinds |
| `aepctl eval run --release ID [--mode mock\|live] [--suite S …] [--wait]` | `POST /v1/registry/releases/{id}/evaluations`; `GET …/checks` | Starts the candidate evaluation (WP-8.1); prints the run ids; `--wait` polls `…/checks` |
| `aepctl eval runs [--release ID] [--suite S] [--since D]` · `eval get RUN` · `eval compare A B` | `GET /v1/admin/evaluations/runs[/…]` | Read-only |
| `aepctl api METHOD PATH [-d JSON\|@FILE] [-H 'K: V']` | whichever | Any `GET` under `/v1`; a non-`GET` only for an operation the committed description marks `x-aep-cli` — otherwise exit 2 "this is decided in the console" before anything is sent (the server would refuse it anyway, for a person's token). The path is normalised and refused if it contains `..`, `//`, a scheme or a host, or does not start with `/v1/`; `-H` cannot set `Authorization`, `Host`, `Cookie` or `Idempotency-Key`. Bodies and the person's own token, nothing else |
| `aepctl config show\|set\|profile add` · `version` · `completion SHELL` | none | `config show` never prints a secret |

**Deliberately absent, and refused by the platform** (ADR-028 §3, deep dive 10 §3.8): deciding an approval, confirming one's own action, a release's transition, approving a baseline, deciding a held change, a screening or review verdict, access and tenant-administration changes, the kill switch.
They are the console's under a recent sign-in, or the operator's `aep` in an emergency. Absence from the command table is not the boundary: **the platform refuses them for a command-line token** (above, `x-aep-cli`), so `aepctl api POST …` and `curl` with the same token cannot decide either. A command `aepctl` does not have must stay absent: there is a test that lists the commands and fails for an unknown group name.

**Exit codes.** 0 success; 1 other failure; 2 usage; 3 not signed in or refused (`401`; for `auth.step_up_required` the message is "this needs the console" with the console's address — never "sign in again", because a token issued to `aepctl` is not a recent sign-in whatever it holds); 4 not permitted (`403`); 5 not found (`404`); 6 conflict (`409`); 7 the request ended without an answer;
8 the request waits for a person; 9 the platform or network unavailable after retries. Each is documented in `aepctl --help` and asserted by a test.

### Specification notes

- **Sign-in is the device grant and nothing else for a person.** No `--password`, no password prompt, no local-redirect flow. The realm client is `aepctl`; the scope is `openid profile aep`, and `organization` (with `--org`) for a person of several organizations — how Keycloak
  selects the organization in a device request is not confirmed in the documentation read: test `make aep-token ORG=` behaviour against the device flow on the pinned Keycloak and report it; if the scope cannot select, the command says which organizations the token has and refuses to continue when more than one.
- **A token issued to `aepctl` is never a recent sign-in**, whatever its `auth_time` (02 §6): nothing here depends on what the pinned Keycloak puts in a device-grant token or on whether the flow can ask for `max_age`. A `401 auth.step_up_required` is exit 3 with "this needs the console: <console address>". Record in the report what the pinned Keycloak does, for the record only.
- **Tokens.** `keyring` service name `aepctl`, account `<profile>`. No credential store → refuse with a message naming `--insecure-storage`, which writes `~/.config/aepctl/credentials.json` with mode `0600` (created with `os.open(..., 0o600)`, never `chmod` after the fact) and prints a warning every time the file is read.
  The stored value is the refresh token and the current access token with its expiry; the refresh runs under the file lock of WP-8.4's `RefreshingUserToken`. `AEPCTL_ACCESS_TOKEN` (no refresh) is accepted for a token minted elsewhere.
- **Nothing secret is ever in an argument list, a log, an exception, a crash report or `--debug`.** Client secrets come from the environment or a file named by `--client-secret-file`, never from `--client-secret`. Exceptions are caught at the top and printed as a code and a message; a traceback is printed only with `--debug`, after the secret scrubber.
- **Text the platform did not write.** A function `safe_text(s)` removes **what the platform removes everywhere** (02 §20.2, `sanitize_text`): `tag` (U+E0000–U+E007F), `bidi` (U+202A–U+202E, U+2066–U+2069), `zero_width` (U+200B–U+200F, U+2060–U+2064, U+FEFF), `variation` selectors, and the `control` class (C0 and C1 controls except tab, line feed and carriage return; U+FFF9–U+FFFB) with the escape introducer among them (so `\x1b[2J`, `\x1b]0;…\x07` and `\x9b` do not reach a terminal), and is applied to every server-supplied string printed in `text` mode — answers, titles, error details, events. **One difference from the platform's rule, because this text goes to a terminal and not into storage:** a carriage return is never printed as one — `\r\n` becomes a line feed and a bare `\r` becomes a line feed — since a bare carriage return lets the text after it overwrite the text before it on the screen ("Approved\rDenied  "). The comparison test allows exactly this difference and S92 asserts it. `aepctl` may not import `aep.common`, so the class table is copied and `aep/tests/unit/test_cli_safe_text_matches_the_platform.py` compares it with the platform's. `--output json` is not filtered: JSON escapes control characters, and it is **data for a program — an agent that reads it must treat every string in it as untrusted text, which the platform cannot enforce from the server** (the help text of `--output json` says so).
  Links are printed as text; nothing opens a URL from a result. This is the command line's form of 02 §5.10.
- **It adds no authority.** `aepctl` imports nothing of `aep` **except `aep.sdk`**, depends on `aep-client` and `aep-sdk` and not on the platform's distribution, reads no database URL and no deployment setting, and sends `Authorization: Bearer <the person's or service's token>` and nothing that says who the person is. `test_aepctl_imports_nothing_of_the_platform` walks the AST of every module and the distribution's declared dependencies. A service client's `azp` is its own: through `aepctl api` it can call what its registered permissions allow, exactly as through any HTTP client (04 §5.3).
- **Machines and agents.** With `--output json` every command prints one JSON document (or one per line for a stream) and nothing else on standard output; the schemas are the generated clients' models; a field is never removed inside a major version of `aepctl`. `--no-input` makes a command that would prompt fail with exit 2 naming the missing flag.
- **Retries** are the client layer's. `aepctl ask` gives its request one `Idempotency-Key` and, after a network error, repeats with the same key; a repeat whose first request is still running answers `202` with the same request id (02 §5.1) and `aepctl` follows it.
- **Endpoints built by WP-11.1.** `work`, `release list` (and the `review` object of `release get`) and `eval runs|get|compare` call endpoints that WP-11.1 builds after WP-8.4; they are written against the committed description, tested against the fake platform of this work package, and on a platform without the endpoint exit 5 naming it. Their acceptance against a running platform is run once WP-11.1 has merged. **Nothing in the collections delivery (WP-9.3) needs them**: it reads its evidence through `GET …/checks` (WP-8.1), which this work package's acceptance can run against the real platform.
- **`client.unexpected_response` is the client's own code** (WP-8.4's `errors` module, for a body that is not a Problem); it is not in 02 §4 and nobody should look for it there.
- **The two checks of a release** need WP-8.1's endpoints. If `aepctl` runs against a platform that lacks them, `release check` and `eval run` exit 5 with "this platform cannot start that check through the interface; an operator runs `aep eval run --release`".

### Tests

`clients/aepctl/tests/` (a fake identity provider and a fake platform on an ASGI test server; no network, no Docker):

| Case | Asserts |
|---|---|
| `test_device_flow_success` | Prompt printed with the code and the sentence naming the terminal; polling at the given interval; tokens stored |
| `test_device_flow_slow_down_adds_five_seconds` · `test_device_flow_pending_then_success` | The interval after `slow_down` is 5 s longer for every later request (RFC 8628 §3.5) |
| `test_device_flow_expired_exit_3` · `test_device_flow_denied_exit_3` · `test_device_flow_any_other_error_stops_polling` | |
| `test_no_password_option_exists` | The application has no option or prompt named password; the help text does not contain the word |
| `test_service_login_from_environment_stores_nothing` | No keyring call, no file |
| `test_tokens_go_to_the_credential_store` · `test_no_store_refuses_and_names_the_flag` · `test_insecure_storage_file_is_0600_and_warns` | The file mode is checked with `stat`; created with the mode, not changed after |
| `test_s93_no_secret_in_argv_logs_exceptions_or_debug` | A planted secret (token, refresh token, client secret) never appears in captured output of any command, including failures and `--debug` |
| `test_s93_concurrent_refresh_presents_the_rotated_token_once` | Two commands started together: the fake provider sees one refresh request with the stored token and the second command uses the rotated one |
| `test_s92_every_class_is_removed_in_text_output` | One case per class of 02 §20.2 — `\x1b]0;x\x07`, `\x1b[2J`, `\x9b` (control), a bidirectional override and an isolate, a tag character, a zero-width character, a variation selector: none in the output; `--output json` keeps them escaped |
| `test_s91_aepctl_imports_nothing_of_the_platform` | AST and metadata: no `aep.*` import except `aep.sdk`; the platform's distribution is not a dependency; no SQLAlchemy, no database driver, no `AEP_DB_` |
| `test_s91_403_is_exit_4_and_locked_subject_is_exit_4` | The fake platform answers `403 policy.denied` (with `reason` `subject.locked`, a reason and not a code, and with the role's own reason); nothing else is sent afterwards |
| `test_exit_codes_table` | Every row of the table, from the matching fake responses |
| `test_ask_completed_is_0_waiting_is_8_refused_is_7` | Including `waiting_approval`, with the console address printed |
| `test_ask_repeats_with_the_same_key_after_a_network_error` | One key, two attempts; the fake platform saw the same `Idempotency-Key` |
| `test_follow_resumes_with_last_event_id` | As the client layer's, through the command |
| `test_pack_build_is_byte_identical_to_the_platform_bundle` | The SDK's builder and the platform's `build_bundle` (the same function) on the sample pack |
| `test_pack_validate_exit_6_on_error` · `test_release_submit_prints_id` · `test_release_watch_stops_for_a_person` | |
| `test_eval_and_check_commands_call_the_new_endpoints` · `test_check_against_a_platform_without_them_exits_5` | |
| `test_api_sends_only_the_bearer` | |
| `test_step_up_is_exit_3_and_says_this_needs_the_console` | The message holds the console address and never the words "sign in again" |
| `test_a_fresh_aepctl_token_is_still_not_a_recent_sign_in` (client side) | Against the fake platform: after a scripted `aepctl login` the next step-up call still answers `401 auth.step_up_required`, and the client does not offer a second login |
| `test_api_refuses_a_non_get_that_is_not_marked` | `aepctl api POST /v1/approvals/x/decisions` exits 2 with "this is decided in the console" and sends nothing; a marked `POST /v1/requests` is sent |
| `test_api_refuses_dangerous_paths_and_headers` | `..`, `//`, a scheme, a host, a path not starting `/v1/`; `-H 'Authorization: …'`, `Host`, `Cookie`, `Idempotency-Key` |
| `test_a_person_without_platform_cli_use_is_told` | The fake platform answers `403 policy.denied`, reason `client.not_permitted`: exit 4 with the reason |
| `test_command_groups_are_exactly_the_documented_ones` | No `approvals`, `confirm`, `transition`, `baseline`, `admin`, `kill-switch` group exists |
| `test_json_output_is_only_json_on_stdout` | For every command, with messages on standard error |

`aep/tests/security/test_cli_token_rules.py` (the platform side; the rules are built by this work package): `test_a_fresh_aepctl_token_is_still_not_a_recent_sign_in` (a token whose `azp` is `aepctl` with an `auth_time` of now, on every route that carries the recent-sign-in requirement **when this work package is built**: a `GET` among them answers `401 auth.step_up_required`; a non-`GET` answers `403 client.cannot_decide`, because that refusal comes first — §13.3 rule 7's approval decision included. The routes that gain the requirement later are covered by the test of the work package that declares them: WP-11.2's walk asserts the same two outcomes for an `aepctl` token on each route it declares); `test_aepctl_token_needs_platform_cli_use` (S94: an ordinary user: `403 policy.denied`, reason `client.not_permitted`; a subject the fixture binds to `pack_developer`: accepted); `test_every_non_get_route_is_closed_to_the_command_line_unless_marked` (walks every non-`GET` route; the marked set is exactly `POST /v1/requests`, `POST /v1/workflows/{workflow_id}/cancel`, `POST /v1/registry/validate`, `POST /v1/registry/releases`, `…/evaluations`, `…/containment-checks`; an unmarked one answers `403 policy.denied`, reason `client.cannot_decide`); `test_a_service_client_is_not_subject_to_the_command_line_rules` (its own `azp`, bounded by its permissions); `test_the_marks_are_exported_in_the_description`. `aep/tests/unit/test_cli_safe_text_matches_the_platform.py` (above). `aep/tests/unit/test_realm_file.py` (list of person clients gains `aepctl`): `test_aepctl_client_settings` (consent required, lifespan 300 s, interval 5 s, session eight hours, idle one hour — read from the realm file, and from the running realm in the e2e file below; and the realm's rotation with reuse detection is on).

`aep/tests/e2e/test_aepctl_smoke.py`: `test_device_grant_against_the_real_realm` (skips loudly, naming the missing service); `test_the_device_page_says_what_is_being_granted` (reads the rendered device page and asserts the text of the theme); `test_the_running_realm_has_the_aepctl_session_settings`; `test_whoami_and_capabilities_as_alice`; `test_whoami_as_a_service_client`. `aep/tests/unit/test_settings.py`: `test_aepctl_is_an_allowed_client_in_every_environment`.
`aep/tests/unit/test_scenario_index.py` gains S91–S94.

### Acceptance

```bash
make aep-sdk-build && make aepctl-lint aepctl-test
make aep-up
uv run --project clients/aepctl aepctl config profile add dev --base-url http://localhost:8100 --issuer http://localhost:8180/realms/aep   # the profile first
uv run --project clients/aepctl aepctl login --profile dev --insecure-storage      # interactive, for a person: a code and an address; approve in the browser as `carol`, who holds `platform.cli.use` through `platform_admin` (`alice`, `bob`, `erin` and `dave` do not, and their `aepctl` tokens are refused); the scripted equivalent is `make aepctl-smoke`
uv run --project clients/aepctl aepctl whoami --output json | python -m json.tool
uv run --project clients/aepctl aepctl ask "What is the weather in Hanoi today?" --output json
uv run --project clients/aepctl aepctl pack validate domain_packs/sample_pack ; echo "exit $?"
AEPCTL_CLIENT_ID=kb-sync-acme AEPCTL_CLIENT_SECRET=kb-sync-acme-dev-secret uv run --project clients/aepctl aepctl capabilities list --output json
stat -f '%Lp' ~/.config/aepctl/credentials.json      # 600   (Linux: stat -c '%a')
```

### Out of scope

Any decision a person makes in the console; tenant and access administration; a command for the operator's break-glass (they stay in `aep`); a terminal user interface; shell completion beyond the generated one; publishing the package; storing a password; offline tokens.

### Pitfalls

- A refresh token that is rotated and not stored is a lost session and, with reuse detection, possibly a revoked one. Write the new token before using the new access token.
- `keyring` on a headless Linux host has no backend; the refusal is correct behaviour, not a bug to work around by falling back to a file silently.
- A `tty` check decides the default output format; a pipeline that sets `--output text` on purpose gets text.
- Do not add a command "just for me". The list above is the design; a new group of commands is an ADR-028 amendment.
- The identity provider's own page is where the password is typed. If a change makes `aepctl` ask for one, it is wrong.
