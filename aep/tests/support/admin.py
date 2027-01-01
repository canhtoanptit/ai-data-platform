"""Administration in a test (00-plan §4, WP-1.5): a fresh sign-in, a held change, a second person.

- `as_admin(client, user)`: the `Authorization` header of a token whose `auth_time` is the test clock's now —
  every administrative write needs a recent sign-in (04 §4.7).
- `held(response)`: the change id of a `202` — and a failure, saying what came back instead, for anything
  else, so a test that expected a change to wait cannot pass on one that was applied.
- `confirm(client, change_id, user)`: the second person's approval, which must succeed. A test that forgets
  the second person — that confirms as the requester — fails here instead of passing.
- `on_record(client, *users)`: a request by each, so that the platform has seen them (`runtime.subjects`):
  the last-administrator rule counts people on record, not bindings.

The tokens are minted on the clock of the application under test, read from the client's transport.
"""

from collections.abc import Sequence
from typing import Any

import httpx

from tests.support.tokens import TokenFactory, bearer


def _factory(client: httpx.AsyncClient) -> TokenFactory:
    transport = client._transport
    app = getattr(transport, "app", None)
    if app is None:  # pragma: no cover - every client of these tests is on the ASGI transport
        raise TypeError("as_admin needs a client on the application's ASGI transport")
    return TokenFactory(app.state.container.clock)


def as_admin(
    client: httpx.AsyncClient, user: str, org: str | Sequence[str] | None = None, **overrides: Any
) -> dict[str, str]:
    """A token for `user` signed in just now, on the application's own clock."""
    factory = _factory(client)
    now = int(factory.clock.now().timestamp())
    return bearer(factory.mint(user, org, **{"auth_time": now, **overrides}))


def held(response: httpx.Response) -> str:
    """The id of the change a `202` holds for a second person."""
    assert response.status_code == 202, (
        f"expected the change to be held: {response.status_code} {response.text}"
    )
    body = response.json()
    change_id = body["change_id"]
    assert isinstance(change_id, str) and change_id.startswith("chg_"), body
    assert body["summary"] and body["expires_at"], body
    return change_id


async def decide(
    client: httpx.AsyncClient,
    change_id: str,
    user: str,
    decision: str = "approve",
    *,
    tenant_id: str | None = None,
    comment: str = "checked against the request",
    headers: dict[str, str] | None = None,
    org: str | None = None,
) -> httpx.Response:
    """The decision endpoint, as `user` with a fresh sign-in (or with `headers`)."""
    params = {"tenant_id": tenant_id} if tenant_id else None
    return await client.post(
        f"/v1/admin/changes/{change_id}/decision",
        headers=headers or as_admin(client, user, org),
        params=params,
        json={"decision": decision, "comment": comment},
    )


async def confirm(
    client: httpx.AsyncClient,
    change_id: str,
    user: str,
    *,
    tenant_id: str | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """A second person's approval; anything but the change applied fails the test."""
    response = await decide(client, change_id, user, tenant_id=tenant_id, headers=headers)
    assert response.status_code == 200, (
        f"confirmation by {user} refused: {response.status_code} {response.text}"
    )
    body: dict[str, Any] = response.json()
    assert body["status"] == "applied", body
    return body


async def on_record(client: httpx.AsyncClient, *users: str | dict[str, str]) -> None:
    """A request by each user (a name, or the headers of a minted token), so the platform has seen them."""
    for user in users:
        headers = as_admin(client, user) if isinstance(user, str) else user
        response = await client.get("/v1/me", headers=headers)
        assert response.status_code == 200, response.text
