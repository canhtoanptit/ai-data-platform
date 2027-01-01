"""What a conversation lets the next request know (05 §2.3): the rolling summary, the most recent messages
that fit a token budget, the clarification the conversation is waiting on, the wording the last answer
offered, and the taint of whatever of it a model wrote after reading a document.

The window is passed to the intent classifier, the retrieval query planner, an agent whose manifest sets
`memory.sessionMemory` and the response generator, and to nothing else: the planner and the tools never
receive history (05 §2.3).
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Final

from pydantic import Field, JsonValue

from aep.common.clock import Clock
from aep.common.routing_types import PendingClarification
from aep.common.text import fold
from aep.common.types import ContractModel, RequestContext, Taint
from aep.memory.conversations import ConversationRepository, StoredMessage, estimate_tokens
from aep.storage.engine import Engines
from aep.storage.session import tenant_session

WINDOW_TOKEN_BUDGET: Final = 2000
# More rows than a 2 000-token window can hold of ordinary messages; a conversation of one-word messages
# is cut at this, which is a limit on the work, not on the answer.
_FETCH_LIMIT: Final = 200


class ContextMessage(ContractModel):
    message_id: str
    role: str
    content: str
    created_at: datetime
    tainted: bool = False
    interpretation: str | None = None


class ConversationContext(ContractModel):
    summary: str = ""
    messages: list[ContextMessage] = Field(default_factory=list)  # oldest first, as a prompt wants them
    pending_clarification: PendingClarification | None = None
    # A clarification was stored and has expired: routing drops it with the next request's writes (02 §8.5).
    pending_expired: bool = False
    # The folded text of each part of a compound request that the previous assistant turn deferred or asked
    # about (its `content_meta.offered`, written by WP-2.4 and WP-4.5). Only parts: the option labels of an
    # ordinary clarification are values, not sentences a model wrote (05 §2.3).
    offered: list[str] = Field(default_factory=list)
    # The union of the taint of the messages and the summary returned, with the single source
    # `conversation:<conversation_id>`.
    taint: Taint = Taint()

    @classmethod
    def empty(cls) -> "ConversationContext":
        return cls()


def _meta_taint(meta: dict[str, JsonValue]) -> bool:
    raw = meta.get("taint")
    if not isinstance(raw, dict):
        return False
    try:
        return Taint.model_validate(raw).untrusted_content
    except ValueError:
        # A taint this version cannot read is treated as set: failing toward marking, never toward trusting.
        return True


def _offered(message: StoredMessage | None) -> list[str]:
    if message is None:
        return []
    raw = message.content_meta.get("offered")
    return [fold(item) for item in raw if isinstance(item, str)] if isinstance(raw, list) else []


def _interpretation(message: StoredMessage) -> str | None:
    value = message.content_meta.get("interpretation")
    return value if isinstance(value, str) else None


@dataclass
class ContextWindow:
    engines: Engines
    clock: Clock
    conversations: ConversationRepository = field(default_factory=ConversationRepository)

    async def load(self, conversation_id: str, ctx: RequestContext) -> ConversationContext:
        """The window of one of the caller's conversations. A conversation that is not theirs has none: an
        empty context, never another person's history."""
        async with tenant_session(self.engines, ctx.tenant_id) as conn:
            conversation = await self.conversations.get(
                conn, ctx.tenant_id, ctx.principal.subject_id, conversation_id
            )
            if conversation is None:
                return ConversationContext.empty()
            recent = await self.conversations.messages(
                conn, ctx.tenant_id, conversation_id, limit=_FETCH_LIMIT, newest_first=True
            )
        # What came before this request: its own user message was stored when it was accepted, and is the
        # text being understood, not history.
        recent = [m for m in recent[:_FETCH_LIMIT] if m.request_id != ctx.request_id]
        kept: list[StoredMessage] = []
        used = 0
        for message in recent:  # newest first
            cost = (
                message.token_count if message.token_count is not None else estimate_tokens(message.content)
            )
            if used + cost > WINDOW_TOKEN_BUDGET:
                break
            kept.append(message)
            used += cost
        kept.reverse()
        pending = conversation.pending_clarification
        expired = pending is not None and pending.expires_at <= self.clock.now()
        if expired:
            pending = None
        previous_answer = next((m for m in recent if m.role == "assistant"), None)
        tainted = conversation.summary_taint.untrusted_content or any(
            _meta_taint(m.content_meta) for m in kept
        )
        return ConversationContext(
            summary=conversation.summary,
            messages=[
                ContextMessage(
                    message_id=m.message_id,
                    role=m.role,
                    content=m.content,
                    created_at=m.created_at,
                    tainted=_meta_taint(m.content_meta),
                    interpretation=_interpretation(m),
                )
                for m in kept
            ],
            pending_clarification=pending,
            pending_expired=expired,
            offered=_offered(previous_answer),
            taint=Taint(untrusted_content=True, sources=[f"conversation:{conversation_id}"])
            if tainted
            else Taint(),
        )
