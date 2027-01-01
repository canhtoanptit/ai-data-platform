"""Conversations and their messages (03 §5): create, get, list, delete, append a message, and the
clarification a conversation is waiting on.

Every method takes the connection of a `tenant_session`, names the tenant and — for a conversation — its
owner in the `WHERE` clause, and returns nothing for a conversation that is not the caller's: the same query
answers "not yours", "not in your tenant" and "does not exist", so the caller can tell none of them apart
(05 §2.2). A message is read only through its conversation, after the owner check.

A conversation's retention deadline (`expires_at`) is now plus the tenant's `retention.conversation_days`
and is moved forward by every message (02 §5.5, 03 §13): `touch` does it.
"""

from datetime import datetime, timedelta
from typing import Any, Literal

import structlog
from pydantic import JsonValue
from sqlalchemy import RowMapping, cast, delete, func, insert, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.ids import IdPrefix, new_id
from aep.common.routing_types import PendingClarification
from aep.common.types import Channel, ContractModel, RequestContext, Taint
from aep.observability.audit import AuditEmitter, AuditEvent
from aep.storage.engine import Engines
from aep.storage.session import tenant_session
from aep.storage.tables import conversations, messages

_log = structlog.get_logger(__name__)

MessageRole = Literal["user", "assistant", "system", "tool"]  # 03 §5
# Merged into a user message's `content_meta` (JSONB `||`): the flag of 05 §2.3; nothing else of it changes.
_MODEL_WORDED = cast(literal('{"model_worded": true}'), JSONB)


class Conversation(ContractModel):
    conversation_id: str
    tenant_id: str
    subject_id: str
    channel: str
    title: str
    summary: str
    summary_through: str | None
    summary_taint: Taint
    pending_clarification: PendingClarification | None
    status: str
    created_at: datetime
    updated_at: datetime
    expires_at: datetime


class StoredMessage(ContractModel):
    message_id: str
    conversation_id: str
    tenant_id: str
    request_id: str | None
    role: str
    content: str
    content_meta: dict[str, JsonValue]
    token_count: int | None
    created_at: datetime


def estimate_tokens(text: str) -> int:
    """`ceil(len(text) / 4)`: the estimate of 05 §2.3, with no tokenizer."""
    return -(-len(text) // 4)


def _conversation(row: RowMapping) -> Conversation:
    data: dict[str, Any] = dict(row)
    pending = data.get("pending_clarification")
    if pending is not None:
        try:
            data["pending_clarification"] = PendingClarification.model_validate(pending)
        except ValueError:
            # A shape this version does not know (written by another version): not a reason to refuse the
            # conversation. The next message is classified from scratch, as when a clarification expires.
            _log.warning(
                "conversation.pending_clarification_unreadable", conversation_id=data["conversation_id"]
            )
            data["pending_clarification"] = None
    return Conversation.model_validate(data)


def _message(row: RowMapping) -> StoredMessage:
    return StoredMessage.model_validate(dict(row))


class ConversationRepository:
    async def create(
        self,
        conn: AsyncConnection,
        *,
        conversation_id: str,
        tenant_id: str,
        subject_id: str,
        channel: Channel,
        title: str,
        now: datetime,
        expires_at: datetime,
    ) -> None:
        await conn.execute(
            insert(conversations).values(
                conversation_id=conversation_id,
                tenant_id=tenant_id,
                subject_id=subject_id,
                channel=channel,
                title=title,
                created_at=now,
                updated_at=now,
                expires_at=expires_at,
            )
        )

    async def get(
        self, conn: AsyncConnection, tenant_id: str, subject_id: str, conversation_id: str
    ) -> Conversation | None:
        row = (
            (
                await conn.execute(
                    select(conversations).where(
                        conversations.c.tenant_id == tenant_id,
                        conversations.c.subject_id == subject_id,
                        conversations.c.conversation_id == conversation_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _conversation(row)

    async def get_in_tenant(
        self, conn: AsyncConnection, tenant_id: str, conversation_id: str
    ) -> Conversation | None:
        """A conversation of the tenant whoever owns it: only so that the policy decision about it names its
        owner (`conversation.read`, `.delete`, 02 §12.3) — never returned to a caller the engine did not
        allow."""
        row = (
            (
                await conn.execute(
                    select(conversations).where(
                        conversations.c.tenant_id == tenant_id,
                        conversations.c.conversation_id == conversation_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _conversation(row)

    async def list_owned(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        subject_id: str,
        *,
        limit: int,
        after: tuple[datetime, str] | None = None,
    ) -> list[Conversation]:
        """The caller's conversations, most recently updated first. `after` is the (updated_at,
        conversation_id) of the last one seen; `limit + 1` rows are read so the caller can tell whether
        there is a next page."""
        query = select(conversations).where(
            conversations.c.tenant_id == tenant_id, conversations.c.subject_id == subject_id
        )
        if after is not None:
            query = query.where(
                (conversations.c.updated_at < after[0])
                | ((conversations.c.updated_at == after[0]) & (conversations.c.conversation_id < after[1]))
            )
        query = query.order_by(
            conversations.c.updated_at.desc(), conversations.c.conversation_id.desc()
        ).limit(limit + 1)
        return [_conversation(row) for row in (await conn.execute(query)).mappings()]

    async def delete(
        self, conn: AsyncConnection, tenant_id: str, subject_id: str, conversation_id: str
    ) -> int | None:
        """Delete the conversation and, by the foreign key, its messages. Returns how many messages went, or
        None when there was no such conversation of the caller's."""
        owned = await self.get(conn, tenant_id, subject_id, conversation_id)
        if owned is None:
            return None
        count = (
            await conn.execute(
                select(func.count()).where(
                    messages.c.tenant_id == tenant_id, messages.c.conversation_id == conversation_id
                )
            )
        ).scalar_one()
        await conn.execute(
            delete(conversations).where(
                conversations.c.tenant_id == tenant_id,
                conversations.c.subject_id == subject_id,
                conversations.c.conversation_id == conversation_id,
            )
        )
        return int(count)

    async def append_message(
        self,
        conn: AsyncConnection,
        *,
        message_id: str,
        conversation_id: str,
        tenant_id: str,
        request_id: str | None,
        role: MessageRole,
        content: str,
        content_meta: dict[str, JsonValue],
        created_at: datetime,
    ) -> None:
        await conn.execute(
            insert(messages).values(
                message_id=message_id,
                conversation_id=conversation_id,
                tenant_id=tenant_id,
                request_id=request_id,
                role=role,
                content=content,
                content_meta=content_meta,
                token_count=estimate_tokens(content),
                created_at=created_at,
            )
        )

    async def mark_model_worded(self, conn: AsyncConnection, tenant_id: str, request_id: str) -> None:
        """The user message of a request that was the platform's offered wording sent back (05 §2.3): a model
        worded it, so from now on it is not among the user's own words (`content_meta.model_worded`, 05
        §5.1). Written in the transaction that stores the request's routing decision."""
        await conn.execute(
            update(messages)
            .where(
                messages.c.tenant_id == tenant_id,
                messages.c.request_id == request_id,
                messages.c.role == "user",
            )
            .values(content_meta=messages.c.content_meta.op("||")(_MODEL_WORDED))
        )

    async def touch(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        conversation_id: str,
        *,
        updated_at: datetime,
        expires_at: datetime,
    ) -> None:
        """A message arrived: the conversation is as recent as it, and its retention deadline moves."""
        await conn.execute(
            update(conversations)
            .where(conversations.c.tenant_id == tenant_id, conversations.c.conversation_id == conversation_id)
            .values(updated_at=updated_at, expires_at=expires_at)
        )

    async def messages(
        self,
        conn: AsyncConnection,
        tenant_id: str,
        conversation_id: str,
        *,
        limit: int,
        after: tuple[datetime, str] | None = None,
        newest_first: bool = False,
    ) -> list[StoredMessage]:
        """Messages of a conversation the caller has already been shown to own, oldest first (`limit + 1`
        rows, as for `list`). `newest_first` serves the context window."""
        query = select(messages).where(
            messages.c.tenant_id == tenant_id, messages.c.conversation_id == conversation_id
        )
        if newest_first:
            query = query.order_by(messages.c.created_at.desc(), messages.c.message_id.desc())
        else:
            if after is not None:
                query = query.where(
                    (messages.c.created_at > after[0])
                    | ((messages.c.created_at == after[0]) & (messages.c.message_id > after[1]))
                )
            query = query.order_by(messages.c.created_at, messages.c.message_id)
        return [_message(row) for row in (await conn.execute(query.limit(limit + 1))).mappings()]

    async def set_pending_clarification(
        self, conn: AsyncConnection, tenant_id: str, conversation_id: str, pending: PendingClarification
    ) -> None:
        await conn.execute(
            update(conversations)
            .where(conversations.c.tenant_id == tenant_id, conversations.c.conversation_id == conversation_id)
            .values(pending_clarification=pending.model_dump(mode="json"))
        )

    async def clear_pending_clarification(
        self, conn: AsyncConnection, tenant_id: str, conversation_id: str
    ) -> None:
        await conn.execute(
            update(conversations)
            .where(conversations.c.tenant_id == tenant_id, conversations.c.conversation_id == conversation_id)
            .values(pending_clarification=None)
        )


class ConversationService:
    """The five endpoints of 02 §5.5: each opens its own tenant session, so the audit event of a deletion
    commits with it."""

    def __init__(
        self,
        engines: Engines,
        clock: Clock,
        audit: AuditEmitter,
        repository: ConversationRepository | None = None,
    ) -> None:
        self._engines = engines
        self._clock = clock
        self._audit = audit
        self._repo = repository or ConversationRepository()

    async def create(self, ctx: RequestContext, *, title: str, channel: Channel) -> Conversation:
        if ctx.principal.subject_type == "service":
            raise PlatformError("request.invalid", "A machine has no conversations.")
        now = self._clock.now()
        conversation_id = new_id(IdPrefix.CONVERSATION)
        retention = timedelta(days=ctx.tenant_settings.retention.conversation_days)
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            await self._repo.create(
                conn,
                conversation_id=conversation_id,
                tenant_id=ctx.tenant_id,
                subject_id=ctx.principal.subject_id,
                channel=channel,
                title=title,
                now=now,
                expires_at=now + retention,
            )
            created = await self._repo.get(conn, ctx.tenant_id, ctx.principal.subject_id, conversation_id)
        if created is None:  # inserted a statement ago, in this transaction
            raise PlatformError("internal.error")
        return created

    async def get(self, ctx: RequestContext, conversation_id: str) -> Conversation:
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            found = await self._repo.get(conn, ctx.tenant_id, ctx.principal.subject_id, conversation_id)
        if found is None:
            raise PlatformError("resource.not_found")
        return found

    async def find(self, ctx: RequestContext, conversation_id: str) -> Conversation | None:
        """The caller's own conversation — or, when it is not theirs, the tenant's of that id, read only so
        that the policy decision is recorded about whose it is (`conversation.read` and `.delete` are the
        owner's, 02 §12.3); None when the tenant has none of that id, and then nothing is asked (02 §12.5)."""
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            own = await self._repo.get(conn, ctx.tenant_id, ctx.principal.subject_id, conversation_id)
            if own is not None:
                return own
            return await self._repo.get_in_tenant(conn, ctx.tenant_id, conversation_id)

    async def messages_of(
        self,
        ctx: RequestContext,
        conversation: Conversation,
        *,
        limit: int,
        after: tuple[datetime, str] | None,
    ) -> tuple[list[StoredMessage], tuple[datetime, str] | None]:
        """The messages of a conversation the policy engine has just allowed the caller to read."""
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            rows = await self._repo.messages(
                conn, ctx.tenant_id, conversation.conversation_id, limit=limit, after=after
            )
        page = rows[:limit]
        more = len(rows) > limit
        return page, (page[-1].created_at, page[-1].message_id) if more else None

    async def list_owned(
        self, ctx: RequestContext, *, limit: int, after: tuple[datetime, str] | None
    ) -> tuple[list[Conversation], tuple[datetime, str] | None]:
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            rows = await self._repo.list_owned(
                conn, ctx.tenant_id, ctx.principal.subject_id, limit=limit, after=after
            )
        page = rows[:limit]
        more = len(rows) > limit
        return page, (page[-1].updated_at, page[-1].conversation_id) if more else None

    async def messages(
        self, ctx: RequestContext, conversation_id: str, *, limit: int, after: tuple[datetime, str] | None
    ) -> tuple[list[StoredMessage], tuple[datetime, str] | None]:
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            owned = await self._repo.get(conn, ctx.tenant_id, ctx.principal.subject_id, conversation_id)
            rows = (
                []
                if owned is None
                else await self._repo.messages(conn, ctx.tenant_id, conversation_id, limit=limit, after=after)
            )
        if owned is None:
            raise PlatformError("resource.not_found")
        page = rows[:limit]
        more = len(rows) > limit
        return page, (page[-1].created_at, page[-1].message_id) if more else None

    async def delete(self, ctx: RequestContext, conversation_id: str) -> None:
        """Delete the conversation and its messages now, and audit it (`conversation.deleted`: the ids and
        how many messages, never what they said)."""
        async with tenant_session(self._engines, ctx.tenant_id) as conn:
            removed = await self._repo.delete(conn, ctx.tenant_id, ctx.principal.subject_id, conversation_id)
            if removed is not None:
                await self._audit.emit(
                    conn,
                    AuditEvent(
                        tenant_id=ctx.tenant_id,
                        event_type="conversation.deleted",
                        outcome="success",
                        actor=ctx.actor_chain,
                        subject_id=ctx.principal.subject_id,
                        target={"type": "conversation", "id": conversation_id},
                        request_id=ctx.request_id,
                        trace_id=ctx.trace_id,
                        details={"messages": removed},
                    ),
                )
        if removed is None:
            raise PlatformError("resource.not_found")
