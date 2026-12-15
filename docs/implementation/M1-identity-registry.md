# M1 — Identity, Tenant Context, Registry, Contracts

**Outcome.** Requests are authenticated and carry a trustworthy tenant. Packs are validated, installed and
versioned. A sample tool is registered from a manifest and discoverable only by tenants and users entitled to it.

**Exit criteria** (specification, milestone 1):

- A tenant discovers only capabilities enabled for that tenant and subject — `test_discovery_is_tenant_and_subject_scoped`.
- Invalid manifests and incompatible tool schemas are rejected — one test per validation rule.

Rules for every work package: [00-plan.md §3](./00-plan.md).

---

## WP-1.1 — Authentication and the request principal

**Goal.** Verify bearer tokens, resolve the tenant, and give every handler a `Principal` and a `RequestContext`.
**Size.** M · **Use the stronger model.** · **Depends on.** WP-0.3
**Read first.** 04 §2.2, §3.1–§3.3; 02 §3.1–§3.3, §5 (headers), §5.8; [ADR-011](../decisions/ADR-011-identity-and-delegation.md).

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Add `pyjwt[crypto]`, `httpx` (runtime) |
| `aep/src/aep/auth/jwks.py` | `KeySetProvider` protocol; `HttpJwksProvider` (fetch, cache 10 minutes, at most one forced refetch per 30 seconds); `StaticJwksProvider` |
| `aep/src/aep/auth/verifier.py` | `TokenVerifier.verify(token) -> VerifiedClaims` — the six checks of 04 §3.1 |
| `aep/src/aep/auth/tenant.py` | `TenantResolver.resolve(claims) -> str` — 04 §3.2 |
| `aep/src/aep/auth/principal.py` | `build_principal(claims, tenant_id) -> Principal`; `subject_ref(tenant_id, subject_id)` |
| `aep/src/aep/auth/context.py` | A `ContextVar` holding the raw token as `SecretStr`; `current_token()` |
| `aep/src/aep/common/types.py` | Add `Principal`, `PrincipalSnapshot`, `RequestContext` (02 §3.1–§3.3) |
| `aep/src/aep/api/deps.py` | `get_principal`, `get_ctx` FastAPI dependencies |
| `aep/src/aep/api/middleware.py` | Correlation, 64 KiB body limit |
| `aep/src/aep/api/routers/me.py` | `GET /v1/me` |
| `aep/src/aep/runtime/container.py` | `Container` and `build_container(settings)`; holds the verifier, resolver, engines, clock |
| `aep/tests/support/tokens.py` | `TokenFactory`: one RSA key per test session, `mint(user="alice", **overrides)`, presets for the six development users, `jwks()` |
| `aep/tests/support/context.py` | `make_ctx(user="alice")` |

### Specification notes

- Use `jwt.decode(token, key, algorithms=settings.auth_algorithms, audience=…, issuer=…, leeway=…,
  options={"require": ["exp", "iat", "sub", "iss", "aud"]})`. Read the header first to select the key by `kid`.
  Reject a missing `kid`.
- Never derive the algorithm from the token. Never accept `HS*` — an RS public key used as an HMAC secret is the
  classic confusion attack, and the allow-list is what stops it.
- `subject_type` is `service` when the claims contain `client_id` and no `preferred_username`
  (Keycloak service-account tokens), else `user`.
- `roles` come from the claim named by `AEP_AUTH_ROLES_CLAIM`; if absent, fall back to `realm_access.roles`.
- `attributes` copies only the claims listed in `AEP_AUTH_ATTRIBUTE_CLAIMS`, and only string values.
- `email_verified` is the boolean claim of that name, `False` when absent or not a boolean. `principals()`
  includes `email:<lower-cased email>` only when `email` is set **and** `email_verified` is true (02 §3.1) —
  documents synchronised from other systems name readers by address, and an address nobody verified must not
  open them (04 §9.8, scenario S37).
- `permissions` stays empty in this work package (filled by WP-1.3).
- Every authentication failure: `401 auth.invalid_token` (or `auth.missing_token`), identical body regardless of
  cause, plus an `auth.denied` audit event under tenant `_platform` whose details carry the failure *reason
  code* (`bad_signature`, `expired`, `wrong_audience`, …) but never the token.
- Tenant failures are `403`: `auth.tenant_unresolved` or `auth.tenant_suspended`.
- `get_ctx` builds the `RequestContext`: registry revision `0` and policy revision `"bootstrap"` until WP-1.3
  and WP-3.1 supply real ones; budget = platform defaults ∧ tenant settings.

### Tests

`aep/tests/unit/test_token_verifier.py` — each mints a valid token and breaks one property:
`test_valid_token`; `test_bad_signature`; `test_wrong_issuer`; `test_wrong_audience`; `test_expired`;
`test_issued_in_future`; `test_missing_sub`; `test_alg_none_rejected`; `test_hs256_rejected`;
`test_missing_kid_rejected`; `test_unknown_kid_triggers_one_refetch`; `test_refetch_is_rate_limited`;
`test_leeway_applied`.

`aep/tests/unit/test_principal.py`: `test_principals_order`; `test_email_principal_only_when_verified`;
`test_email_principal_is_lower_cased`; `test_email_verified_non_boolean_is_false`.

`aep/tests/unit/test_tenant_resolver.py` (S02): `test_object_claim`; `test_array_claim`; `test_string_claim`;
`test_no_organization`; `test_two_organizations`; `test_platform_alias_rejected`; `test_invalid_alias_pattern`;
`test_unknown_tenant`; `test_suspended_tenant`.

`aep/tests/security/test_authn.py` (through HTTP, scenarios S01–S03): `test_no_token_is_401`;
`test_failure_bodies_are_identical`; `test_tenant_header_is_ignored`; `test_tenant_in_body_is_ignored`;
`test_auth_denied_is_audited_without_token`; `test_me_returns_principal`.

### Acceptance

```bash
cd aep && uv run pytest -m "unit or security" tests/unit/test_token_verifier.py \
  tests/unit/test_tenant_resolver.py tests/unit/test_principal.py tests/security/test_authn.py
make aep-up && curl -fsS -H "Authorization: Bearer $(make -s aep-token USER=alice)" localhost:8100/v1/me
# {"subject_id":"…","tenant_id":"acme","username":"alice","roles":[…],"permissions":[]}
```

### Out of scope

Permission resolution, policy, rate limiting, token exchange, transaction tokens.

### Pitfalls

- Do not use OIDC discovery to locate the key set (04 §3.1).
- The raw token never enters `Principal`, a log line or a span.
- `PyJWKClient` is synchronous. Fetch keys with `httpx.AsyncClient` and build keys with
  `jwt.PyJWK.from_dict` instead.

---

## WP-1.2 — Manifest models and the validator

**Goal.** Parse every manifest kind into typed models and reject unsafe or inconsistent packs before installation.
**Size.** L · **Depends on.** WP-0.1
**Read first.** 08 in full; 02 §2, §11.6 (the three operation schemas only); [ADR-004](../decisions/ADR-004-manifest-versioning.md).

### Deliverables

| File | Content |
|---|---|
| `aep/pyproject.toml` | Add `pyyaml`, `jsonschema`, `jinja2`, `packaging` |
| `aep/src/aep/registry/manifests.py` | Pydantic models: `Envelope`, `DomainPackSpec`, `CapabilitySpec`, `ToolSpec`, `AgentSpec`, `WorkflowSpec`, `IntentSpec`, `EntityTypeSpec`, `KnowledgeSourceSpec`, `SemanticModelSpec` (with `VerifiedQuery`), `EvaluationSuiteSpec`, `McpServerSpec`; aliases generate camelCase |
| `aep/schemas/semantic/*.json` | The six fixed schemas of the semantic operations — `describe`, `values`, `query`, each `-input` and `-output` — written by hand from 02 §11.6 and committed. The validator needs them now (rules C4, S17); the operations themselves arrive in WP-6.5. |
| `aep/src/aep/registry/schema_export.py` | Writes `aep/schemas/manifests/<Kind>.json`; `aep registry export-schemas` |
| `aep/schemas/manifests/*.json` | Generated and committed |
| `aep/src/aep/registry/loader.py` | `load_pack(path) -> PackBundle` (manifests, resolved schemas, file inventory, content hash) |
| `aep/src/aep/registry/validator.py` | `validate_pack(bundle, *, platform_version, granted_tier, existing) -> ValidationReport` |
| `aep/src/aep/registry/rules/` | One module per rule group: `structure.py` (V1–V5), `references.py` (R1–R4), `contracts.py` (C4–C11), `safety.py` (S1–S8, S10–S12, S14–S19), `coverage.py` (K1–K11, severity `warning`) |
| `aep/src/aep/common/text.py` | `fold(s)` (05 §3.1) — used here by the coverage rules and later by `aep.intent` |
| `aep/src/aep/common/compound.py` | `JOINERS`, `COMPOUND_MIN_SIDE_TOKENS = 3`, `compound_hint(folded_text) -> bool` (05 §3.5) — pure; used here by rule K10 and later by the classifier |
| `aep/src/aep/common/ports.py` | `PlanExampleChecker` — `check(tasks, intent_spec, entities, request, bundle) -> list[issue]`; create the file if it does not exist yet. The registry never imports `aep.planning`: the composition root injects an implementation (WP-4.1) |
| `aep/tests/fixtures/packs/valid_plan/` | A plan intent with two read-only capabilities, a `many` entity, one plan example, a `routing` suite with 5 compound and 5 look-alike cases and a `planner` suite of 10 (see Tests) |
| `aep/src/aep/registry/contract_hash.py` | `contract_hash(spec, input_schema, output_schema)`; `is_breaking(old, new)` |
| `aep/src/aep/cli.py` | `aep registry validate <dir> [--json]`; `aep pack new <pack_id>` (scaffolds 08 §2) |
| `aep/tests/support/packs.py` | `pack_builder(tmp_path)` → a valid minimal pack plus `.mutate(file, fn)` |
| `aep/tests/fixtures/packs/valid_minimal/` | One capability, one HTTP tool, one intent, one entity type, schemas, a template |
| `aep/tests/fixtures/packs/valid_semantic/` | A semantic model with its verified queries, three semantic tools, an agent with `context`, a `semantic_query` suite (see Tests) |

### Specification notes

- `ValidationReport = { valid: bool, issues: [ { rule, severity, file, path, message } ] }`. Collect every
  issue; do not stop at the first. `severity` is `error` or `warning`; `valid` is true when no issue is an
  `error`. Rules V, R, C and S produce errors; the coverage rules K1–K11 (08 §12) produce warnings. The CLI
  prints `valid: <n> errors, <m> warnings` and exits non-zero only on errors.
- `IntentSpec` carries `notFor`, `examples`, `negativeExamples`, `patterns`, `excludePatterns` (08 §8.1) —
  `patterns` may be empty. `EntityTypeSpec` carries `mentionPatterns` and, for `extractor: lookup`, the `lookup`
  block (08 §8.2); the block is required for that extractor and forbidden for the others.
- **Multi-step declarations** (08 §4, §6, §8.1, §8.4; ADR-021). `IntentSpec.strategy` (`single | plan`),
  `IntentSpec.planExamples` (paths; only with `plan`; at most 3) and, per entity, `many` (default false).
  The loader reads each plan example into `bundle.plan_examples[intent_id]` as `{ request, entities, tasks }`.
  `CapabilitySpec.planning.freeTextInputs` (default empty). `EvaluationSuiteSpec.repeat` (1–8, default 1).
  Rules: **S19** (a plan intent's capability list), **S5** also caps an agent's `allowedCapabilities` at 12,
  **C7** as reworded (`many` maps to an array input; `mapsTo` unused for plan intents), **C11** (free-text
  inputs are top-level strings with `maxLength` ≤ 500). **C10** needs the plan validator, which lives in a higher layer: the rule takes an optional
  `env.plan_checker` (the `PlanExampleChecker` port); with none supplied it only checks that each example
  parses and uses the intent's capabilities. WP-4.1 supplies the checker through the composition root. **K10**
  counts, over the pack's `routing` datasets, cases with `expected_parts` and cases without them whose folded
  `text` makes `compound_hint` true; it applies only to a pack with two or more routable intents. **K11**
  counts `planner` cases per plan intent (by the capability set of `expected` or, failing that, all planner
  cases of the pack when it has one plan intent) and those with `expected_outcome: not_possible`.
- The fixture packs `valid_semantic` and `valid_knowledge` must stay free of warnings: keep each to a single
  routable intent (rule K10 then does not apply) or give its routing dataset the ten cases K10 asks for.
- **`compound_hint`** exactly as 05 §3.5: on folded text, true for two or more `?`, or when any occurrence of
  a joiner leaves at least three word tokens (`\w+`) on each side. No model, no I/O.
- **Semantic models (08 §8.6).** `SemanticModelSpec`: `provider`, `connection` (`baseUrl`, `view`, `audience`),
  `classification`, `measures[]` (`name`, `additive` default false, `synonyms`, `visibleTo`), `dimensions[]`
  (`name`, `values` ∈ `enumerate | search | none` default `search`, `valueAliases`, `synonyms`, `untrusted`
  default false, `visibleTo`), `segments[]` (`name`, `synonyms`, `visibleTo`), `defaults`, `limits`,
  `verifiedQueries` (a path). The loader reads the verified-queries YAML into `bundle.verified_queries[model_id]`
  as `VerifiedQuery` (`id`, `questions`, `query`, `parameters`, `verifiedBy`, `verifiedAt`, `note`); `query` is
  kept as a plain mapping and validated against `aep/schemas/semantic/query-input.json` by rule S17.
- **Semantic tools.** `ToolSpec.implementation` gains the variant `{ type: semantic, modelRef, operation }`; for
  it `inputSchema` and `outputSchema` must be absent, and the loader attaches the fixed schemas of the
  operation so every later rule (C4 included) sees a tool with schemas. A capability whose tool is semantic
  likewise omits its schemas and inherits the tool's.
- **Agent context.** `AgentSpec.context`: a list of `{ capability, arguments }`; an argument value is a JSON
  literal or a string of the form `$input.<property>` (rule C9).
- **Evaluation target.** `EvaluationSuiteSpec.target`: optional `{ capability, semanticModel }`, required when
  `type` is `semantic_query`. Rules K6 and K7 read `semantic_query` datasets the way K3 and K4 read routing
  datasets: the case fields `question`, `as_user` and `expected_outcome` only. `retrieval` and `grounding`
  suites require `target.capability` naming a `retrieval` capability; K8 reads their case fields
  `as_user` and `expected_outcome` only.
- **Knowledge sources (08 §8.3).** `KnowledgeSourceSpec`: `loader` (`type` ∈ `local_files | push`; `path` and
  `glob` for the first), `parser` ∈ `markdown | docling` (default `markdown`),
  `chunking` (`strategy`, `maxTokens`, `overlapTokens`, `contextualize` default false), `embeddingProfile`,
  `classification`, `trusted`, `contact` (optional), `defaultAcl`, `documentAcl`, `aclSync` (`maxAgeHours`,
  `principalMap[]` of `{ from, to }`, `broadPrincipals[]`), `permission`. Rules S10 and S18 decide which of the
  ACL fields each loader type must and must not carry. For K9 the loader also reads the front matter of a
  `local_files` source's documents — `kind` and `validUntil` only — into `bundle.knowledge_documents[source_id]`.
- **Retrieval capabilities (08 §4.1).** `CapabilitySpec.implementation` for `executionType: retrieval` carries
  `knowledgeSources` and the optional settings `queryPlanning`, `candidates`, `rerank`, `topK`,
  `maxPerDocument`, `contextNeighbours`, `contextMaxTokens`, `verify`, each with the default and range of the
  table in 08 §4.1; an out-of-range value is a V1 error from the kind's JSON Schema. There is no threshold
  field — do not add one (02 §14.7).
- K-rules compare texts after `fold` (05 §3.1). Put `fold` in `aep/src/aep/common/text.py` so the registry and,
  later, `aep.intent` share one implementation.
- Implement each rule as a function `rule_<id>(bundle, env) -> list[Issue]`, registered in a list. The rule id in
  an issue is exactly the id in 08 §12.
- Rules deferred to later work packages, registered now as no-ops that return nothing: C1–C3 and S13 (need the
  SDK — WP-1.4), S9 (needs OPA — WP-3.1). C10 is partial until WP-4.1 supplies `plan_checker` (above).
- Path safety (V3): resolve each referenced path against the pack root and require the result to stay inside it.
- JSON Schema references between a pack's schema files (`$ref` to a sibling file) are resolved at load time into
  a single self-contained schema; remote `$ref` is rejected.
- C8 renders each template in a `jinja2.sandbox.SandboxedEnvironment` with `undefined=StrictUndefined` against
  an example object generated from the schema (use each property's `examples[0]`, else a type-appropriate dummy).
- S11: reject a pattern that contains a quantified group which itself contains a quantifier
  (`(a+)+`, `(a*)*`, `(a|aa)+`) — detect with `re._parser` (`sre_parse`) by walking the parsed tree. Also cap
  pattern length at 300 characters.
- S6: flag an input-schema property whose name is one of `sql`, `query_string`, `command`, `script`, `code`,
  `shell`, `expression`, or whose description matches `\b(sql|shell|script|arbitrary)\b`; and any
  `format: uri` string property lacking both `enum` and a `pattern` that begins `^https?://<literal host>`.
- `is_breaking` compares schemas structurally: a removed property, a new entry in `required`, a changed `type`,
  a narrowed `enum`, plus a changed permission or a raised tier.

### Tests

`aep/tests/unit/test_manifest_models.py`: every example manifest in `docs/platform/08-domain-pack-sdk.md` parses
(the test extracts the fenced YAML blocks with a `kind:` line and loads each).

`aep/tests/unit/test_validator_rules.py`: `test_valid_minimal_pack_has_no_errors`, then **one parametrised case
per rule id** — mutate the valid pack to violate exactly that rule and assert that rule id (and no unrelated
error) is reported. Minimum set of mutations:

| Rule | Mutation |
|---|---|
| V2 | Capability id `Weather.Read` |
| V3 | `inputSchema: ../../etc/passwd` |
| V4 | Schema object without `additionalProperties` |
| V5 | `platformCompat: ">=9.0"` |
| R1 | `toolRef` naming a tool that does not exist |
| R2 | Capability permission `platform.tenant.admin` |
| C4 | Tool requires an input the capability schema lacks |
| C6 | Workflow step referencing `${steps.missing.output.x}`; a two-step cycle |
| C7 | Intent `mapsTo` naming a non-existent argument |
| C8 | Template using an undefined variable |
| S1 | `sideEffect: true` with tier R1 |
| S2 | Tier R3 with no `approval.summaryTemplate` |
| S3 | Capability tier below its tool's |
| S4 | Agent allow-listing a side-effecting capability |
| S5 | `maxSteps: 500`; `longTermMemory: true` |
| S6 | Tool input property named `sql` |
| S7 | `urlTemplate: "http://{host}/x"` |
| S10 | `defaultAcl: []`; a `local_files` source with an `aclSync` block; a `local_files` source with `parser: docling` |
| S11 | Pattern `(a+)+$` |
| S12 | An AWS-style key in a prompt file |
| S14 | Retrieval suite with no forbidden documents |
| S15 | `lookup` entity naming a side-effecting capability; a `queryArgument` the input schema lacks; `resultsPath` that is not an array |
| C9 | Agent `context` naming a capability outside `allowedCapabilities`; `$input.missing`; three entries |
| S16 | Semantic tool with `auth.mode: api_key`; with an extra egress host; with `sideEffect: true`; with `dataClassification` below the model's; declaring an `inputSchema` |
| S17 | Verified query naming an undeclared member; a verified query without `verifiedBy`; two verified queries sharing a question after folding; `valueAliases` on a `search` dimension; an `untrusted` dimension with `values: enumerate`; an untrusted dimension whose `query` tool is `outputTrust: trusted`; 61 members; `parameters: [limit]` |
| S5 (agents) | An agent with 13 `allowedCapabilities` |
| S19 | A plan intent with one capability; with 13; listing a side-effecting capability; listing a tier R2 read; listing a workflow capability; `planExamples` on a `single` intent |
| C7 (`many`) | A `single` intent whose `many` entity maps to a string input |
| C10 | A plan example that does not parse; one whose task uses a capability outside the intent's list |
| C11 | `freeTextInputs` naming a property that does not exist; a number property; a string without `maxLength`; with `maxLength: 2000` |
| S18 | A `push` source without `aclSync`; with `maxAgeHours: 0`; with a `defaultAcl`; a `principalMap` entry whose `to` is `user:someone`; two entries with the same `from`; a `confidential` source whose `defaultAcl` contains `tenant:acme` |

Coverage warnings, in the same file — each asserts the rule id is reported with severity `warning` and that
`valid` stays true: `test_k1_few_examples`; `test_k1_patterns_without_examples`; `test_k2_required_entity_without_prompt`;
`test_k3_too_few_dataset_cases`; `test_k4_dataset_case_repeats_example`; `test_k4_example_shared_by_two_intents`;
`test_k5_few_verified_queries`; `test_k5_member_used_by_no_verified_query`; `test_k6_too_few_semantic_cases`;
`test_k6_no_decline_cases`; `test_k6_single_user`; `test_k7_case_repeats_verified_question`;
`test_k8_too_few_retrieval_cases`; `test_k8_too_few_grounding_cases`; `test_k8_no_insufficient_cases`;
`test_k8_single_user`; `test_k9_approved_answer_expiring`; `test_k10_too_few_compound_cases`;
`test_k10_too_few_look_alike_cases`; `test_k10_not_applied_to_a_single_intent_pack`;
`test_k11_plan_intent_without_example`; `test_k11_too_few_planner_cases`; `test_k11_no_decline_cases`.
The multi-step cases build on `valid_plan`, which must validate with no errors and no warnings
(`test_valid_plan_pack_is_clean`).

`aep/tests/unit/test_compound_hint.py` — a parametrised table of at least 20 folded texts, including:
`"weather in hanoi and da nang"` (false: two tokens after the joiner); `"compare sales for q2 and q3"`
(false); `"what is the weather in hanoi and what is the expense deadline"` (true);
`"which team has the highest cure rate, and what counts as a cure?"` (true); two questions with two `?`
(true); a sentence break with three tokens on each side (true); `"open cases over 90 days and by team"`
(false: two tokens after); `"open cases over 90 days and sort by balance"` (true — a look-alike the model
will return as one request); an empty string (false). Also `test_hint_is_pure`.
The knowledge cases build on a third fixture, `aep/tests/fixtures/packs/valid_knowledge/` — one `local_files`
source with three documents and one approved answer, one `push` source with an
`aclSync` block, a retrieval capability over each, a `retrieval` suite of 20 cases and a `grounding` suite of
12 (three expecting `insufficient`, two users) — which must validate with no errors and no
warnings (`test_valid_knowledge_pack_is_clean`).
The semantic cases build on a second fixture, `aep/tests/fixtures/packs/valid_semantic/` — a `SemanticModel`
with six members and five verified queries, three semantic tools and their capabilities, one agent with a
`context` entry (its capability `routable: false`, so the fixture needs no intent and no routing suite), and a
`semantic_query` suite of 30 cases — which must itself validate with no errors and no warnings
(`test_valid_semantic_pack_is_clean`).
Also `test_intent_without_patterns_is_valid` and `test_intent_with_neither_patterns_nor_examples_fails_s11`.

`aep/tests/unit/test_contract_hash.py`: `test_hash_is_stable`; `test_description_change_is_not_breaking`;
`test_new_required_input_is_breaking`; `test_removed_output_is_breaking`; `test_breaking_without_major_bump_fails_v2`.

### Acceptance

```bash
cd aep && uv run pytest -m unit tests/unit/test_manifest_models.py tests/unit/test_validator_rules.py tests/unit/test_contract_hash.py
uv run aep registry validate tests/fixtures/packs/valid_minimal          # "valid: 0 errors, …" (coverage warnings are expected for a minimal pack)
uv run aep registry export-schemas && git diff --exit-code schemas/      # generated schemas are committed and current
```

### Out of scope

Persistence, lifecycle, signing, executing tools, policy-file validation.

### Pitfalls

- Manifests are camelCase, Python is snake_case: use `alias_generator=to_camel` with `populate_by_name=True`, and
  `extra="forbid"` so a misspelt key is an error rather than ignored.
- `yaml.safe_load` only. Never `yaml.load`.
- Validate ids with the regular expressions in 02 §2, not ad hoc.

---

## WP-1.3 — Registry: persistence, lifecycle, installation, discovery

**Goal.** Store releases and items, move them through the lifecycle, enable packs per tenant, and serve
tenant- and subject-scoped discovery.
**Size.** L · **Depends on.** WP-1.1, WP-1.2
**Read first.** 03 §4; 08 §9; 02 §6, §12.2; 01 §3.1.

### Deliverables

| File | Content |
|---|---|
| `aep/migrations/versions/0002_registry.py` | 03 §4 |
| `aep/src/aep/registry/repository.py` | Releases, items, transitions, tenant packs, overrides, revision |
| `aep/src/aep/registry/lifecycle.py` | `TRANSITIONS` table (08 §9) and `transition(release, to, actor, comment)` |
| `aep/src/aep/registry/installer.py` | `submit(bundle, actor) -> release_id`; `autoload(packs_dir, names)` for `dev`/`test` |
| `aep/src/aep/registry/snapshot.py` | `RegistrySnapshot` (immutable, in memory) and `RegistryCache` (reloads when the revision moves; polls every 5 s) |
| `aep/src/aep/registry/views.py` | `CapabilityView`, `ToolView`, `AgentView`, `IntentView` — the read models other modules use |
| `aep/src/aep/policies/permissions.py` | `resolve(tenant_id, principals) -> frozenset[str]` (02 §12.2); `has_permission(perms, wanted)` with `.*` wildcard |
| `aep/src/aep/api/deps.py` | `require_permission("platform.registry.submit")` dependency; `get_principal` now fills `permissions` |
| `aep/src/aep/api/routers/registry.py` | `POST /v1/registry/validate`, `POST /v1/registry/releases`, `GET /v1/registry/releases/{id}`, `POST …/transitions` |
| `aep/src/aep/api/routers/capabilities.py` | `GET /v1/capabilities`, `GET /v1/capabilities/{id}`, `GET /v1/agents` |
| `aep/src/aep/api/routers/admin.py` | `GET/POST /v1/admin/tenants`, `PUT /v1/admin/tenants/{id}/packs/{pack_id}`, `PUT …/role-bindings` |
| `aep/tests/support/registry.py` | `registry_with(*pack_dirs)` → an active snapshot without HTTP |

### Specification notes

- **Snapshot.** Built from all items whose status is `active` or `deprecated`, plus tenant bindings. Accessors:
  `capability(id, version=None)`, `tool(id, major)`, `agent(...)`, `intents_for(tenant_id)`,
  `capabilities_for(tenant_id)`, `is_enabled(tenant_id, capability_id)`. Look-ups by pinned version may return a
  deprecated item; look-ups without a version return only the active one.
- **Revision.** Every write that changes what is routable — a transition to or from `active`, `deprecated`,
  `suspended`, `retired`; a tenant pack or override change; a role-binding change — increments
  `control.registry_revision` in the same transaction.
- **Lifecycle.** `transition` checks the table, the actor's permission, and separation of duties (reviewer ≠
  submitter; re-activator ≠ suspender). Activation deprecates the previously active version of each item in the
  same transaction. Each transition inserts `control.registry_transitions` and an audit event
  `registry.transition` under tenant `_platform`.
- **Auto-approve.** With `AEP_REGISTRY_AUTO_APPROVE=true` (dev/test only) `autoload` submits each named pack and
  walks it to `active` as actor `system:autoload`, skipping the separation-of-duties check and logging that it did.
- **Enabling a pack** for a tenant upserts `tenant_packs`, copies the pack's `roleBindings` into
  `control.role_bindings` with `source='pack'`, and bumps the revision. Disabling removes those bindings.
- **Discovery** returns a capability only if **all** hold: the item is `active`; `routable: true`; its pack is
  enabled for the caller's tenant and not overridden off; the caller holds its `authorization.permission`.
  Anything else is absent, and `404` by id. (Policy-based authorization replaces the permission check in WP-3.1
  without changing this endpoint's contract.)
- `require_permission` is a plain role-binding check in this work package. WP-3.1 re-implements it on the policy
  decision point; call sites do not change.
- The seed (`aep dev seed`) now also enables `AEP_PACKS_AUTOLOAD` packs for tenant `acme` only.

### Tests

`aep/tests/unit/test_lifecycle.py`: every legal transition; every illegal pair raises; reviewer-is-submitter
rejected; re-activation by the suspender rejected.

`aep/tests/integration/test_registry_lifecycle.py`:

| Case | Asserts |
|---|---|
| `test_submit_validates_and_stores` | Release `validated`; items stored with contract hashes |
| `test_invalid_pack_stays_draft_with_report` | Issues returned; nothing routable |
| `test_activation_deprecates_previous_version` | v1 `deprecated`, v2 `active`; unique-active index holds |
| `test_breaking_change_needs_major_bump` | v1.1 with a removed property rejected by V2 |
| `test_revision_bumps_and_cache_reloads` | Snapshot changes within the poll interval |
| `test_transitions_are_audited` | One `registry.transition` event per move, tenant `_platform` |
| `test_suspended_item_not_resolvable` | `capability(id)` returns nothing; pinned look-up raises `capability.revoked` |

`aep/tests/integration/test_discovery.py`:

| Case | Asserts |
|---|---|
| `test_discovery_is_tenant_and_subject_scoped` | `alice` (acme, employee) sees the minimal pack's capability; `dave` (globex, pack not enabled) does not; an `acme` user without the permission does not |
| `test_unlisted_capability_is_404_not_403` | By-id for an existing but unauthorised capability → `404 resource.not_found` (S07) |
| `test_internal_capabilities_are_hidden` | `routable: false` never listed |
| `test_enabling_pack_seeds_role_bindings` | Bindings appear; disabling removes them |
| `test_permission_wildcard` | `collections.*` grants `collections.metrics.read` |

### Acceptance

```bash
cd aep && uv run pytest -m "unit or integration" tests/unit/test_lifecycle.py \
  tests/integration/test_registry_lifecycle.py tests/integration/test_discovery.py
make aep-up
TOKEN=$(make -s aep-token USER=carol)
curl -fsS -H "Authorization: Bearer $TOKEN" localhost:8100/v1/capabilities | python -m json.tool
```

### Out of scope

Signature verification (WP-8.1), policy-engine authorization (WP-3.1), evaluation gates on activation (WP-7.2),
the kill-switch endpoint (WP-7.4).

### Pitfalls

- The snapshot is immutable; never mutate it in place — build a new one and swap the reference.
- Tenant-scoped control tables (`tenant_packs`, `role_bindings`) are under row-level security: write them through
  `control_session(tenant_id=…)`.
- Reviewer and submitter are compared by `subject_id`, not by username.

---

## WP-1.4 — Tool SDK, the Python adapter and the first sample tool

**Goal.** Give packs a minimal SDK, load Python tools by entry point, and register the sample weather capability.
**Size.** M · **Depends on.** WP-1.3
**Read first.** 08 §1–§5, §8.1–§8.2, §11, §12 (rules C1–C3, S13); 02 §11.1–§11.2; usecases/01 §1.

### Deliverables

| File | Content |
|---|---|
| `aep/src/aep/sdk/__init__.py`, `sdk/tools.py` | `tool` decorator, `ToolContext` protocol, `ToolError`, `SubjectRef` |
| `aep/src/aep/sdk/testing.py` | `FakeToolContext`, `assert_tool_contract`, `load_manifest` |
| `aep/src/aep/tools/adapters/python.py` | `PythonToolAdapter.load(tool_view) -> ToolCallable`; caches per registry revision |
| `aep/src/aep/registry/rules/contracts.py`, `safety.py` | Implement C1, C2, C3, S13 |
| `domain_packs/sample_pack/` | `__init__.py`, `pack.yaml` (declaring only the weather permission and its role binding for now — each later work package adds the permissions of the capabilities it introduces, ending at the form shown in 08 §3), the weather intent, the `sample.location` entity type with its gazetteer, the weather capability and tool manifests, schemas, `tools/weather.py`, `templates/weather-current.md.j2`, `tests/test_weather.py` |
| `aep/.importlinter` | A `forbidden` contract: `sample_pack` may not import `aep.*` except `aep.sdk` |
| `Makefile` | `aep-test` also runs `pytest ../domain_packs/sample_pack/tests` |

### Specification notes

- `@tool(id=…, version=…)` attaches `__aep_tool__ = ToolMeta(id, version, input_model, output_model)` to the
  function, reading the models from the type hints of `args` and the return annotation. It requires a coroutine
  function with exactly the parameters `(args, ctx)`.
- `ToolError(code, message, details=None)`: `code` must start with `tool.` and be in the catalogue.
- `aep.sdk` must not import any other `aep` module (the import contract enforces it), so it defines its own
  `ToolContext` protocol and a tiny `SubjectRef` model; the platform's concrete context (WP-3.2) satisfies the protocol.
- The adapter imports `module:function`, and refuses unless the module's top-level package equals the pack's
  declared `pythonPackage` and the pack's granted tier is `trusted_in_process`.
- C2 compares `input_model.model_json_schema()` and the manifest schema after normalisation (drop `title`,
  sort `required`, inline `$defs`). They must describe the same properties, types and required set.
- S13 parses each `.py` file of the pack with `ast` and rejects forbidden imports and calls (08 §12).
- `FakeToolContext(tenant_id, *, now=…, secrets=None, http=None, config=None)` — everything a tool can ask for,
  in memory.
- The weather tool is exactly the listing in 08 §11.1. Templates: English
  `{{ location_label }}: {{ temperature_c }}°C, {{ condition }}. Observed {{ observed_at }}.`

### Tests

`aep/tests/unit/test_sdk.py`: `test_decorator_records_models`; `test_sync_function_rejected`;
`test_wrong_signature_rejected`; `test_tool_error_requires_catalogued_tool_code`;
`test_sdk_imports_nothing_from_platform` (import contract).

`aep/tests/unit/test_python_adapter.py`: `test_loads_entrypoint`; `test_rejects_module_outside_pack_package`;
`test_rejects_isolated_tier`; `test_id_or_version_mismatch_fails_c1`.

`aep/tests/unit/test_validator_rules.py` (extend): C1, C2, C3, S13 cases — including a pack file that imports
`requests` and one that imports `aep.storage`.

`domain_packs/sample_pack/tests/test_weather.py`: the three tests in 08 §11.2.

`aep/tests/integration/test_sample_pack_registered.py`: `test_sample_pack_validates`;
`test_weather_capability_discoverable_by_alice`; `test_not_discoverable_by_dave`.

### Acceptance

```bash
cd aep && uv run aep registry validate ../domain_packs/sample_pack
uv run lint-imports
uv run pytest -m "unit or integration" tests/unit/test_sdk.py tests/unit/test_python_adapter.py \
  tests/integration/test_sample_pack_registered.py ../domain_packs/sample_pack/tests
make aep-up
curl -fsS -H "Authorization: Bearer $(make -s aep-token USER=alice)" localhost:8100/v1/capabilities \
  | python -c "import json,sys; print([c['capability_id'] for c in json.load(sys.stdin)])"
# ['weather.current.read']
```

### Out of scope

Executing the tool through the gateway (WP-3.2), HTTP and MCP adapters, the rest of the sample pack.

### Pitfalls

- Pack code is found through the path (`pythonpath` in pytest, `PYTHONPATH=/srv/domain_packs` in the image), not
  installed into the platform environment.
- Do not let the platform import `sample_pack` at module import time — only the adapter imports it, by string.
