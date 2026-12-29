# ADR-025 — Quality is judged by the use case's expert, inside the platform; judges are measured before they are believed

**Status:** Accepted · 2026-12-25 · amends [ADR-013](./ADR-013-observability.md) · amended by [ADR-026](./ADR-026-one-console.md): what a reviewer is shown until their verdict is final (after 24 hours, with all the verdicts the item needs, or when they ask to see it), the reviewer's own export of the items they judged, and baseline approval by two signed-in people

Review behind it: [deep dive 08](../deep-dives/08-evaluation-and-observability.md).

## Context

ADR-013 made OpenTelemetry the only instrumentation interface, kept audit apart from telemetry, turned
content capture off by default and made Langfuse an optional store. The evaluation design gave every step a
suite with gates. A review of both against the products teams use, the published method for evaluating
language-model applications, the OpenTelemetry conventions and what frameworks ask an operator to show
found the instruments sound and these gaps around them:

1. **Nobody could say an answer was right after launch.** An expert could label what a user meant, not what
   the user was told. Live quality rested on ratings that few users give.
2. **Failures had one name.**
3. **The judging model was unmeasured.** Its verdict removed statements from answers and fed a gate, and it
   had never been compared with a person.
4. **Gates claimed more than their suites could carry**: thresholds of 0.90 on 10 to 42 cases, and a
   regression rule of two points.
5. **Production objectives covered availability and latency only.**
6. **Nothing in production recorded what a model was shown**, and the setting that would was refused there.
7. **The only review screen was in an outside store** whose open-source edition cannot give a user access to
   one project only, set retention or record who read what. Each alternative lacks at least one of
   per-project access, expiry and a read record in its open-source edition.
8. **A model profile did not record which provider model it was pinned to or when that model retires.**
9. **Alerts had thresholds and, mostly, no receiver.** No role was accountable for quality.

## Decision

1. **Production judgement lives in the platform.** Review items, verdicts, judges' results and the quality
   figure are platform records under its row-level security, permissions, retention and audit. An outside
   store is an **engineering workbench** for development and staging.
2. **The workbench is a deployment choice.** The contract is OpenTelemetry over HTTP with the GenAI
   attributes and the `gen_ai.evaluation.result` event. Langfuse stays in the Compose profile; Opik and
   MLflow are an exporter block each. A team that runs one of them uses it.
3. **An expert reviews answers.** A tenant opts in. Each week a random sample for each capability the
   pack has given an objective, chosen by a hash of the request id, and separately the flagged requests,
   are queued. A verdict is pass, fail or
   unsure; a fail names one failure mode. The reviewer reads a record assembled from the platform's tables
   — nothing is copied — that carries no identity.
4. **A reviewer is shown only what they could have been told — or what a grant made for the purpose
   allows.** Nobody reviews their own request. An answer drawn from documents is offered to a reviewer who
   may read every document cited. An answer that used a tool holds data another system returned for that
   caller, which the platform cannot reconstruct for a second person; it is offered only to holders of a
   sensitive permission the pack declares for reviewing, and to nobody when the pack declares none.
   Earlier turns of the conversation are held to the same test.
5. **Failure modes belong to the pack** and are expected to change; a verdict records the version.
6. **A judge is a manifest (`Evaluator`) for one failure of one capability**, validated against the
   expert's labels on a held-out split by true-positive and true-negative rate, per prompt version and
   provider model, in each environment. A judge that is not validated is report-only: no gate, no
   dashboard, no queueing. The one exception is the knowledge judge that removes unsupported statements
   inline: it acts regardless, because it can only remove, and is measured on the profile it runs on. It
   is not run a second time on live traffic, and its gate in a suite counts only while it is valid.
7. **Live checks are of three kinds**: the pipeline's deterministic checks on everything; validated judges
   on a sample, inside the platform, within a daily budget, for a tenant that chose them; the expert's
   sample as the reference. Requests carrying both a verdict and a judge's result measure the judge in
   production.
8. **Gates are of three kinds.** Invariants are exact. Shares are reported with their interval, and a gate
   may require a minimum number of cases. A comparison with the baseline is made case by case, with an
   exact sign test in `live` mode and zero tolerance in `mock` mode; a case removed since the baseline
   counts as a failure. `--max-regression` is removed. Every run stores a row per case and trial.
9. **Quality has an objective.** The quality figure — the share of randomly sampled answers the expert
   passed, over four weeks, with its interval — is compared with an objective the pack declares. Missing it
   restricts releases for that capability to fixes; people apply that rule, not the platform.
10. **Content may be captured by reference.** `AEP_CONTENT_CAPTURE` and the tenant's `content_capture` gain
    `reference`: each model call's exchange, redacted, in the platform's object store under the tenant's
    prefix, for at most 30 days, read only through the request record by a holder of a sensitive
    permission, with an audit event per read. `full` — content on spans — stays confined to `dev` and
    `test`.
11. **A model profile records its pinned provider model and retirement date.** A daily check alerts ahead of
    retirement and when another model was served. Judges run on a profile of their own.
12. **Implicit signals are counted**: a clarification never answered, a question asked again, a write
    declined, rejected or modified.
13. **An alert has a receiver before it has a threshold**, and nothing about answer quality pages anyone.
14. **One report assembles the evidence** — what was live, on what evaluation, what the judges are worth,
    what the experts found, whether the loop ran — without content.

## Alternatives

| Option | Why not |
|---|---|
| The outside store as the system of record for review and scores | Several tenants' production content in a store that, without a licence, lacks at least one of per-project access, expiry and a log of its readers. Workable with a licence and one instance per tenant, and a fair choice for a single-tenant deployment |
| One of the three stores as a hard dependency | All three are in motion — a changed data model, experimental features, gated features — and the platform needs none of them to run |
| Content on spans in production | A second copy, outside the platform's access rules |
| No content in production at all | The position before. It forbids the method's first rule — read real cases — to the people who must fix the prompts |
| Judges without validation | The number means nothing until it has been compared with a person |
| A blended quality score | Hides independent failures; nobody can act on it |
| Ratings as the measure of quality | Sparse and self-selected |
| Larger suites before launch | Nobody has real cases before launch; invented ones are the generic cases the sources warn against |
| Gating on the interval's lower bound | A perfect run of thirty cases has a lower bound of 89 % |
| MLflow's evaluation interface in place of the runner | Same shape, maintained by others; none of these was found in it: cases run as a user under policy, a model-free mode that audits the answer key, a threshold with a case-by-case comparison |
| A central quality team that labels for every use case | The developer acting as expert, at scale |
| Automatic rollback when the figure drops | The figure moves weekly, on about a hundred answers |

## Consequences

- Each use case needs a named owner and one or two experts with about an hour a week per capability. A
  pack without them validates with a warning and has no way to know whether it works.
- Two new permissions, both sensitive: `platform.quality.review` and `platform.requests.inspect`.
- Two migrations (`0013_quality.py`, `0014_evaluators.py`), a manifest kind, five validation rules
  (C14, C15, K15–K17), three worker jobs, a tenth dashboard, sixteen runbooks, security scenarios S81–S85
  and end-to-end scenario T25.
- Work packages WP-7.9 and WP-7.10; changes to WP-0.1, WP-0.3, WP-1.1, WP-1.2, WP-1.3, WP-1.5, WP-2.1,
  WP-2.2, WP-3.1 to WP-3.3, WP-4.4, WP-6.2, WP-6.6, WP-7.1 to WP-7.5, WP-8.1, WP-8.2, WP-9.3, WP-9.4, WP-9.6, WP-9.7
  and WP-10.3.
- The existing suites keep their thresholds; what changes is how a result is read and compared.
- A model change now includes re-validating the judges on it.

## Security implications

Reviewing answers is a disclosure, so it is opt-in, behind a sensitive permission, without identity and
without a second copy. For documents it is never wider than what the reviewer could have read. For data a
tool returned it can be wider, and only under a second sensitive permission that the pack declares and the
tenant grants for exactly that. Captured content is the other place a person may see more than their own
data permissions would give: it is bounded by a tenant's
security setting, redaction, a retention of days, a two-person grant and an audit event per read, and an
operator has only the support procedure. A judge reads content inside the platform and sends it only to a
model profile under the classification rule that already governs every call.

## Revisit when

- Volume makes a weekly expert sample too small a share: let a validated judge's corrected rate carry the
  objective.
- A single console for owners and operators is designed. Done: [ADR-026](./ADR-026-one-console.md).
- Two versions of a prompt or profile need to serve at once.
- The GenAI conventions reach stable status.
- A store's open-source edition gains tenant separation, retention and read audit — then review there
  becomes a real option.
