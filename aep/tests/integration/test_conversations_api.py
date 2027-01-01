"""The five endpoints of 02 §5.5, and the context window of 05 §2.3."""

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest

from aep.common.ids import IdPrefix, new_id
from aep.common.routing_types import EntityOption, PendingClarification
from aep.memory.context_window import WINDOW_TOKEN_BUDGET, ContextWindow
from aep.memory.conversations import ConversationRepository
from aep.runtime.container import Container
from aep.storage.engine import Engines
from aep.storage.session import tenant_session
from tests.conftest import TokenHeaders
from tests.integration.test_requests_api import count, rows
from tests.support.context import make_ctx
from tests.support.db import admin_conn
from tests.support.determinism import FixedClock

pytestmark = pytest.mark.integration


async def create(client: httpx.AsyncClient, headers: dict[str, str], **body: Any) -> dict[str, Any]:
    response = await client.post("/v1/conversations", json=body, headers=headers)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    assert response.headers["Location"] == f"/v1/conversations/{created['conversation_id']}"
    return created


async def test_create_returns_the_conversation(
    client: httpx.AsyncClient, token_headers: TokenHeaders, clock: FixedClock
) -> None:
    plain = await create(client, token_headers("alice"))
    assert plain["title"] == "" and plain["channel"] == "api" and plain["status"] == "open"
    assert plain["pending_clarification"] is None
    assert plain["created_at"] == plain["updated_at"]
    named = await create(client, token_headers("alice"), title="  Weather questions  ", channel="console")
    assert named["title"] == "Weather questions" and named["channel"] == "console"
    [stored] = await rows("select tenant_id, subject_id from runtime.conversations where title <> ''")
    assert stored["tenant_id"] == "acme"
    for body in ({"channel": "sms"}, {"title": "x" * 201}, {"unknown": 1}, {"title": 5}):
        response = await client.post("/v1/conversations", json=body, headers=token_headers("alice"))
        assert response.status_code == 422, body
    assert await count("runtime.conversations") == 2


async def test_list_pages_most_recent_first(
    client: httpx.AsyncClient, token_headers: TokenHeaders, clock: FixedClock
) -> None:
    headers = token_headers("alice")
    made = []
    for n in range(5):
        made.append((await create(client, headers, title=f"c{n}"))["conversation_id"])
        clock.advance(seconds=1)
    await create(client, token_headers("bob"), title="bobs")
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        query = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        page = (await client.get("/v1/conversations", params=query, headers=headers)).json()
        pages += 1
        assert len(page["items"]) <= 2
        seen += [c["conversation_id"] for c in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert pages == 3 and seen == list(reversed(made))  # newest first, none missing, none repeated
    for bad in ("garbage", "e30", "WyJub3QtYS1kYXRlIiwgIngiXQ"):
        response = await client.get("/v1/conversations", params={"cursor": bad}, headers=headers)
        assert response.status_code == 422, bad
    for limit in (0, 101, "x"):
        assert (
            await client.get("/v1/conversations", params={"limit": limit}, headers=headers)
        ).status_code == 422


async def test_get_returns_metadata_and_the_pending_clarification(
    client: httpx.AsyncClient, token_headers: TokenHeaders, container: Container, clock: FixedClock
) -> None:
    created = await create(client, token_headers("alice"))
    path = f"/v1/conversations/{created['conversation_id']}"
    pending = PendingClarification(
        request_id=new_id(IdPrefix.REQUEST),
        intent="weather.current_conditions",
        capability="weather.current.read",
        missing=["location"],
        options={"location": [EntityOption(value="hanoi", label="Hanoi")]},
        asked_at=clock.now(),
        expires_at=clock.now() + timedelta(minutes=10),
    )
    async with tenant_session(container.engines, "acme") as conn:
        await ConversationRepository().set_pending_clarification(
            conn, "acme", created["conversation_id"], pending
        )
    shown = (await client.get(path, headers=token_headers("alice"))).json()
    assert shown["pending_clarification"]["missing"] == ["location"]
    assert shown["pending_clarification"]["options"]["location"] == [{"value": "hanoi", "label": "Hanoi"}]
    async with tenant_session(container.engines, "acme") as conn:
        await ConversationRepository().clear_pending_clarification(conn, "acme", created["conversation_id"])
    assert (await client.get(path, headers=token_headers("alice"))).json()["pending_clarification"] is None
    # What this version cannot read is not a reason to refuse the conversation.
    async with admin_conn() as conn:
        await conn.execute(
            "update runtime.conversations set pending_clarification = %s::jsonb", [json.dumps({"unknown": 1})]
        )
    assert (await client.get(path, headers=token_headers("alice"))).json()["pending_clarification"] is None


async def test_messages_are_oldest_first_and_page(
    client: httpx.AsyncClient, token_headers: TokenHeaders, clock: FixedClock
) -> None:
    headers = token_headers("alice")
    first = (await client.post("/v1/requests", json={"input": {"text": "one"}}, headers=headers)).json()
    conversation_id = first["conversation_id"]
    for text in ("two", "three"):
        clock.advance(seconds=1)
        await client.post(
            "/v1/requests",
            json={"input": {"text": text}, "conversation_id": conversation_id},
            headers=headers,
        )
    path = f"/v1/conversations/{conversation_id}/messages"
    everything = (await client.get(path, headers=headers)).json()
    assert [m["role"] for m in everything["items"]] == ["user", "assistant"] * 3
    assert [m["content"] for m in everything["items"] if m["role"] == "user"] == ["one", "two", "three"]
    assert everything["next_cursor"] is None
    assert set(everything["items"][0]) == {
        "message_id",
        "request_id",
        "role",
        "content",
        "interpretation",
        "created_at",
    }
    collected: list[str] = []
    cursor = None
    while True:
        page = (
            await client.get(
                path, params={"limit": 4, **({"cursor": cursor} if cursor else {})}, headers=headers
            )
        ).json()
        collected += [m["message_id"] for m in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert collected == [m["message_id"] for m in everything["items"]]


async def test_a_machine_has_no_conversations(client: httpx.AsyncClient, tokens: Any) -> None:
    from tests.support.tokens import bearer

    headers = bearer(tokens.mint_service("kb-sync-acme"))
    assert (await client.post("/v1/conversations", json={}, headers=headers)).status_code == 422
    assert (await client.get("/v1/conversations", headers=headers)).json()["items"] == []


# --- the context window (05 §2.3) ---------------------------------------------------------------------------


async def seed_conversation(
    engines: Engines,
    clock: FixedClock,
    messages: list[tuple[str, str, dict[str, Any]]],
    *,
    subject: str = "094a665b-68f5-4654-aec7-d3cffbb77d5e",
) -> str:
    repo = ConversationRepository()
    conversation_id = new_id(IdPrefix.CONVERSATION)
    async with tenant_session(engines, "acme") as conn:
        await repo.create(
            conn,
            conversation_id=conversation_id,
            tenant_id="acme",
            subject_id=subject,
            channel="api",
            title="",
            now=clock.now(),
            expires_at=clock.now() + timedelta(days=30),
        )
        for role, content, meta in messages:
            clock.advance(seconds=1)
            await repo.append_message(
                conn,
                message_id=new_id(IdPrefix.MESSAGE),
                conversation_id=conversation_id,
                tenant_id="acme",
                request_id=None,
                role="user" if role == "user" else "assistant",
                content=content,
                content_meta=meta,
                created_at=clock.now(),
            )
    return conversation_id


async def test_the_window_holds_the_newest_messages_that_fit(engines: Engines, clock: FixedClock) -> None:
    # 30 messages of 400 characters: 100 tokens each by the estimate, so a window of 2 000 fits twenty.
    turns = [("user" if n % 2 == 0 else "assistant", f"{n:02d} " + "x" * 397, {}) for n in range(30)]
    conversation_id = await seed_conversation(engines, clock, turns)
    window = await ContextWindow(engines, clock).load(conversation_id, make_ctx("alice"))
    assert WINDOW_TOKEN_BUDGET == 2000
    assert [m.content[:2] for m in window.messages] == [f"{n:02d}" for n in range(10, 30)]  # oldest first
    assert [m.role for m in window.messages][:2] == ["user", "assistant"]
    assert window.summary == "" and window.pending_clarification is None and window.offered == []
    assert not window.taint.untrusted_content and window.taint.sources == []
    # A message too large for what is left ends the window; a smaller older one is not taken past it.
    big = await seed_conversation(
        engines, clock, [("user", "old", {}), ("user", "y" * 9000, {}), ("user", "new", {})]
    )
    assert [
        m.content for m in (await ContextWindow(engines, clock).load(big, make_ctx("alice"))).messages
    ] == ["new"]


async def test_the_window_carries_summary_pending_clarification_and_offered_parts(
    engines: Engines, clock: FixedClock
) -> None:
    conversation_id = await seed_conversation(
        engines,
        clock,
        [
            ("user", "Check the weather and then book a room", {}),
            (
                "assistant",
                "Here is the weather. I did not do the second part.",
                {"offered": ["  Book  A Room!  ", "Ünïcode Part"], "interpretation": "Searched for: weather"},
            ),
        ],
    )
    pending = PendingClarification(
        request_id=new_id(IdPrefix.REQUEST),
        intent=None,
        capability=None,
        missing=["location"],
        asked_at=clock.now(),
        expires_at=clock.now() + timedelta(minutes=10),
    )
    async with tenant_session(engines, "acme") as conn:
        await ConversationRepository().set_pending_clarification(conn, "acme", conversation_id, pending)
    async with admin_conn() as conn:
        await conn.execute("update runtime.conversations set summary = 'Earlier: weather talk'")
    loader = ContextWindow(engines, clock)
    window = await loader.load(conversation_id, make_ctx("alice"))
    assert window.summary == "Earlier: weather talk"
    assert window.pending_clarification is not None and window.pending_clarification.missing == ["location"]
    # Folded, as the classifier compares them; only the previous assistant turn's.
    assert window.offered == ["book a room!", "unicode part"]
    assert window.messages[-1].interpretation == "Searched for: weather"
    clock.advance(minutes=11)
    assert (await loader.load(conversation_id, make_ctx("alice"))).pending_clarification is None  # expired


async def test_the_window_carries_the_taint_of_what_it_returns(engines: Engines, clock: FixedClock) -> None:
    taint = {"untrusted_content": True, "sources": ["knowledge:handbook"], "contained": []}
    conversation_id = await seed_conversation(
        engines,
        clock,
        [("user", "what does the handbook say", {}), ("assistant", "It says X.", {"taint": taint})],
    )
    window = await ContextWindow(engines, clock).load(conversation_id, make_ctx("alice"))
    assert window.taint.untrusted_content and window.taint.sources == [f"conversation:{conversation_id}"]
    assert [m.tainted for m in window.messages] == [False, True]  # the user's own words are never marked
    # A taint written by another version is read as set: failing toward marking.
    odd = await seed_conversation(engines, clock, [("assistant", "It says Y.", {"taint": {"surprise": 1}})])
    assert (await ContextWindow(engines, clock).load(odd, make_ctx("alice"))).taint.untrusted_content
    # The summary's taint counts once the summary absorbs a tainted turn.
    clean = await seed_conversation(engines, clock, [("user", "hi", {})])
    async with admin_conn() as conn:
        await conn.execute(
            "update runtime.conversations set summary = 's', summary_taint = %s::jsonb"
            " where conversation_id = %s",
            [json.dumps(taint), clean],
        )
    assert (await ContextWindow(engines, clock).load(clean, make_ctx("alice"))).taint.untrusted_content


async def test_another_persons_conversation_has_no_window(engines: Engines, clock: FixedClock) -> None:
    conversation_id = await seed_conversation(engines, clock, [("user", "private", {})])
    empty = await ContextWindow(engines, clock).load(conversation_id, make_ctx("bob"))
    assert empty.messages == [] and empty.summary == ""
    missing = await ContextWindow(engines, clock).load(new_id(IdPrefix.CONVERSATION), make_ctx("alice"))
    assert missing == empty
