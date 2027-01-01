"""Conversations (02 §5.5): create, list, read, read the messages of, and delete — all the caller's own.

A conversation that is not the caller's, is in another tenant or does not exist is one answer, `404` (05
§2.2, 02 §5.5). Reading one or its messages is `conversation.read`, deleting one `conversation.delete` (02
§12.3) — both the owner's and nobody else's, an auditor included: another person's request is read as the
inspector's record (§5.11). The owner's row is looked for first, then the tenant's row of that id. An id
that names nothing in the tenant is `404` with no decision — nothing to decide, nothing recorded (02 §12.5);
a conversation that is someone else's is one recorded decision (`owner.mismatch`) and the same `404`. The
messages are read, and a conversation deleted, only after an `allow`. A list is paged by an opaque cursor:
the position of the last item shown, which names nothing a caller could not already see.
"""

import base64
import binascii
import json
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from pydantic import StringConstraints

from aep.api.body import StrictBody, StrictJsonRoute
from aep.api.deps import ContainerDep, CtxDep
from aep.api.ratelimit import enforce_rate_limit
from aep.common.errors import PlatformError
from aep.common.ids import is_id
from aep.common.routing_types import PendingClarification
from aep.common.types import Channel, ContractModel, RequestContext
from aep.memory.conversations import Conversation, StoredMessage
from aep.policies.resources import owned_resource
from aep.runtime.container import Container

router = APIRouter(prefix="/v1/conversations", tags=["conversations"], route_class=StrictJsonRoute)

TrimmedTitle = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


class CreateConversation(StrictBody):
    title: TrimmedTitle = ""
    channel: Channel = "api"


class ConversationView(ContractModel):
    conversation_id: str
    channel: str
    title: str
    status: str
    pending_clarification: PendingClarification | None
    created_at: datetime
    updated_at: datetime
    expires_at: datetime


class MessageView(ContractModel):
    message_id: str
    request_id: str | None
    role: str
    content: str
    interpretation: str | None
    created_at: datetime


class ConversationPage(ContractModel):
    items: list[ConversationView]
    next_cursor: str | None


class MessagePage(ContractModel):
    items: list[MessageView]
    next_cursor: str | None


def _view(conversation: Conversation) -> ConversationView:
    return ConversationView(
        conversation_id=conversation.conversation_id,
        channel=conversation.channel,
        title=conversation.title,
        status=conversation.status,
        pending_clarification=conversation.pending_clarification,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        expires_at=conversation.expires_at,
    )


def _message_view(message: StoredMessage) -> MessageView:
    interpretation = message.content_meta.get("interpretation")
    return MessageView(
        message_id=message.message_id,
        request_id=message.request_id,
        role=message.role,
        content=message.content,
        interpretation=interpretation if isinstance(interpretation, str) else None,
        created_at=message.created_at,
    )


def encode_cursor(position: tuple[datetime, str]) -> str:
    raw = json.dumps([position[0].astimezone(UTC).isoformat(), position[1]], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if cursor is None or cursor == "":
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        instant, identifier = json.loads(base64.urlsafe_b64decode(padded.encode()))
        parsed = datetime.fromisoformat(instant)
        if parsed.tzinfo is None or not isinstance(identifier, str):
            raise ValueError
        return parsed, identifier
    except (ValueError, TypeError, binascii.Error):
        raise PlatformError("request.invalid", "The cursor is not one this API issued.") from None


async def _allowed(
    ctx: RequestContext, container: Container, conversation_id: str, action: str = "conversation.read"
) -> Conversation:
    """The conversation, when the engine allows the caller `action` on it; otherwise the `404` of an unknown
    id."""
    if not is_id(conversation_id, "conv"):
        raise PlatformError("resource.not_found")  # cannot be one: nothing to look up, nothing to ask
    found = await container.conversations.find(ctx, conversation_id)
    if found is None:
        raise PlatformError("resource.not_found")  # nothing to decide, nothing recorded (02 §12.5)
    decision = await container.policy.authorize(
        action, owned_resource("conversation", conversation_id, ctx.tenant_id, found.subject_id), ctx
    )
    if not decision.allow:
        raise PlatformError("resource.not_found")
    return found


@router.post("", status_code=201, response_model=ConversationView, dependencies=[Depends(enforce_rate_limit)])
async def create_conversation(
    body: CreateConversation, ctx: CtxDep, container: ContainerDep, response: Response
) -> ConversationView:
    created = await container.conversations.create(ctx, title=body.title, channel=body.channel)
    response.headers["Location"] = f"/v1/conversations/{created.conversation_id}"
    return _view(created)


@router.get("", response_model=ConversationPage)
async def list_conversations(
    ctx: CtxDep,
    container: ContainerDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
) -> ConversationPage:
    items, next_after = await container.conversations.list_owned(
        ctx, limit=limit, after=decode_cursor(cursor)
    )
    return ConversationPage(
        items=[_view(c) for c in items], next_cursor=None if next_after is None else encode_cursor(next_after)
    )


@router.get("/{conversation_id}", response_model=ConversationView)
async def get_conversation(conversation_id: str, ctx: CtxDep, container: ContainerDep) -> ConversationView:
    return _view(await _allowed(ctx, container, conversation_id))


@router.get("/{conversation_id}/messages", response_model=MessagePage)
async def list_messages(
    conversation_id: str,
    ctx: CtxDep,
    container: ContainerDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
) -> MessagePage:
    after = decode_cursor(cursor)
    conversation = await _allowed(ctx, container, conversation_id)
    items, next_after = await container.conversations.messages_of(ctx, conversation, limit=limit, after=after)
    return MessagePage(
        items=[_message_view(m) for m in items],
        next_cursor=None if next_after is None else encode_cursor(next_after),
    )


@router.delete("/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: str, ctx: CtxDep, container: ContainerDep) -> Response:
    await _allowed(ctx, container, conversation_id, "conversation.delete")
    await container.conversations.delete(ctx, conversation_id)  # the owner's own rows, as the engine allowed
    return Response(status_code=204)
