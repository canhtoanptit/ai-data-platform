# Two-stage build, same pattern as api/Dockerfile. The builder resolves the locked
# dependencies into a venv; the final image copies only that venv, so uv, pip and
# build caches never ship. Result is python:3.12-slim plus the venv.

# --- stage 1: build the virtualenv -------------------------------------------
FROM python:3.12-slim AS builder

# Pinned like the uv in CI (.github/workflows/aep.yml). Compile bytecode at build
# time so the first request does not pay for it; copy rather than link, because
# the venv is moved into another stage.
COPY --from=ghcr.io/astral-sh/uv:0.12.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /build
# Dependencies first, so editing source does not invalidate this layer.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
# Then the package itself, installed as a wheel (not editable): `aep` lands in
# site-packages exactly as it does for the entry points.
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# --- stage 2: runtime --------------------------------------------------------
FROM python:3.12-slim

# PYTHONPATH: a pack's Python is found through the path, never installed (08 §2; the Python adapter imports
# it by name). Compose mounts the packs read-only at /srv/domain_packs, hence no bytecode is written there.
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/srv/domain_packs

COPY --from=builder /opt/venv /opt/venv
# The OPA command line: the pack validator's rule SF9 runs `opa parse` and `opa test` on a pack's policy file
# (WP-3.1). The static binary of the image the stack runs, pinned by digest — a multi-architecture index, so
# the same line builds on arm64 and amd64.
COPY --from=openpolicyagent/opa:1.23.0-static@sha256:5eda3af02ff7b2c5f12bbf893a5bdebfde3adb8d6338e7fcf1f37d90b819e88d /opa /usr/local/bin/opa
# The migrations travel with the image that runs them: `aep-migrate` runs `alembic upgrade head` in /srv.
COPY alembic.ini /srv/alembic.ini
COPY migrations /srv/migrations

# Run unprivileged. WORKDIR is /srv, not /app, so the cwd can never shadow the
# installed `aep` package on sys.path.
RUN useradd --create-home --uid 1000 appuser
WORKDIR /srv
USER appuser

EXPOSE 8100

# urllib instead of curl: it is already in the stdlib, so the image stays lean.
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=5 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/v1/health/live').read()"]

# Bind 0.0.0.0, not localhost: a container-local bind is unreachable from the
# host even with a published port.
CMD ["uvicorn", "aep.api.main:app", "--host", "0.0.0.0", "--port", "8100", "--no-access-log"]
