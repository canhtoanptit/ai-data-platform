"""T13: one tenant cannot learn that another tenant's request or conversation exists (04 §5, 05 §2.2).

`dave` belongs to `globex`; `alice`, to `acme`, has made a request and has a conversation. Every `GET` that
takes one of alice's ids, made as dave, answers `404` with a body identical — apart from the ids of the call
itself — to the answer for an id nobody has: the same status, the same body, the same headers. The same
holds for another person *within* a tenant, and for the writes that name an id.
"""

from typing import Any

import httpx
import pytest

from aep.common.ids import IdPrefix, new_id
from tests.conftest import TokenHeaders
from tests.support.db import admin_conn

pytestmark = pytest.mark.security

CALL_IDS = {"request_id", "trace_id"}


def comparable(response: httpx.Response) -> tuple[int, dict[str, Any], dict[str, str]]:
    body: dict[str, Any] = response.json()
    headers = {
        k: v for k, v in response.headers.items() if k not in {"x-request-id", "content-length", "date"}
    }
    return response.status_code, {k: v for k, v in body.items() if k not in CALL_IDS}, headers


async def alices_ids(client: httpx.AsyncClient, token_headers: TokenHeaders) -> tuple[str, str]:
    made = await client.post(
        "/v1/requests", json={"input": {"text": "private question"}}, headers=token_headers("alice")
    )
    assert made.status_code == 200
    return made.json()["request_id"], made.json()["conversation_id"]


def reads(request_id: str, conversation_id: str) -> list[tuple[str, str]]:
    return [
        ("request", f"/v1/requests/{request_id}"),
        ("conversation", f"/v1/conversations/{conversation_id}"),
        ("messages", f"/v1/conversations/{conversation_id}/messages"),
    ]


@pytest.mark.parametrize("stranger", ["dave", "bob"])  # another tenant, and another person of the same one
async def test_every_get_on_alices_ids_is_a_404_like_any_other_id(
    client: httpx.AsyncClient, token_headers: TokenHeaders, stranger: str
) -> None:
    request_id, conversation_id = await alices_ids(client, token_headers)
    random_request, random_conversation = new_id(IdPrefix.REQUEST), new_id(IdPrefix.CONVERSATION)
    own = await client.get(f"/v1/requests/{request_id}", headers=token_headers("alice"))
    assert own.status_code == 200  # the ids are real
    for (kind, real), (_, absent) in zip(
        reads(request_id, conversation_id), reads(random_request, random_conversation), strict=True
    ):
        theirs = await client.get(real, headers=token_headers(stranger))
        nobodys = await client.get(absent, headers=token_headers(stranger))
        assert theirs.status_code == 404, kind
        assert theirs.json()["code"] == "resource.not_found"
        assert comparable(theirs) == comparable(nobodys), kind
        assert "private question" not in theirs.text and conversation_id not in theirs.text.replace(
            theirs.json()["request_id"], ""
        )


async def test_a_stranger_cannot_write_to_alices_conversation(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    request_id, conversation_id = await alices_ids(client, token_headers)
    for stranger in ("dave", "bob"):
        deleted = await client.delete(f"/v1/conversations/{conversation_id}", headers=token_headers(stranger))
        assert deleted.status_code == 404
        continued = await client.post(
            "/v1/requests",
            json={"input": {"text": "me too"}, "conversation_id": conversation_id},
            headers=token_headers(stranger),
        )
        assert continued.status_code == 404
        absent = await client.post(
            "/v1/requests",
            json={"input": {"text": "me too"}, "conversation_id": new_id(IdPrefix.CONVERSATION)},
            headers=token_headers(stranger),
        )
        assert comparable(continued) == comparable(absent)
    # Nothing moved: alice's conversation has her two messages and her request still reads.
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select count(*) from runtime.messages where conversation_id = %s", [conversation_id]
        )
        assert (await cursor.fetchone()) == (2,)
        cursor = await conn.execute("select count(*) from runtime.requests")
        assert (await cursor.fetchone()) == (1,)
    assert (await client.get(f"/v1/requests/{request_id}", headers=token_headers("alice"))).status_code == 200


async def test_lists_show_only_the_callers_own(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    _, conversation_id = await alices_ids(client, token_headers)
    for stranger in ("dave", "bob"):
        listed = await client.get("/v1/conversations", headers=token_headers(stranger))
        assert listed.status_code == 200 and listed.json() == {"items": [], "next_cursor": None}
    mine = await client.get("/v1/conversations", headers=token_headers("alice"))
    assert [c["conversation_id"] for c in mine.json()["items"]] == [conversation_id]
