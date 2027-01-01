"""Questions and refusals, and the pending clarification they leave behind (05 §4.3, 02 §8.5).

Every sentence here comes from `locales/en.yaml`, never from a model. The functions are pure: they take the
plain data of `AskHints` and the decision's fields, so the decision table (which must be pure) can build a
question and the service can store what the reply will be matched against.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime

from aep.common.errors import PlatformError
from aep.common.i18n import t
from aep.common.routing_types import (
    AskHints,
    Clarification,
    EntityOption,
    EntityValue,
    IntentResult,
    PendingClarification,
)
from aep.common.text import fold
from aep.routing.thresholds import MAX_CHOICES, MAX_TITLES, PENDING_TTL


def plural(label: str) -> str:
    """The plural of an entity type's label, for "Several customers match". English only: another locale
    would bring its own keys, and its own rule, with its own file."""
    if label.endswith("y") and len(label) > 1 and label[-2] not in "aeiou":
        return label[:-1] + "ies"
    if label.endswith(("s", "x", "ch", "sh")):
        return label + "es"
    return label + "s"


def _label(hints: AskHints, name: str) -> str:
    return hints.labels.get(name) or name.replace("_", " ")


def ask_missing(name: str, hints: AskHints) -> Clarification:
    """A required value that was not given: the manifest's own question when it has one."""
    question = hints.prompts.get(name) or t(
        "clarify.missing_input", hints.locale, entity_label=_label(hints, name)
    )
    choices = hints.choices.get(name, [])
    return Clarification(question=question, missing=[name], options=[o.label for o in choices])


def ask_unresolved(name: str, hints: AskHints) -> Clarification:
    """A mention that is not a value (a place the gazetteer does not know, a customer nobody found)."""
    raw = hints.mentions.get(name, "")
    question = t("clarify.unresolved", hints.locale, raw=raw, entity_label=_label(hints, name))
    choices = hints.choices.get(name, [])
    return Clarification(question=question, missing=[name], options=[o.label for o in choices])


def ask_ambiguous(name: str, options: Sequence[EntityOption], hints: AskHints) -> Clarification:
    """Several values match one mention; the user chooses. Nothing is picked for them (05 §3.3)."""
    label = _label(hints, name)
    raw = hints.mentions.get(name) or ", ".join(o.label for o in options)
    question = t("clarify.ambiguous_entity", hints.locale, raw=raw, entity_label_plural=plural(label))
    return Clarification(question=question, missing=[name], options=[o.label for o in options])


def ask_which_intent(intent: IntentResult, hints: AskHints, *, limit: int) -> Clarification:
    """The intent itself is in doubt: the titles of the closest candidates, in order."""
    titles = [
        hints.intent_titles[c.intent_id]
        for c in intent.candidates[:limit]
        if c.intent_id in hints.intent_titles
    ]
    return Clarification(question=t("clarify.ambiguous_intent", hints.locale), options=titles)


def one_at_a_time(parts: Sequence[str], locale: str) -> Clarification:
    """A message that holds several requests (02 §8.7): nothing is dropped, each is asked for on its own. No
    value is missing, and nothing is kept for the reply — each option is a complete request."""
    return Clarification(question=t("clarify.one_at_a_time", locale), options=list(parts))


# --- refusals ---------------------------------------------------------------------------------------------


def unsupported(hints: AskHints) -> PlatformError:
    """No intent matched. The text lists up to five titles from the caller's own discovery list, so the
    platform cannot describe a tool that is not installed, or one the caller may not use (scenario T04)."""
    titles = hints.catalogue[:MAX_TITLES]
    if titles:
        message = t("refuse.unsupported_with_list", hints.locale, titles="; ".join(titles))
    else:
        message = t("refuse.unsupported", hints.locale)
    return PlatformError("capability.not_found", message)


def unauthorized(locale: str) -> PlatformError:
    """Every candidate was denied. A neutral sentence: it does not say which capability, or why."""
    return PlatformError("policy.denied", t("refuse.unauthorized", locale))


def unavailable(locale: str, key: str) -> PlatformError:
    return PlatformError("capability.unavailable", t(key, locale))


def blocked(locale: str) -> PlatformError:
    return PlatformError("guard.blocked", t("refuse.blocked", locale))


# --- the clarification a reply will be matched against (02 §8.5) --------------------------------------------


def option_choices(values: Mapping[str, Sequence[str]]) -> list[EntityOption]:
    """The options of an enum or gazetteer entity type: the canonical value, labelled with its first alias
    (the way the pack writes it), in alphabetical order — the registry stores the values in a JSON object
    whose key order is the database's, and "the second option" must mean the same thing on every reading.
    Empty when the list is too long to offer."""
    if not 0 < len(values) <= MAX_CHOICES:
        return []
    options = [
        EntityOption(value=canonical, label=aliases[0] if aliases else canonical)
        for canonical, aliases in values.items()
    ]
    return sorted(options, key=lambda o: (fold(o.label), str(o.value)))


def pending_for(
    *,
    request_id: str,
    intent: str | None,
    capability: str | None,
    entities: Mapping[str, EntityValue],
    clarification: Clarification,
    options: Mapping[str, Sequence[EntityOption]],
    now: datetime,
) -> PendingClarification:
    return PendingClarification(
        request_id=request_id,
        intent=intent,
        capability=capability,
        entities=dict(entities),
        missing=list(clarification.missing),
        options={name: list(listed) for name, listed in options.items() if listed},
        asked_at=now,
        expires_at=now + PENDING_TTL,
    )


def match_reply(pending: PendingClarification, reply: str) -> dict[str, EntityOption]:
    """The stored options a reply chooses: its folded label, or its 1-based position ("2"). Only the entities
    still missing; an entity that offered no options is not matched here, it is extracted from the reply."""
    chosen: dict[str, EntityOption] = {}
    folded = fold(reply).rstrip(".!")
    for name in pending.missing:
        listed = pending.options.get(name, [])
        if not listed:
            continue
        if folded.isdecimal() and 1 <= int(folded) <= len(listed):
            chosen[name] = listed[int(folded) - 1]
            continue
        by_label = [o for o in listed if fold(o.label) == folded]
        if len(by_label) == 1:
            chosen[name] = by_label[0]
    return chosen
