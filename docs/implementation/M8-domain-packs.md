# M8 — Domain-Pack Enablement

**Outcome.** A pack is built reproducibly, signed, reviewed, evaluated and activated without a platform release.
All twenty-five scenarios pass — against the running stack where they are end-to-end tests, in process where
they are not (T10, T11, T14, T18, T20–T22). External tools can be reached over MCP
behind the same gateway.

**Exit criteria** (specification, milestone 8, and the definition of done in §22):

- A new pack installs and serves a request with no change under `aep/src` — scenario T15.
- An unsigned or unreviewed pack cannot become active outside development — `test_unsigned_rejected_outside_dev`.
- T01–T25 all pass — `make aep-verify`.
- A remote tool whose description changes after review is disabled — S23.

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
| `aep/src/aep/registry/bundle.py` | `build_bundle(pack_dir) -> Bundle(bytes, content_hash)`; `extract_bundle(data, dest)` |
| `aep/src/aep/registry/signing.py` | `SignatureVerifier.verify(bundle, signature) -> SignerIdentity`; `parse_trusted_signers(setting)` |
| `aep/src/aep/registry/installer.py` | `submit` from a bundle; dependency resolution; code-identity check for Python packs |
| `aep/src/aep/registry/lifecycle.py` | Review records the granted trust tier; activation preconditions (08 §9) |
| `aep/src/aep/evaluation/baselines.py` | `baselines_to_name(release_id) -> list[BaselineRef]` — the baselines the release's review must name (below): one `BaselineRef(run_id, suite, approved_by, approved_at, counts)` for each run approved as a baseline for one of the pack's suites since its last active release. It reads `evals.evaluation_runs` (WP-7.2 writes the `baseline_*` columns) and is the one function that answers the question: the check of `security_review → approved` calls it here, and WP-11.1 reuses it for the release page |
| `aep/src/aep/api/routers/registry.py` | Multipart upload on `POST /v1/registry/releases` and `/validate` (bundle ≤ 50 MiB on these routes only) |
| `aep/src/aep/evaluation/harness.py`, `cli.py` | `aep eval run --release <release_id>` — evaluates a candidate release |
| `aep/src/aep/cli.py` | `aep pack build`, `aep pack verify`, `aep registry submit`, `aep registry transition` |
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
  `trusted_in_process`; the package named by `pythonPackage` is importable in the running image; and the hash of
  that package's files on disk (computed with the same exclusions) equals the corresponding part of the bundle.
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
- **Rollback** is a transition of the previous release back to `active`; test it.

### Tests

`aep/tests/unit/test_bundle.py`: `test_build_is_byte_identical_across_mtimes_and_owners`;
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
| `test_python_code_must_match_the_image` | One byte differs → rejected |
| `test_activation_needs_passing_runs_for_this_release` | No run → `409`; a failed run → `409`; passing runs but no containment report → `409` naming the report; passing runs and a stored passing containment report (a row of `evals.evaluation_runs` with `suite_id = 'platform.containment'`, written by the fixture) → `active` |
| `test_candidate_evaluation_changes_no_control_row` | |
| `test_collision_with_another_pack` · `test_unsatisfied_dependency` · `test_incompatible_platform_range` | R4, R1, V5 |
| `test_activation_blocked_without_pack_policy_in_bundle` | |
| `test_rollback_reactivates_previous_release` | |
| `test_approval_needs_every_warning_fixed_or_accepted` | A release whose pack has a retrieval capability and no objective (K16): `security_review → approved` is `409` until the comment names `K16`; then `approved` |
| `test_unvalidated_evaluator_activates_as_report_only` | A release whose `Evaluator` has no `evals.judge_validations` row activates; the evaluator is listed as report-only, and a gate on `evaluator:<id>` is reported and does not count |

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
| `aep/tests/support/scenarios.py` | `SCENARIOS`: scenario id → test node id (or a list of them), for T01–T25 and S01–S85. S86–S90 belong to deep dive 09 and are entered later: S88–S90 by WP-11.2, S86 and S87 — tests of the console's own suites — by WP-11.3 |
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
- **S10, S11 and S27 are named, not inferred.** Validator rules are `SF1`–`SF32`, so a rule id cannot be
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
