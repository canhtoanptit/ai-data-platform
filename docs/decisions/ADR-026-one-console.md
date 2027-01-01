# ADR-026 — One console, the platform's own, over its public interface

**Status:** Accepted · 2026-12-25 · amends [ADR-025](./ADR-025-quality-operating-model.md) · closes the
"revisit when a console exists" notes of [ADR-018](./ADR-018-understanding.md),
[ADR-019](./ADR-019-semantic-query-service.md) and ADR-025

Review behind it: [deep dive 09](../deep-dives/09-one-console.md).

## Context

Eight reviews designed what the platform does and named, each time, a person who must do something: an
approver, an expert who reviews, a second administrator, a use case's owner, an auditor, a release
reviewer. A count of those people and their tasks against the design found:

1. **The platform's own screens were specified inside one use case.** The assistant, approvals, review of
   answers and guard findings were pages of the collections portal. A second use case would rebuild them.
2. **Four of eight kinds of person had no screen** — the tenant's administrators, the auditor, the use
   case's owner, the operator who reviews a release — and a change waiting for a second person lapsed
   after three days without anyone being told.
3. **Decisions were made on a command line**, which runs with the deployment's credentials and records a
   typed name: approving a changed baseline, exporting reviewed answers, producing an auditor's evidence.
4. **The consoles of the subsystems are not a substitute.** In what was read, none is documented as ready
   to be given to a tenant's own people in its free edition. Three could be configured towards it, each
   with its own copy of who may see what, in a tool that knows nothing of the platform's rules.
5. **The specified application held sign-in tokens in the browser.** RFC 10017 (August 2026, Best Current
   Practice) calls that "not recommended for business applications, sensitive applications, and
   applications that handle personal data", and a backend for the front end "strongly recommended" for
   them.
6. **Nothing was decided about the page:** what it may load, framing, session lifetime, signing out. The
   disclosed leaks from assistants read in the review went through rendered links and images; in three of
   them the content security policy allowed a vendor's own domain or proxy and was bypassed.
7. **Which calls need a recent sign-in was stated two ways.**
8. **Only approvals produced a notification.**
9. **A reviewer of answers was shown the judge's result and the user's rating before judging**, although
   the quality figure and the judge's validation are computed from the reviewer's verdicts.
10. **The use case's owner could not read the figure they are accountable for.**

## Decision

1. **One console, the platform's own**: a first-party web application (`console/`, service `aep-console`)
   for every person's work around the assistant — asking, confirming, approving, reviewing, owning a use
   case, administering a tenant, auditing, releasing, operating. It is organised by work: its first page
   is what waits for the person signed in.
2. **It adds no authority.** It is a channel under 02 §5.10. Every page is a view of public endpoints
   called with the person's own token. Its server does not import the platform's code and holds no
   database or service credential. Nothing is console-only.
3. **What a person decides is an endpoint under their own sign-in; what a machine does is a command.**
   Baseline approval, a reviewer's export, the evidence and other reports, the lists a reviewer or an
   operator needs, and a search for a request are endpoints. The commands remain as callers of the same
   functions. Two signed-in people sign off a changed baseline: the one who approves it is not the one who
   approves the release (the release's transition refuses a reviewer who approved a baseline it must name,
   `baseline.self_approval`), and neither is the release's submitter.
4. **Other consoles are linked, never embedded.** Keycloak's, Grafana, Temporal, LiteLLM and the
   engineering workbench stay the operator's tools; a file of the deployment says which links exist and
   which permission each needs. The console frames nothing and refuses to be framed.
5. **Tokens stay on the server.** The console's server is a confidential client of the identity provider
   and keeps the tokens, encrypted, in a session store of its own — a Valkey instance that is not the platform's, so a taken-over console cannot read or poison the platform's caches. `Referrer-Policy` is `same-origin`, so that a same-origin `POST` still carries its `Origin`. The browser holds a `__Host-` cookie that script
   cannot read, `SameSite=Strict`; every changing call also needs a per-session value in a header and the
   console's own `Origin`. Sessions end after 30 minutes of a person's inactivity (a call a timer makes does not extend them) and 8 hours at most, and when the identity
   provider says so.
6. **A recent sign-in is asked for before the form**, and the calls that need one are a single table in
   02 §6: every administrative change, a held change's decision, an unknown outcome's settlement, a
   screening decision, a release's transition, a baseline's approval, and reading what a model was shown.
   The two exports are not on the list: the same data can be paged through the lists, so a rule on the
   export alone would be for show; each export is one audit event. A reviewer's verdict does not need one.
7. **Text the platform did not write is rendered one way**: Markdown without raw HTML or images for the
   three fields that may hold formatting, plain text for everything else, links that open only on a click
   with the host shown — under a content security policy that allows the console's own origin and nothing
   else, with Trusted Types.
8. **People are told, and decide in the console.** Three kinds of notice are added — a change waiting, a
   source with documents held, a daily count of answers to review — and an alert for a release that has
   waited two days. A notice carries a title, a count and a link. Nothing is decided from a message.
9. **A reviewer judges first** (amends ADR-025). Until a reviewer's verdict on an item is final, the
   interface withholds why the item was chosen, the user's rating, the implicit signals and the judges'
   results. A verdict is final after 24 hours, when the item has all the verdicts it needs, or when the
   reviewer asks to see them, which they may do only once they have a verdict and which ends their chance
   to change it. The response to the verdict call does not carry them. The order of the list mixes the
   strata, and items the system dismissed are not listed. Two limits are stated: the record shows what
   happened to the request, and a person who holds both `platform.quality.review` and
   `platform.requests.inspect` can read the signals in the inspector's record; the two should not be
   bound to the same people.
10. **The owner can read the figures.** Permission `platform.insights.read`, not sensitive, opens the
    quality summary, usage and three reports (approvals without its per-approver section, cost, guards) —
    figures, never content. The quality-evidence report needs `platform.audit.read`.
11. **Accessibility is a condition of release:** WCAG 2.2 level AA, tested on the finished pages.
12. **A use case adds no page.** Its capabilities appear in the console from their manifests. The
    undefined `ui/contributions.yaml` is removed from the pack layout. A use case's portal keeps what only
    the use case has, and the collections portal gives up its assistant, approvals, review and
    guard-findings pages.
13. **Live editing stays rejected.** ADR-018 and ADR-019 deferred letting curators edit examples, synonyms
    and verified queries "until a console exists". One exists; they remain a pack's content and travel by
    release.

## Alternatives considered

| Alternative | Why not |
|---|---|
| Keep the screens in each use case's portal | Rebuilt per use case; the safeguards inside them tested per use case or not at all |
| Give tenant staff the subsystems' own consoles | None is documented as ready for it in a free edition; where a mechanism exists it is a second copy of the access rules, kept in step by hand |
| Embed those consoles in one frame | Refusing framing is the baseline for a console (OWASP ASVS 3.4.6); by default two of three browser engines (Safari, Firefox) block or partition the third-party cookies an embedded application needs |
| A developer-portal framework (Backstage) as the shell | Describes itself as a framework for developer portals, and its adoption guide says a central team owns the deployment and treats it as a product; nothing read shows it fitting people who are not engineers; every page would still be written |
| Grafana as the shell | Reading views and basic roles in the free edition; a governed, signed-in decision was not found there |
| A low-code builder | Single sign-on or audit held for paid editions to varying degrees; its pages would act through a credential of their own |
| An administration framework | Lists and forms over records; these pages are tasks, and authority stays with the platform |
| Tokens in the browser, bound to a browser-held key | Stops a stolen token being used elsewhere, not a script in the page from using it there. Kept as hardening for clients with no server |
| Session endpoints inside the platform's service | The platform would accept cookies, and every endpoint would need cross-site defences |
| Approve from a chat message | A signed click proves that the chat service sent it; who the person is, and their recent sign-in, are outside it |
| Show a reviewer everything known about an item | The verdict would no longer be an independent measure of the judge it is compared with |
| Pages contributed by packs | As code: pack code in the page where permissions are granted. As declarations: no need found yet |

## Consequences

- A twelfth milestone, [M11](../implementation/M11-console.md), with eight work packages: seventy-two in
  all at the time of writing (seventy-five after ADR-027 and ADR-028). WP-11.1 to WP-11.5 are built before the collections portal (WP-9.6), which shrinks to the use
  case's own pages.
- A new application to build, run and keep accessible — and one fewer per use case.
- The interface grows by about twenty endpoints and a dry run for two administrative changes, all
  additive, all available to any client.
- One new permission (`platform.insights.read`), one development role (`usecase_owner`), seven policy
  actions, two audit events, three notification kinds, two jobs, seven metrics, two alerts, security
  scenarios S86–S90. No new table and no new migration: the notifications table is generalised in the
  migration that creates it, and one column, `revealed_at` on `runtime.answer_review_verdicts`, is added
  in the migration that creates that table. A second Valkey instance (`console-valkey`) is deployed.
- The review interface of ADR-025 changes shape for a reviewer whose verdict is not yet final: three fields are
  withheld, two list filters are gone, the list's order no longer shows the stratum, and the reveal is a
  call the reviewer makes (`?reveal=true`).
- `aep eval approve-baseline` remains, but an approval made with it is marked as such and a release
  reviewer sees the mark.
- The command line stops being the place where an auditor's or an expert's work is done.

## Security implications

The console concentrates sessions: taken over, its server yields what the people then signed in could
do, for as long as their sessions last. That is bounded by what it does not hold — no database
credential, no service credential, nothing the platform would not give those people — by idle and
absolute limits, by sign-out from the identity provider, by the lock that takes effect within 30
seconds, and by the recent sign-in that a decision needs. A script injected into a page could act while
the page is open and could not remove a token; the renderer, the policy and Trusted Types are what make
injection hard, and a counted violation is a ticket. Links to other consoles expose an address and
nothing else; each tool still applies its own sign-in. Withholding the signals from a reviewer discloses
less than before. The owner's permission opens no content.

## Revisit when

- A second use case needs something on a screen that its manifests and a link cannot express.
- A chat channel can carry a signed-in decision together with its recent sign-in.
- The identity provider's method of sign-in, and not only its age, should be required for a decision.
- The team that maintains the console has no front-end skills: render the same pages on the server.
- A subsystem's free edition gains tenant-scoped access that can be driven from the platform's own
  bindings — then a link could become something closer.
