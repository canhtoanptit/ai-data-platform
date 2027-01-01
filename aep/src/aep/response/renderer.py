"""`ResponseRenderer`: the answer to a request, worded without a model when a template will do (05 §13).

`template` renders the validated output through a sandboxed Jinja environment with no globals and strict
undefined; `passthrough` hands the output over as `data` and says nothing; `llm_summary` needs the model
gateway and arrives with WP-4.3, so until then it is `capability.unavailable`.

The template's text is read from what the registry stored with the capability (`CapabilityView.files`, 08
§2.1), never from the pack's directory — serving a request opens no pack file (00-plan rule 17). The one that
is shown is the written path's locale sibling for the primary subtag of the request's locale when the pack
has one, else the written one (English).

What this module does not do yet: every interpolated value is printed as it is, where 05 §13 has a `finalize`
that escapes it for Markdown and a `url` filter, and the `output` stage of 02 §20.1 does not run over the
finished text. Both are WP-6.8's, which moves `template_environment` to `aep.common.templates`; this module
keeps one function that builds the environment so that the move is one line.
"""

from collections.abc import Mapping
from typing import Final

import structlog
from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment

from aep.common.capabilities import CapabilityResult
from aep.common.errors import PlatformError
from aep.common.request_models import RequestOutput
from aep.common.types import JsonValue, RequestContext
from aep.registry.views import CapabilityView

__all__ = ["ResponseRenderer", "template_environment", "template_path_for"]

_log = structlog.get_logger(__name__)

_FALLBACK_LOCALE: Final = "en"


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
        mode = capability.response_mode
        if mode == "template":
            return self._template(capability, result, ctx)
        if mode == "passthrough":
            return RequestOutput(text="", data=dict(result.output), interpretation=_interpretation(result))
        # `llm_summary`: one model call over the output as marked data, WP-4.3.
        raise PlatformError("capability.unavailable", details={"reason": "response_mode_not_available"})

    def _template(
        self, capability: CapabilityView, result: CapabilityResult, ctx: RequestContext
    ) -> RequestOutput:
        written = capability.response_template
        chosen = None if written is None else template_path_for(written, ctx.locale, capability.files)
        if chosen is None:
            # A template capability whose template was not stored: a defect of the release, never a blank
            # answer.
            _log.error("render.template_missing", capability=capability.capability_id)
            raise PlatformError("internal.error", details={"reason": "template_missing"})
        variables: dict[str, JsonValue] = {**result.output, "locale": ctx.locale, "timezone": ctx.timezone}
        try:
            text = self._env.from_string(capability.files[chosen]).render(**variables)
        except TemplateError as exc:
            # An undefined variable, a refused attribute, a syntax error: the class says which, the message
            # could quote the output, so it is not logged.
            _log.error(
                "render.template_failed", capability=capability.capability_id, error=type(exc).__name__
            )
            raise PlatformError("internal.error", details={"reason": "template_render_failed"}) from None
        return RequestOutput(
            text=text.strip(), data=dict(result.output), interpretation=_interpretation(result)
        )


def _interpretation(result: CapabilityResult) -> str | None:
    """A tool's own one-line statement of what it ran (02 §5.2): copied when the output has one, never
    written by a model."""
    value = result.output.get("interpretation")
    return value if isinstance(value, str) and value else None
