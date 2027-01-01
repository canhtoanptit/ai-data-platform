"""`ResponseRenderer`: the answer to a request, worded without a model when a template will do (05 §13).

`template` renders the validated output through a sandboxed Jinja environment with no globals and strict
undefined; `passthrough` hands the output over as `data`, and when it has a top-level string `answer` — every
agent's does when it writes a reply — that string is the reply's `text` and is left out of `data` (05 §13,
08 §4.2), whatever the capability's execution type. `llm_summary` needs the model
gateway: a planned request's answer uses it (`aep.response.summariser`, WP-4.3); a single capability on the
direct path that declares it is still `capability.unavailable` here. `template_text` is the one rendering of
a capability's template, which the planned path's answer uses for the plan's final capability.

The template's text is read from what the registry stored with the capability (`CapabilityView.files`, 08
§2.1), never from the pack's directory — serving a request opens no pack file (00-plan rule 17). The one that
is shown is the written path's locale sibling for the primary subtag of the request's locale when the pack
has one, else the written one (English).

**An agent's answer** (`CapabilityResult.agent`, WP-4.4, 05 §8 "Evidence"): each cited result becomes an
artifact, shown as the tool returned it, of the kind `artifact_kind` gives — `table` when it has a top-level
`rows` array, else `json`: the one rule of 02 §5.2, which a plan's artifacts use too; the interpretation is
the cited outputs' own top-level `interpretation` strings, one line each; an answer given on the last
permitted step carries the warning `limit_exceeded`; and where the capability sets
`response.numericGrounding`, a figure of `output.text` — in either mode, the one text a person reads — that no
cited result holds adds `ungrounded_numbers` (flagged, never blocked: the caller records `guard.flagged`). A
bounded capability's result carries no `agent` part (02 §20.7), so it gets none of these.

What this module does not do yet: every interpolated value is printed as it is, where 05 §13 has a `finalize`
that escapes it for Markdown and a `url` filter, and the `output` stage of 02 §20.1 does not run over the
finished text. Both are WP-6.8's, which moves `template_environment` to `aep.common.templates`; this module
keeps one function that builds the environment so that the move is one line.
"""

from collections.abc import Mapping
from typing import Final, Literal

import structlog
from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment

from aep.common.capabilities import AgentAnswer, CapabilityResult
from aep.common.errors import PlatformError
from aep.common.fit import ROWS
from aep.common.request_models import Artifact, RequestOutput
from aep.common.text import one_line
from aep.common.types import JsonValue, RequestContext
from aep.guardrails.numeric import UNGROUNDED_NUMBERS, ungrounded_numbers
from aep.registry.views import CapabilityView

__all__ = [
    "ANSWER",
    "INTERPRETATION_LIMIT",
    "ResponseRenderer",
    "answer_misses",
    "artifact_kind",
    "cited_artifacts",
    "template_environment",
    "template_path_for",
]

_log = structlog.get_logger(__name__)

_FALLBACK_LOCALE: Final = "en"
INTERPRETATION_LIMIT: Final = 500  # each copied string of a whole answer's interpretation (02 §5.2)
LIMIT_EXCEEDED: Final = "limit_exceeded"
ANSWER: Final = "answer"  # a passthrough output's reply text (05 §13)


def template_environment() -> SandboxedEnvironment:
    """The one place a response template's environment is built: sandboxed, no globals, an undefined variable
    is an error and not an empty string. WP-6.8 moves it to `aep.common.templates`."""
    env = SandboxedEnvironment(autoescape=False, undefined=StrictUndefined)
    env.globals.clear()
    return env


def template_path_for(written: str, locale: str, files: Mapping[str, str]) -> str | None:
    """The path of the template to show: `templates/name.<lang>.md.j2` for the primary subtag of `locale`
    when the capability holds it, else the written `templates/name.md.j2`, else None (nothing stored)."""
    directory, _, name = written.rpartition("/")
    base, dot, rest = name.partition(".")
    primary = (locale.split("-")[0] or _FALLBACK_LOCALE).lower()
    if dot:
        sibling = f"{directory}/{base}.{primary}.{rest}" if directory else f"{base}.{primary}.{rest}"
        if sibling in files:
            return sibling
    return written if written in files else None


class ResponseRenderer:
    def __init__(self) -> None:
        self._env = template_environment()

    def render(
        self, capability: CapabilityView, result: CapabilityResult, ctx: RequestContext
    ) -> RequestOutput:
        return self.answer(capability, result, locale=ctx.locale, timezone=ctx.timezone)

    def answer(
        self, capability: CapabilityView, result: CapabilityResult, *, locale: str, timezone: str
    ) -> RequestOutput:
        """The rendering itself, in the request's locale and zone: what `render` gives a request on the direct
        path, and what a part of a compound request or a plan's agent leaf is given from its stored result
        (`aep.response.stored.result_of`, WP-4.5) — one rendering, whoever asks."""
        mode = capability.response_mode
        data = dict(result.output)
        if mode == "template":
            text = self.template_text(capability, result.output, locale=locale, timezone=timezone)
        elif mode == "passthrough":
            answer = data.get(ANSWER)
            text = ""
            if isinstance(answer, str):
                text = answer
                del data[ANSWER]
        else:
            # `llm_summary`: one model call over the output as marked data, WP-4.3.
            raise PlatformError("capability.unavailable", details={"reason": "response_mode_not_available"})
        output = RequestOutput(text=text, data=data, interpretation=_interpretation(result))
        return _with_agent_answer(output, capability, result)

    def template_text(
        self, capability: CapabilityView, output: Mapping[str, JsonValue], *, locale: str, timezone: str
    ) -> str:
        """The capability's response template rendered over `output`, in the locale's sibling when the pack
        has one."""
        written = capability.response_template
        chosen = None if written is None else template_path_for(written, locale, capability.files)
        if chosen is None:
            # A template capability whose template was not stored: a defect of the release, never a blank
            # answer.
            _log.error("render.template_missing", capability=capability.capability_id)
            raise PlatformError("internal.error", details={"reason": "template_missing"})
        variables: dict[str, JsonValue] = {**output, "locale": locale, "timezone": timezone}
        try:
            text = self._env.from_string(capability.files[chosen]).render(**variables)
        except TemplateError as exc:
            # An undefined variable, a refused attribute, a syntax error: the class says which, the message
            # could quote the output, so it is not logged.
            _log.error(
                "render.template_failed", capability=capability.capability_id, error=type(exc).__name__
            )
            raise PlatformError("internal.error", details={"reason": "template_render_failed"}) from None
        return text.strip()


def _own_interpretation(output: Mapping[str, JsonValue]) -> str | None:
    """A tool's own statement of what it ran (02 §5.2): its top-level string `interpretation`, folded to one
    line and cut at 500 characters — copied, never written by a model."""
    value = output.get("interpretation")
    folded = one_line(value, INTERPRETATION_LIMIT) if isinstance(value, str) else ""
    return folded or None


def _interpretation(result: CapabilityResult) -> str | None:
    """A direct tool's result: its own line. An agent's: the lines of the results it cites, in the order it
    cites them, joined with `\\n`; None when none has one (05 §8)."""
    if result.agent is None:
        return _own_interpretation(result.output)
    lines = [line for cited in result.agent.evidence if (line := _own_interpretation(cited.output))]
    return "\n".join(lines) or None


def artifact_kind(data: Mapping[str, JsonValue]) -> Literal["table", "json"]:
    """An artifact's `kind` (02 §5.2): `table` when the data has a top-level `rows` array — the table a result
    is shortened by (05 §8) — else `json`. One rule, whatever made the artifact: an agent's cited result, a
    plan's leaf output or a part of a compound request."""
    return "table" if isinstance(data.get(ROWS), list) else "json"


def answer_misses(capability: CapabilityView, result: CapabilityResult, text: str) -> list[str]:
    """The figures of an agent's answer that none of its cited results holds, when the capability asks for
    numeric grounding (05 §8); empty otherwise. The answer is `text`, the reply's `output.text` — the rendered
    template, or a passthrough output's `answer` (05 §13)."""
    if result.agent is None or not capability.numeric_grounding:
        return []
    return ungrounded_numbers(text, [cited.output for cited in result.agent.evidence])


def cited_artifacts(answer: AgentAnswer) -> list[Artifact]:
    """An agent's cited results as artifacts, each as the tool returned it (05 §8 "Evidence"): what the user
    is shown beside the agent's answer — on the direct path, in a part of a compound request, and for a leaf
    of a plan an agent produced (05 §13)."""
    return [
        Artifact(
            kind=artifact_kind(cited.output),
            title=cited.title,
            capability_id=cited.capability_id,
            output_ref=cited.output_ref,
            data=dict(cited.output),
        )
        for cited in answer.evidence
    ]


def _with_agent_answer(
    output: RequestOutput, capability: CapabilityView, result: CapabilityResult
) -> RequestOutput:
    """The artifacts and warnings of an agent's answer (see the module); the output as it was for anything
    else."""
    answer = result.agent
    if answer is None:
        return output
    artifacts = cited_artifacts(answer)
    warnings = list(output.warnings)
    if answer.stop_reason == "forced_final":
        warnings.append(LIMIT_EXCEEDED)
    if answer_misses(capability, result, output.text):
        warnings.append(UNGROUNDED_NUMBERS)
    return output.model_copy(update={"artifacts": [*output.artifacts, *artifacts], "warnings": warnings})
