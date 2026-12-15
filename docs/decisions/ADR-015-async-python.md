# ADR-015 — Asynchronous Python end to end

**Status:** Accepted · 2026-12-06

## Context

The existing `api/` is deliberately synchronous: it reads small aggregate tables and FastAPI's thread pool is
enough. The platform's workload is different — almost all waiting on the network (model gateway, policy
decisions, tools), with plan tasks that should run concurrently and streaming responses. The Temporal Python
SDK and LangGraph are both asyncio-native.

## Decision

The platform is **asynchronous throughout**: Python 3.12, FastAPI async handlers, SQLAlchemy 2 async with
`asyncpg`, `httpx.AsyncClient`, `openai.AsyncOpenAI`, `redis.asyncio` (against Valkey), structured concurrency
with `asyncio.TaskGroup`, deadlines with `asyncio.timeout`.

Rules that keep it correct:

- No blocking call on the event loop. Blocking libraries run through `asyncio.to_thread` (exposed to tools as
  `ctx.run_blocking`). A test fails if a request blocks the loop for more than 100 ms.
- No bare `asyncio.create_task` — tasks belong to a `TaskGroup` so failures and cancellation propagate.
- Alembic migrations use a synchronous driver (`psycopg`); they are not on the request path.
- Tests use `pytest-asyncio` in auto mode.
- The existing `api/` stays synchronous. The two services share no code, so there is no mixing.

## Alternatives

| Option | Why not |
|---|---|
| Synchronous with threads | Concurrent plan tasks and streaming become thread management; Temporal and LangGraph would need bridging |
| A different language for the runtime | Loses the ecosystem the specification selected and the existing team skills |
| Trio/AnyIO as the primary API | Good model, but the two key libraries are asyncio-first |

## Consequences

- Concurrency for independent plan tasks is a few lines and is cancellable.
- Async SQLAlchemy has sharper edges (no implicit lazy loading); repositories return fully loaded Pydantic
  models, never ORM objects, across module boundaries.
- Debugging stack traces is harder than in synchronous code; structured logs with correlation ids compensate.

## Security implications

Deadlines and cancellation are part of resource-exhaustion defence: every external call has a timeout and every
request has a budget, and cancelling a request actually stops its work.

## Revisit when

A dependency central to the platform is only available synchronously and cannot be isolated behind a thread boundary.
