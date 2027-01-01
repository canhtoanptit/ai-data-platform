"""The templates a pack ships, found in one place for the rules that render or scan them (C8, C13)."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment

from aep.registry.loader import normalise, unsafe_reason
from aep.registry.rules.context import RuleEnv
from aep.registry.rules.schemautil import example


@dataclass(frozen=True)
class TemplateSource:
    file: str
    path: str
    text: str
    context: Any  # an example object generated from the schema the template renders against


def _file_text(env: RuleEnv, rel: str | None) -> str | None:
    if not rel or unsafe_reason(rel) is not None:
        return None
    return env.ix.bundle.texts.get(normalise(rel))


def template_sources(env: RuleEnv) -> Iterator[TemplateSource]:
    """Response and approval templates (files), consequences and proposal summaries (inline)."""
    ix = env.ix
    for cap in ix.caps.values():
        in_schema, out_schema = ix.cap_schemas(cap)
        in_ctx = example(in_schema, in_schema) if in_schema is not None else {}
        out_ctx = example(out_schema, out_schema) if out_schema is not None else {}
        spec = cap.spec
        text = _file_text(env, spec.response.template)
        if text is not None:
            yield TemplateSource(cap.file, "/spec/response/template", text, out_ctx)
        text = _file_text(env, spec.approval.summary_template)
        if text is not None:
            yield TemplateSource(cap.file, "/spec/approval/summaryTemplate", text, in_ctx)
        for n, line in enumerate(spec.approval.consequences):
            yield TemplateSource(cap.file, f"/spec/approval/consequences/{n}", line, in_ctx)
        if spec.proposal and spec.proposal.summary_template:
            yield TemplateSource(
                cap.file, "/spec/proposal/summaryTemplate", spec.proposal.summary_template, in_ctx
            )


def sandbox() -> SandboxedEnvironment:
    """No globals, undefined is an error. The `url` filter exists so a template that uses it renders; what
    it does at run time (02 §20.4) is not this rule's business."""
    env = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False)
    env.globals.clear()
    env.filters["url"] = lambda value: str(value)
    return env
