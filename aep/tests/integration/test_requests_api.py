"""`POST /v1/requests` and `GET /v1/requests/{id}` end to end, on the null router (WP-2.1, 05 §2.2).

Every request is refused with `capability.not_found` — the truthful answer of a platform with no routing
yet — which is what lets the whole path (ingress, idempotency, rate limiting, persistence, audit) be tested
before there is anything to route to. Rows are read with the superuser connection, past row security.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from aep.api.main import create_app
from aep.auth.jwks import StaticJwksProvider
from aep.common.settings import Settings
from aep.observability import counters
from aep.runtime.container import Container, build_container
from tests.conftest import TokenHeaders
from tests.support.audit_rows import audit_rows
from tests.support.db import admin_conn
from tests.support.determinism import FixedClock
from tests.support.tokens import USERS, TokenFactory, bearer

pytestmark = pytest.mark.integration

TEXT = {"input": {"text": "hello"}}


async def rows(sql: str, *params: object) -> list[dict[str, Any]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(sql, list(params))
        names = [column.name for column in cursor.description or []]
        return [dict(zip(names, row, strict=True)) for row in await cursor.fetchall()]


async def count(table: str, where: str = "true", *params: object) -> int:
    [row] = await rows(f"select count(*) as n from {table} where {where}", *params)
    return int(row["n"])


async def post(
    client: httpx.AsyncClient, headers: dict[str, str], body: Any = TEXT, **extra: str
) -> httpx.Response:
    return await client.post("/v1/requests", json=body, headers={**headers, **extra})


async def test_post_creates_request_conversation_and_messages(
    client: httpx.AsyncClient, token_headers: TokenHeaders, clock: FixedClock, container: Container
) -> None:
    response = await post(client, token_headers("alice"))
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "refused"
    assert result["error"]["code"] == "capability.not_found"
    assert result["output"] is None
    assert result["routing"]["execution_mode"] == "refuse_or_escalate"
    assert result["routing"]["reason_codes"] == ["unknown_intent"]
    assert response.headers["X-Request-Id"] == result["request_id"]

    [request] = await rows("select * from runtime.requests")
    assert request["request_id"] == result["request_id"]
    assert (request["tenant_id"], request["status"], request["origin"]) == ("acme", "refused", "text")
    assert (request["channel"], request["locale"], request["timezone"]) == ("api", "en", "UTC")
    assert request["input_text"] == "hello" and request["confirm_requested"] is False
    assert request["initial_taint"]["untrusted_content"] is False  # a text request starts untainted
    # WP-3.1: the revision of the policy bundle the request was served under, no longer "bootstrap".
    assert request["policy_revision"] == await container.policy_revision.revision()
    assert request["routing"]["execution_mode"] == "refuse_or_escalate"
    assert request["error"]["code"] == "capability.not_found"
    assert request["run_deadline_at"] is not None and request["completed_at"] == clock.now()
    assert request["conversation_id"] == result["conversation_id"]

    [conversation] = await rows("select * from runtime.conversations")
    assert conversation["conversation_id"] == result["conversation_id"]
    assert (conversation["tenant_id"], conversation["channel"]) == ("acme", "api")
    # now + `retention.conversation_days` (30), at the clock's instant
    assert (conversation["expires_at"] - clock.now()).days == 30
    user, assistant = await rows("select * from runtime.messages order by created_at, message_id")
    assert (user["role"], user["content"], user["request_id"]) == ("user", "hello", result["request_id"])
    assert assistant["role"] == "assistant" and assistant["content"] == result["error"]["message"]
    assert assistant["content_meta"] == {"status": "refused"}
    assert user["token_count"] == 2 and assistant["token_count"] > 0


async def test_too_long_text_is_422(client: httpx.AsyncClient, token_headers: TokenHeaders) -> None:
    for text in ("a" * 4001, "a" * 4000 + "  b"):
        response = await post(client, token_headers("alice"), {"input": {"text": text}})
        assert response.status_code == 422
        assert response.json()["code"] == "request.invalid"
    assert await count("runtime.requests") == 0 and await count("runtime.conversations") == 0
    assert (await post(client, token_headers("alice"), {"input": {"text": "a" * 4000}})).status_code == 200


async def test_text_and_invoke_both_missing_is_422(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    for body in ({}, {"input": None, "invoke": None}, {"mode": "auto"}, {"input": {}}):
        response = await post(client, token_headers("alice"), body)
        assert response.status_code == 422, body
        assert response.json()["code"] == "request.invalid"
    # Both is no better than neither: one of them drives the request.
    both = {"input": {"text": "a"}, "invoke": {"capability_id": "x"}}
    assert (await post(client, token_headers("alice"), both)).status_code == 422
    assert await count("runtime.requests") == 0


async def test_nul_character_in_request_is_invalid(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    for body in (
        {"input": {"text": "a\u0000b"}},
        {"input": {"text": "ok"}, "client_context": {"k": "v\u0000"}},
        {"invoke": {"capability_id": "x", "arguments": {"q": ["a\u0000"]}}},
        {"input": {"text": "ok"}, "locale": "e\u0000"},
    ):
        response = await post(client, token_headers("alice"), body)
        assert response.status_code == 422, body
        assert response.json()["code"] == "request.invalid"
        assert "\\u0000" not in response.text and "\x00" not in response.text
    assert await count("runtime.requests") == 0


async def test_idempotent_repeat_returns_same_request(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    headers = token_headers("alice")
    first = await post(client, headers, **{"Idempotency-Key": "job-2026-12-06"})
    again = await post(client, headers, **{"Idempotency-Key": "job-2026-12-06"})
    assert first.status_code == again.status_code == 200
    assert again.json() == first.json()
    assert await count("runtime.requests") == 1
    assert await count("runtime.conversations") == 1 and await count("runtime.messages") == 2
    assert await count("audit.audit_events", "event_type = 'request.received'") == 1
    # The key belongs to the caller: another person's identical key is another request.
    other = await post(client, token_headers("bob"), **{"Idempotency-Key": "job-2026-12-06"})
    assert other.json()["request_id"] != first.json()["request_id"]
    assert await count("runtime.requests") == 2


async def test_idempotency_key_with_different_body_is_409(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    headers = token_headers("alice")
    assert (await post(client, headers, TEXT, **{"Idempotency-Key": "k1"})).status_code == 200
    changed = await post(client, headers, {"input": {"text": "hello again"}}, **{"Idempotency-Key": "k1"})
    assert changed.status_code == 409
    assert changed.json()["code"] == "conflict.idempotency_mismatch"
    # The same wording with another option is another body too.
    options = await post(client, headers, {**TEXT, "options": {"confirm": True}}, **{"Idempotency-Key": "k1"})
    assert options.status_code == 409
    assert await count("runtime.requests") == 1


async def test_a_malformed_idempotency_key_is_422(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    for key in ("k" * 129, "has space", "tab\there"):
        response = await post(client, token_headers("alice"), **{"Idempotency-Key": key})
        assert response.status_code == 422, key
    assert await count("runtime.requests") == 0


async def test_concurrent_identical_posts_create_one_request(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    headers = token_headers("alice")
    responses = await asyncio.gather(
        *(post(client, headers, **{"Idempotency-Key": "race"}) for _ in range(10))
    )
    # A loser that re-reads while the winner is still running is answered `202` with where to follow it
    # (02 §5.1: "the current result, 200 or 202"); every answer names the same request.
    assert {r.status_code for r in responses} <= {200, 202}
    assert len({r.json()["request_id"] for r in responses}) == 1
    final = await post(client, headers, **{"Idempotency-Key": "race"})
    assert final.status_code == 200 and final.json()["status"] == "refused"
    assert await count("runtime.requests") == 1
    # The nine that lost rolled back with the conversation they had begun.
    assert await count("runtime.conversations") == 1 and await count("runtime.messages") == 2
    assert await count("audit.audit_events", "event_type = 'request.received'") == 1


async def test_get_request_owner_only(client: httpx.AsyncClient, token_headers: TokenHeaders) -> None:
    created = (await post(client, token_headers("alice"))).json()
    path = f"/v1/requests/{created['request_id']}"
    own = await client.get(path, headers=token_headers("alice"))
    assert own.status_code == 200 and own.json() == created
    other = await client.get(path, headers=token_headers("bob"))  # the same tenant
    assert other.status_code == 404 and other.json()["code"] == "resource.not_found"
    elsewhere = await client.get(path, headers=token_headers("dave"))  # another tenant
    assert elsewhere.status_code == 404
    unknown = await client.get("/v1/requests/req_00000000000000000000000001", headers=token_headers("alice"))
    assert unknown.status_code == 404
    for response in (other, elsewhere):
        assert _without_ids(response.json()) == _without_ids(unknown.json())


def _without_ids(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in {"request_id", "trace_id"}}


async def test_foreign_conversation_id_is_404(client: httpx.AsyncClient, token_headers: TokenHeaders) -> None:
    """S04: a conversation id that is not the caller's."""
    mine = (await client.post("/v1/conversations", json={}, headers=token_headers("alice"))).json()
    body = {**TEXT, "conversation_id": mine["conversation_id"]}
    assert (await post(client, token_headers("alice"), body)).status_code == 200  # theirs: continued
    foreign = await post(client, token_headers("bob"), body)
    elsewhere = await post(client, token_headers("dave"), body)
    unknown = {**TEXT, "conversation_id": "conv_0000000000000000000000000Z"}
    random = await post(client, token_headers("bob"), unknown)
    for response in (foreign, elsewhere, random):
        assert response.status_code == 404
        assert response.json()["code"] == "resource.not_found"
    assert _without_ids(foreign.json()) == _without_ids(random.json())
    # Nothing of the refused calls was stored: only alice's one request, in her conversation.
    assert await count("runtime.requests") == 1
    assert await count("runtime.messages", "conversation_id = %s", mine["conversation_id"]) == 2


async def test_a_request_continues_its_conversation(
    client: httpx.AsyncClient, token_headers: TokenHeaders, clock: FixedClock
) -> None:
    first = (await post(client, token_headers("alice"))).json()
    started = clock.now()
    clock.advance(minutes=5)
    second = (
        await post(
            client,
            token_headers("alice"),
            {"input": {"text": "and again"}, "conversation_id": first["conversation_id"]},
        )
    ).json()
    assert second["conversation_id"] == first["conversation_id"]
    contents = [
        r["content"]
        for r in await rows("select content from runtime.messages order by created_at, message_id")
    ]
    assert contents[0] == "hello" and contents[2] == "and again" and len(contents) == 4
    [conversation] = await rows("select updated_at, expires_at from runtime.conversations")
    assert conversation["updated_at"] > started  # moved by the second message
    assert (conversation["expires_at"] - conversation["updated_at"]).days == 30


async def test_rate_limit_per_user(client: httpx.AsyncClient, token_headers: TokenHeaders) -> None:
    headers = token_headers("alice")
    for _ in range(30):
        assert (await post(client, headers)).status_code == 200
    limited = await post(client, headers)
    assert limited.status_code == 429  # the 31st request of the minute
    assert limited.json()["code"] == "rate_limit.exceeded"
    assert 1 <= int(limited.headers["Retry-After"]) <= 60
    assert limited.headers["X-Request-Id"]
    # Someone else in the tenant has a bucket of their own.
    assert (await post(client, token_headers("bob"))).status_code == 200
    # A refused request wrote nothing.
    assert await count("runtime.requests", "subject_id = %s", _subject("alice")) == 30


def _subject(user: str) -> str:
    return USERS[user].subject


async def test_the_bucket_refills_with_time(
    client: httpx.AsyncClient, token_headers: TokenHeaders, clock: FixedClock
) -> None:
    headers = token_headers("alice")
    for _ in range(30):
        await post(client, headers)
    assert (await post(client, headers)).status_code == 429
    clock.advance(seconds=1)  # 30 a minute is one every two seconds
    assert (await post(client, headers)).status_code == 429
    clock.advance(seconds=1)
    assert (await post(client, headers)).status_code == 200
    assert (await post(client, headers)).status_code == 429


async def test_the_tenant_has_a_bucket_too(
    container: Container, client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    tight = {"rate_limits": {"requests_per_minute_per_user": 30, "requests_per_minute_per_tenant": 3}}
    async with admin_conn() as conn:
        await conn.execute(
            "update control.tenants set settings = settings || %s::jsonb where tenant_id = 'acme'",
            [json.dumps(tight)],
        )
    container.tenants.invalidate("acme")
    try:
        users = ("alice", "bob", "frank", "carol")
        statuses = [(await post(client, token_headers(user))).status_code for user in users]
        assert statuses == [200, 200, 200, 429]
        # The refused request did not charge carol: her own bucket is whole, and the tenant's refills.
        assert (await post(client, token_headers("dave"))).status_code == 200  # globex has its own bucket
        buckets = await container.valkey.keys("aep:acme:ratelimit:user:*")
        assert len(buckets) == 4
        carol = await container.valkey.hget(f"aep:acme:ratelimit:user:{_subject('carol')}", "tokens")
        assert float(carol) == 30.0
    finally:
        async with admin_conn() as conn:
            await conn.execute(
                "update control.tenants set settings = settings - 'rate_limits' where tenant_id = 'acme'"
            )
        container.tenants.invalidate("acme")


@pytest.fixture
async def without_valkey(clean_db: Settings, clock: FixedClock) -> AsyncIterator[httpx.AsyncClient]:
    """The application with the limiter pointed at an address where nothing listens."""
    settings = clean_db.model_copy(update={"valkey_url": "redis://127.0.0.1:1/0"})
    container = build_container(settings, clock=clock, keys=StaticJwksProvider(TokenFactory.jwks()))
    app: FastAPI = create_app(container)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            yield http


async def test_rate_limiter_fails_open_without_valkey(
    without_valkey: httpx.AsyncClient, tokens: TokenFactory
) -> None:
    before = counters.value("aep_ratelimit_failopen_total")
    headers = bearer(tokens.mint("alice"))
    for _ in range(35):  # more than the per-user limit: nothing counts them
        assert (await post(without_valkey, headers)).status_code == 200
    assert counters.value("aep_ratelimit_failopen_total") == before + 35


async def stored_decisions(action: str) -> list[tuple[str, list[str]]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select subject_id, reasons from runtime.policy_decisions where action = %s order by created_at",
            [action],
        )
        return [(row[0], list(row[1])) for row in await cursor.fetchall()]


async def test_an_auditor_cannot_read_anothers_request_or_conversation(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    """`request.read` and `conversation.read` are the owner's and nobody else's (02 §12.3): an auditor reads
    another person's request as the inspector's record (§5.11). Each refusal is the `404` of an unknown id,
    and a stored decision says why."""
    me = (await client.get("/v1/me", headers=token_headers("carol"))).json()
    assert "platform.audit.read" in me["permissions"]
    created = (await post(client, token_headers("alice"))).json()
    conversation = f"/v1/conversations/{created['conversation_id']}"
    for path in (f"/v1/requests/{created['request_id']}", conversation, f"{conversation}/messages"):
        response = await client.get(path, headers=token_headers("carol"))
        assert response.status_code == 404 and response.json()["code"] == "resource.not_found", path
    carol = USERS["carol"].subject
    assert await stored_decisions("request.read") == [(carol, ["owner.mismatch"])]
    # The conversation and its messages are one resource and one refusal: the second is folded (02 §12.5).
    assert await stored_decisions("conversation.read") == [(carol, ["owner.mismatch"])]
    # The owner still reads both.
    assert (await client.get(conversation, headers=token_headers("alice"))).status_code == 200


async def test_a_tenant_admin_cannot_delete_anothers_conversation(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    """`conversation.delete` is the owner's only (02 §12.3), a tenant administrator's no more than anyone's:
    the engine is asked once, says `owner.mismatch`, and the answer is `404` with nothing deleted."""
    me = (await client.get("/v1/me", headers=token_headers("frank"))).json()
    assert "platform.tenant.admin" in me["permissions"]
    created = (await post(client, token_headers("alice"))).json()
    path = f"/v1/conversations/{created['conversation_id']}"
    refused = await client.delete(path, headers=token_headers("frank"))
    assert refused.status_code == 404 and refused.json()["code"] == "resource.not_found"
    assert await count("runtime.conversations") == 1 and await count("runtime.messages") == 2
    assert await stored_decisions("conversation.delete") == [(USERS["frank"].subject, ["owner.mismatch"])]
    unknown = await client.delete(
        "/v1/conversations/conv_00000000000000000000000001", headers=token_headers("frank")
    )
    assert unknown.status_code == 404
    assert len(await stored_decisions("conversation.delete")) == 1  # an unknown id: nothing to decide
    assert (await client.delete(path, headers=token_headers("alice"))).status_code == 204


async def test_delete_conversation_removes_messages_and_audits(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    created = (await post(client, token_headers("alice"))).json()
    conversation_id = created["conversation_id"]
    assert await count("runtime.messages") == 2
    assert (
        await client.delete(f"/v1/conversations/{conversation_id}", headers=token_headers("bob"))
    ).status_code == 404
    assert await count("runtime.messages") == 2  # not bob's to delete
    deleted = await client.delete(f"/v1/conversations/{conversation_id}", headers=token_headers("alice"))
    assert deleted.status_code == 204 and deleted.content == b""
    assert await count("runtime.messages") == 0 and await count("runtime.conversations") == 0
    # The record of the request stays, without the conversation it was in.
    [request] = await rows("select conversation_id from runtime.requests")
    assert request["conversation_id"] is None
    [event] = await audit_rows("acme", "conversation.deleted")
    assert event["details"] == {"messages": 2} and event["target"] == {
        "type": "conversation",
        "id": conversation_id,
    }
    assert event["subject_id"] == _subject("alice") and event["outcome"] == "success"
    assert "hello" not in json.dumps(event)
    again = await client.delete(f"/v1/conversations/{conversation_id}", headers=token_headers("alice"))
    assert again.status_code == 404
    assert len(await audit_rows("acme", "conversation.deleted")) == 1  # nothing was deleted, nothing audited


async def test_request_and_completion_are_audited(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    created = (await post(client, token_headers("alice"), {"input": {"text": "a secret question"}})).json()
    [received] = await audit_rows("acme", "request.received")
    [completed] = await audit_rows("acme", "request.completed")
    for event in (received, completed):
        assert event["request_id"] == created["request_id"] and event["subject_id"] == _subject("alice")
        assert event["target"] == {"type": "request", "id": created["request_id"]}
        assert [actor["type"] for actor in event["actor"]] == ["user", "platform"]
        assert "secret" not in json.dumps(event)  # identifiers and codes, never the message
    assert received["outcome"] == "success"
    assert received["details"] == {
        "channel": "api",
        "origin": "text",
        "input": "text",
        "conversation_id": created["conversation_id"],
    }
    assert completed["outcome"] == "denied"  # a refusal
    assert completed["details"]["status"] == "refused"
    assert completed["details"]["error_code"] == "capability.not_found"
    assert completed["details"]["execution_mode"] == "refuse_or_escalate"
    assert completed["details"]["reason_codes"] == ["unknown_intent"]
    assert received["seq"] < completed["seq"]


async def test_channel_values(client: httpx.AsyncClient, token_headers: TokenHeaders) -> None:
    accepted = ("portal", "console", "api", "teams", "slack", "mcp", "a2a", "eval")
    for channel in accepted:
        response = await post(client, token_headers("alice"), {**TEXT, "channel": channel})
        assert response.status_code == 200, channel
    stored = {r["channel"] for r in await rows("select channel from runtime.requests")}
    assert stored == set(accepted)
    for channel in ("sms", "Console", "", None):
        assert (await post(client, token_headers("alice"), {**TEXT, "channel": channel})).status_code == 422
    assert await count("runtime.requests") == 8
    [console] = await rows("select channel from runtime.conversations where channel = 'console'")
    assert console["channel"] == "console"


async def test_model_calls_has_the_content_capture_columns(db: Settings) -> None:
    columns = {
        r["column_name"]: r
        for r in await rows(
            "select column_name, data_type, is_nullable from information_schema.columns"
            " where table_schema = 'runtime' and table_name = 'model_calls'"
        )
    }
    assert columns["content_ref"]["data_type"] == "text" and columns["content_ref"]["is_nullable"] == "YES"
    assert columns["content_expires_at"]["data_type"] == "timestamp with time zone"
    assert columns["content_expires_at"]["is_nullable"] == "YES"
    async with admin_conn() as conn:
        await conn.execute(
            "insert into runtime.model_calls (model_call_id, tenant_id, purpose, profile, latency_ms, status)"
            " values ('mdl_01', 'acme', 'query', 'default', 12, 'ok')"
        )
    [row] = await rows("select content_ref, content_expires_at, purpose from runtime.model_calls")
    assert row == {"content_ref": None, "content_expires_at": None, "purpose": "query"}
    async with admin_conn() as conn:
        with pytest.raises(Exception, match="model_calls_purpose_check"):
            await conn.execute(
                "insert into runtime.model_calls"
                " (model_call_id, tenant_id, purpose, profile, latency_ms, status)"
                " values ('mdl_02', 'acme', 'chat', 'default', 1, 'ok')"
            )


async def test_a_structured_call_is_stored_without_text(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    body = {"invoke": {"capability_id": "weather.current.read", "arguments": {"location": "hanoi"}}}
    response = await post(client, token_headers("alice"), body)
    # No pack is installed in this test: the capability the call names is not there (WP-2.4: `404`), and the
    # request is stored, refused, before it is answered.
    assert response.status_code == 404 and response.json()["code"] == "capability.not_found"
    [request] = await rows("select origin, input_text, input_meta, status from runtime.requests")
    assert request["status"] == "refused"
    assert request["origin"] == "invoke" and request["input_text"] == ""
    assert request["input_meta"]["invoke"] == {
        "capability_id": "weather.current.read",
        "arguments": {"location": "hanoi"},
    }
    assert len(request["input_meta"]["payload_hash"]) == 64
    assert request["input_meta"]["options"] == {"route_only": False, "plan_only": False}
    [user, _assistant] = await rows("select * from runtime.messages order by created_at, message_id")
    assert user["content"] == "invoke: weather.current.read"
    assert user["content_meta"] == {
        "invoke": {"capability_id": "weather.current.read"}
    }  # never the arguments


async def test_a_proposal_cannot_be_started_until_the_store_exists(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    """`invoke.proposal_id` is accepted by the schema and answers 404 until WP-5.8 supplies the store."""
    response = await post(client, token_headers("alice"), {"invoke": {"proposal_id": "pa_01JE7T"}})
    assert response.status_code == 404 and response.json()["code"] == "resource.not_found"
    assert await count("runtime.requests") == 0 and await count("runtime.conversations") == 0


async def test_locale_timezone_and_options_are_resolved_and_stored(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    headers = token_headers("alice")
    body = {**TEXT, "timezone": "Asia/Ho_Chi_Minh", "options": {"confirm": True, "route_only": True}}
    await post(client, headers, body, **{"Accept-Language": "fr-CA;q=0.9, en;q=0.4"})
    await post(client, headers, {**TEXT, "timezone": "Mars/Base", "locale": "en-GB"})
    first, second = await rows("select * from runtime.requests order by created_at, request_id")
    stored = {r["locale"]: r for r in (first, second)}
    assert set(stored) == {"fr-CA", "en-GB"}
    assert stored["fr-CA"]["timezone"] == "Asia/Ho_Chi_Minh" and stored["fr-CA"]["confirm_requested"] is True
    assert stored["fr-CA"]["input_meta"]["options"] == {"route_only": True, "plan_only": False}
    assert stored["en-GB"]["timezone"] == "UTC"  # unknown zone: the tenant's default


async def test_a_machine_request_has_no_conversation(client: httpx.AsyncClient, tokens: TokenFactory) -> None:
    headers = bearer(tokens.mint_service("kb-sync-acme"))
    body = {"invoke": {"capability_id": "kb.sync.run", "arguments": {}}}
    response = await post(client, headers, body, **{"Idempotency-Key": "nightly-2026-12-06"})
    assert response.status_code == 404  # no pack is installed in this test: `kb.sync.run` is not there
    [request] = await rows("select origin, conversation_id, subject_id from runtime.requests")
    assert request["origin"] == "service" and request["conversation_id"] is None
    assert await count("runtime.conversations") == 0 and await count("runtime.messages") == 0
    # It cannot name a conversation, and a retried run finds the first request.
    named = await post(client, headers, {**body, "conversation_id": "conv_0000000000000000000000000Z"})
    assert named.status_code == 422 and named.json()["reason"] == "machine_conversation"
    again = await post(client, headers, body, **{"Idempotency-Key": "nightly-2026-12-06"})
    assert again.json()["request_id"] == response.json()["request_id"]


async def test_get_request_id_that_cannot_be_one_is_404(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    for request_id in ("x", "a" * 80, "req_%27;drop", "..%2Fme"):
        response = await client.get(f"/v1/requests/{request_id}", headers=token_headers("alice"))
        assert response.status_code == 404, request_id
        assert response.json()["code"] == "resource.not_found"


async def test_unauthenticated_post_is_401_and_writes_nothing(client: httpx.AsyncClient) -> None:
    response = await client.post("/v1/requests", json=TEXT)
    assert response.status_code == 401
    assert await count("runtime.requests") == 0


async def test_a_machine_sends_no_text(client: httpx.AsyncClient, tokens: TokenFactory) -> None:
    """05 §2.4: a machine's request is a structured call. Refused before anything is written."""
    headers = bearer(tokens.mint_service("kb-sync-acme"))
    for body in (TEXT, {**TEXT, "conversation_id": "conv_0000000000000000000000000Z"}):
        response = await post(client, headers, body, **{"Idempotency-Key": "k"})
        assert response.status_code == 422 and response.json()["code"] == "request.invalid"
        assert response.json()["reason"] == "machine_text"
    for body in (
        {"invoke": {"capability_id": "kb.sync.run"}, "conversation_id": "conv_0000000000000000000000000Z"},
    ):
        response = await post(client, headers, body)
        assert response.status_code == 422 and response.json()["reason"] == "machine_conversation"
    assert await count("runtime.requests") == 0 and await count("runtime.conversations") == 0


async def test_conversations_are_rate_limited_with_the_requests_buckets(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    headers = token_headers("alice")
    for n in range(30):
        created = await client.post("/v1/conversations", json={}, headers=headers)
        assert created.status_code == 201, n
    limited = await client.post("/v1/conversations", json={}, headers=headers)
    assert limited.status_code == 429 and limited.json()["code"] == "rate_limit.exceeded"
    assert 1 <= int(limited.headers["Retry-After"]) <= 60
    # The same two buckets: a request is refused too, and reads and deletes are not limited here.
    assert (await post(client, headers)).status_code == 429
    assert (await client.get("/v1/conversations", headers=headers)).status_code == 200
    assert await count("runtime.conversations") == 30
