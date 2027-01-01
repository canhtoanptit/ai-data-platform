# aep — the agentic enterprise platform

The domain-agnostic runtime: it takes a request, decides what to do, runs governed capabilities and answers.
The design is in [`docs/platform`](../docs/platform), the decisions in [`docs/decisions`](../docs/decisions) and
the build plan in [`docs/implementation`](../docs/implementation). Read ADR-014 first: the package is `aep`,
and nothing in this project may be called `platform`.

`aep/` is its own [uv](https://docs.astral.sh/uv/) project with its own lock file, like `api/`. It is not part of
the root project and does not import `api/`.

## Run

```bash
cd aep
uv sync                                          # Python 3.12, from .python-version
uv run aep version
AEP_ENV=dev uv run uvicorn aep.api.main:app --port 8100 --reload --no-access-log
curl localhost:8100/v1/health/live               # {"status":"ok"}
```

From the repository root: `make aep-dev` runs the API with reload.

`AEP_ENV` has no default: every host command that runs the platform names it (`AEP_ENV=dev uv run aep …`),
and a process started without it refuses to start — only `aep version` works without. The Makefile's targets
set it. Configuration is environment variables with the prefix `AEP_`; every one is listed, with its default, in
`docs/platform/02-contracts.md` §19 and in `src/aep/common/settings.py`. The defaults work against the local
Compose stack. Outside `dev` and `test` the service refuses to start with a setting that is only acceptable for
local work.

## Test

```bash
make aep-lint     # ruff check, ruff format --check, mypy --strict, lint-imports
make aep-test     # unit tests with coverage (needs no services)
```

Tests carry one marker: `unit` (no I/O, no network, no database), `integration` (needs Postgres, OPA or
Valkey), `security` or `e2e`. A test that needs a service skips, saying why, when the service is unreachable.
Coverage of `src/aep` must stay at 85 % or more.

## Layout

```
src/aep/        the package; one directory per module of docs/platform/05-runtime-design.md §1
tests/          unit/, then integration/, security/ and e2e/ as work packages add them; support/ is shared
.importlinter   the layering, enforced in CI
Dockerfile      two stages, non-root
```

Domain packs live outside this project, in `../domain_packs`; `aep` never imports one.
