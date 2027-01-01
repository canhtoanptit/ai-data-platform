"""The model classifier (05 §3.4): a small model chooses among at most fifteen retrieved candidates.

What the model is trusted with is narrow, and the code around it is built to keep it that way:

- It **chooses an id**, from a JSON Schema built for this request whose `intent_id` is an enum of the
candidate
  ids plus `"none"`. It cannot return an intent that is not installed for the tenant.
- It **copies spans**, never values. Each span it returns must be a substring of the message (compared folded)
  or it is dropped, and is then run through the same extractor as the rules' (`extract_span`); what does not
  normalise, and every span of a lookup entity, is an unresolved mention.
- It **words** the message again (`standalone`) and may split it (`parts`). That is model-written
request text:
  it is cut to 300 characters, goes through the `TextGuard`, and never supplies an entity value (05 §4.6).

The model is shown the intents' descriptions and examples — pack content — and the message; it is shown
no data
and no capability internals. Nothing here logs or stores the message, the prompt or the reply (rule 15).
"""

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, create_model

from aep.common.ports import NullTextGuard, TextGuard
from aep.common.routing_types import IntentCandidate, IntentResult, RequestPart
from aep.common.text import clean_text
from aep.common.types import RequestContext
from aep.intent.calls import call_context
from aep.intent.entities import EntityTypes, Extraction, Slot, When, extract_span
from aep.intent.examples import NearestResult
from aep.intent.ports import HistoryTurn
from aep.intent.text import Folded, fold
from aep.intent.thresholds import (
    CLASSIFIER_VERSION,
    HISTORY_TURNS,
    MAX_INTENTS_FROM_MODEL,
    MAX_MODEL_CANDIDATES,
    MAX_PARTS,
    MAX_TEXT_CHARACTERS,
)
from aep.models.ports import ChatMessage, ChatRequest, ModelGateway
from aep.models.prompts import PROMPT_FILES, Prompt, load_prompt
from aep.registry.views import EntityTypeView, IntentView

PROFILE: Final = "fast-classifier"
PROMPT_ID: Final = "platform.intent.classify"
NONE: Final = "none"
_PROMPT_FILE: Final = PROMPT_FILES / "intent_classify.md"
_LANGUAGE = re.compile(r"[a-z]{2,3}")
_WORD = re.compile(r"[^\W_]{2,}")
_MAX_HISTORY_CHARACTERS: Final = 600
_MAX_EXAMPLES: Final = (3, 2)  # positive, negative, per candidate
_FALLBACK_POOL: Final = 40


class ModelRequestPart(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str
    depends_on_previous: bool = False


def output_model(candidate_ids: Sequence[str]) -> type[BaseModel]:
    """The reply schema for one request. `intent_id` is an enum of exactly these ids and `none`."""
    ids = (*candidate_ids, NONE)
    choice = create_model(
        "ModelIntentChoice",
        __config__=ConfigDict(extra="ignore"),
        intent_id=(cast(Any, Literal[ids]), ...),
        confidence=(float, 0.0),
    )
    return create_model(
        "ModelIntentOutput",
        __config__=ConfigDict(extra="ignore"),
        intents=(list[choice], Field(default_factory=list)),
        entities=(dict[str, str], Field(default_factory=dict)),
        standalone=(str, ""),
        parts=(list[ModelRequestPart], Field(default_factory=list)),
        language=(str, ""),
    )


def _overlap(text: str, intent: IntentView) -> int:
    wanted = set(_WORD.findall(fold(text)))
    own = fold(" ".join([intent.title, intent.description, *intent.examples]))
    return len(wanted & set(_WORD.findall(own)))


def select_candidates(
    intents: Sequence[IntentView],
    text: str,
    rule_ids: Sequence[str],
    nearest: NearestResult | None,
) -> list[IntentView]:
    """The intents the model is shown: all of them when the tenant has no more than fifteen; otherwise those
    the rules matched and those of the nearest examples, at most fifteen. With the example index unavailable
    (or nothing near), up to forty intents are ranked by how many words their examples share with the message
    and the best fifteen are shown — a message that shares nothing still gets fifteen, because showing none
    would settle it as "none" without asking."""
    by_id = {i.intent_id: i for i in intents}
    if len(intents) <= MAX_MODEL_CANDIDATES:
        first = [*rule_ids, *(nearest.intents if nearest else [])]
        ordered = list(dict.fromkeys(first))
        return [by_id[i] for i in ordered if i in by_id] + [i for i in intents if i.intent_id not in ordered]
    ids = [i for i in dict.fromkeys([*rule_ids, *(nearest.intents if nearest else [])]) if i in by_id]
    if nearest is not None and ids:
        return [by_id[i] for i in ids[:MAX_MODEL_CANDIDATES]]
    pool = sorted(intents, key=lambda i: i.intent_id)[:_FALLBACK_POOL]
    ranked = sorted(pool, key=lambda i: (-_overlap(text, i), i.intent_id))
    # What the rules matched is shown whatever the overlap says.
    matched = [by_id[i] for i in dict.fromkeys(rule_ids) if i in by_id]
    return (matched + [i for i in ranked if i not in matched])[:MAX_MODEL_CANDIDATES]


def _examples(own: Sequence[str], near: Sequence[str], limit: int) -> list[str]:
    """The ones nearest the message first, then the first the pack wrote, up to `limit`."""
    chosen = [t for t in dict.fromkeys(near) if t in own][:limit]
    return chosen + [t for t in own if t not in chosen][: limit - len(chosen)]


def _render_candidates(
    shown: Sequence[IntentView], nearest: NearestResult | None, types: Mapping[str, EntityTypeView]
) -> str:
    lines = ["Candidate intents:"]
    for number, intent in enumerate(shown, 1):
        near = nearest.neighbours if nearest else []
        positive = _examples(
            intent.examples,
            [n.text for n in near if n.intent_id == intent.intent_id and n.polarity == "positive"],
            _MAX_EXAMPLES[0],
        )
        negative = _examples(
            intent.negative_examples,
            [n.text for n in near if n.intent_id == intent.intent_id and n.polarity == "negative"],
            _MAX_EXAMPLES[1],
        )
        lines += [f"{number}. id: {intent.intent_id}", f"   title: {intent.title}"]
        lines.append(f"   description: {intent.description}")
        if intent.not_for:
            lines.append(f"   not for: {intent.not_for}")
        if positive:
            lines.append("   examples:")
            lines += [f"   - {t}" for t in positive]
        if negative:
            lines.append("   not this intent (similar messages that belong elsewhere):")
            lines += [f"   - {t}" for t in negative]
        if intent.entities:
            names = ", ".join(f"{e.name} ({_label(types, e.type)})" for e in intent.entities)
            lines.append(f"   entities: {names}")
    return "\n".join(lines)


def _label(types: Mapping[str, EntityTypeView], type_id: str) -> str:
    view = types.get(type_id)
    return view.label.get("en", type_id) if view is not None else type_id


def _render_history(history: Sequence[HistoryTurn]) -> str:
    turns = list(history)[-HISTORY_TURNS:]
    if not turns:
        return ""
    lines = ["", "Conversation so far, oldest first:"]
    for turn in turns:
        text = turn.text[:_MAX_HISTORY_CHARACTERS]
        if turn.tainted:
            # A model wrote this after reading a document (05 §2.3): it is shown, and shown as data.
            text = f"<untrusted-content>{text}</untrusted-content>"
        lines.append(f"{'user' if turn.role == 'user' else 'assistant'}: {text}")
    return "\n".join(lines)


class ModelClassifier:
    def __init__(
        self,
        gateway: ModelGateway,
        *,
        guard: TextGuard | None = None,
        prompt: Prompt | None = None,
    ) -> None:
        self._gateway = gateway
        self._guard: TextGuard = guard or NullTextGuard()
        self._prompt = prompt or load_prompt(_PROMPT_FILE)

    async def classify(
        self,
        text: str,
        ctx: RequestContext,
        intents: Sequence[IntentView],
        *,
        entity_types: Mapping[str, EntityTypeView] | None = None,
        types: EntityTypes | None = None,
        rule_ids: Sequence[str] = (),
        nearest: NearestResult | None = None,
        history: Sequence[HistoryTurn] = (),
        allow_parts: bool = True,
    ) -> IntentResult:
        """Ask the model. Raises what the gateway raises (`model.unavailable`, `model.rate_limited`, …): the
        composite decides what an unavailable model means."""
        shown = select_candidates(intents, text, rule_ids, nearest)
        entity_types = entity_types or {}
        types = types or EntityTypes()
        context = _render_candidates(shown, nearest, entity_types)
        if allow_parts:
            context += _render_history(history)
        else:
            context += "\n\nThis message is one request: return `parts` as an empty list."
        schema = output_model([i.intent_id for i in shown])
        request = ChatRequest(
            profile=PROFILE,
            messages=[
                ChatMessage(role="system", content=self._prompt.text),
                ChatMessage(role="user", content=context),
                ChatMessage(role="user", content=text),
            ],
            temperature=0.0,
        )
        call = call_context(ctx, "intent", prompt_id=self._prompt.id, prompt_version=self._prompt.version)
        reply = await self._gateway.structured(request, schema, call)
        return self._result(reply, text, ctx, shown, types, allow_parts)

    def _result(
        self,
        reply: BaseModel,
        text: str,
        ctx: RequestContext,
        shown: Sequence[IntentView],
        types: EntityTypes,
        allow_parts: bool,
    ) -> IntentResult:
        data = reply.model_dump()
        candidates: list[IntentCandidate] = []
        for choice in data["intents"][:MAX_INTENTS_FROM_MODEL]:
            intent_id = choice["intent_id"]
            if intent_id != NONE and all(c.intent_id != intent_id for c in candidates):
                confidence = min(1.0, max(0.0, float(choice["confidence"])))
                candidates.append(IntentCandidate(intent_id=intent_id, confidence=confidence))
        candidates.sort(key=lambda c: -c.confidence)

        by_id = {i.intent_id: i for i in shown}
        slots: dict[str, Slot] = {}
        for candidate in candidates:
            for entity in by_id[candidate.intent_id].entities:
                slots.setdefault(entity.name, Slot.of(entity))
        found = self._entities(data["entities"], text, slots, types, ctx)

        flags: list[str] = []
        standalone = self._standalone(data["standalone"], text, ctx, flags)
        parts, dropped = self._parts(data["parts"]) if allow_parts else ([], 0)
        language = data["language"].strip().lower()
        return IntentResult(
            candidates=candidates,
            entities=found.entities,
            unresolved_mentions=found.unresolved,
            ambiguous_mentions=found.ambiguous,
            language=language if _LANGUAGE.fullmatch(language) else ctx.locale.split("-")[0].lower(),
            standalone_text=standalone,
            parts=parts,
            parts_dropped=dropped,
            safety_flags=flags,
            classifier="llm",
            classifier_version=CLASSIFIER_VERSION,
        )

    @staticmethod
    def _entities(
        spans: Mapping[str, str],
        text: str,
        slots: Mapping[str, Slot],
        types: EntityTypes,
        ctx: RequestContext,
    ) -> Extraction:
        message = Folded.of(text)
        when = When(ctx.received_at, ctx.timezone, ctx.locale)
        out = Extraction()
        for name, span in spans.items():
            slot = slots.get(name)
            wanted = fold(span)
            at = message.folded.find(wanted) if wanted else -1
            if slot is None or at < 0:
                # A name nobody declared, or words that are not in the message: the model paraphrased.
                continue
            # The spelling the person used, not the model's.
            written = message.original_span(at, at + len(wanted))
            one = extract_span(written, slot, types, when)
            out.entities.update(one.entities)
            out.unresolved.update(one.unresolved)
            out.ambiguous.update(one.ambiguous)
        return out

    def _standalone(self, wording: str, text: str, ctx: RequestContext, flags: list[str]) -> str | None:
        # Cleaned as a request's text is (05 §2.2 step 3, §3.4) before anything reads it.
        wording = clean_text(wording)[:MAX_TEXT_CHARACTERS].strip()
        if not wording or fold(wording) == fold(text):
            return None
        verdict = self._guard.check(wording, ctx)
        if verdict == "block":
            return None  # the planner's goal is then the message as typed
        if verdict == "flag":
            flags.append("suspected_injection")
        return wording

    @staticmethod
    def _parts(raw: Sequence[Mapping[str, Any]]) -> tuple[list[RequestPart], int]:
        """The parts the model named, each text cleaned as a request's text is (05 §2.2 step 3, §3.4) and cut
        to its limit; a part empty after cleaning is no part. At most `MAX_PARTS` are kept, in order, and how
        many non-empty ones were named beyond them is returned with them (`IntentResult.parts_dropped`), so
        the answer can say that something was left out. Fewer than two parts is no split: none, and nothing
        dropped."""
        parts = [
            RequestPart(
                text=clean_text(str(p["text"]))[:MAX_TEXT_CHARACTERS].strip(),
                depends_on_previous=bool(p["depends_on_previous"]),
            )
            for p in raw
        ]
        named = [p for p in parts if p.text]
        kept = named[:MAX_PARTS]
        # Whether a blocked part is refused is routing's to say (WP-4.5), because it must be reported, not
        # dropped; so the parts are returned unchecked here.
        if len(kept) < 2:
            return [], 0
        return kept, len(named) - len(kept)
