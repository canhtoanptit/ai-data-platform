"""The declarative HTTP adapter (05 §9, 08 §5): a tool described by its request and response, no code.

**The request.** The URL comes from `urlTemplate`, whose scheme, host and port are literal (rule SF7) and are
checked again here, after substitution: an argument can never choose where the request goes. A placeholder in
the path or in the template's query string takes the argument's value encoded with
`urllib.parse.quote(value, safe="")`, so `"../admin"` stays one segment (`..%2Fadmin`); a value that would
make a whole segment `.` or `..` is refused, because httpx resolves dot segments. `query`, `headers` and a
JSON `body` are templates over the arguments with **whole-value substitution only**: an entry is either a
literal or exactly `"{name}"` (a dotted path into the arguments), which is replaced by the value, typed; a
placeholder inside other text is refused, never concatenated. An argument that is absent or null leaves its
query parameter, header or body field out. A header value is ASCII and holds no control character.

The idempotency key is sent when the tool declares support — in the header `idempotency.keyHeader`
(`Idempotency-Key` by default) or the body field `idempotency.keyField` — and also when the tool names where
it goes without declaring support: the system of record then keeps it as a reference a `reconcile` look-up
searches by (05 §9). The credential headers step 9 resolved (`api_key`) are added last.

**The response.** 2xx → the JSON body, or the fields `responseMapping` picks out of it by RFC 6901 JSON
Pointer (a pointer that resolves to nothing leaves its field out, and the output schema decides); 404 →
`tool.entity_not_found`; 409 and 422 → `tool.business_rule`; 429 → `tool.rate_limited`; other 4xx →
`tool.upstream_error`; 5xx → `tool.upstream_unavailable`, or `tool.outcome_unknown` for a side-effecting tool
(the egress client has said so already). The body of an answer never enters an error message or its details.

The request goes through `ctx.http` — the egress client — and nothing else.
"""

import json
import math
import re
from collections.abc import Mapping
from typing import Final, cast
from urllib.parse import quote, urlsplit, urlunsplit

from aep.common.errors import PlatformError
from aep.common.types import JsonValue
from aep.registry.views import HttpToolView, ToolView
from aep.sdk.tools import ToolContext, ToolError

__all__ = ["HttpToolAdapter", "build_url", "resolve_pointer"]

_PLACEHOLDER: Final = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\}")
_WHOLE: Final = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\}$")
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")
_BODY_METHODS: Final = frozenset({"POST", "PUT", "PATCH"})
_DEFAULT_KEY_HEADER: Final = "Idempotency-Key"
_MISSING: Final = object()


def _template_error(tool: ToolView, reason: str) -> PlatformError:
    return PlatformError("tool.not_registered", details={"tool": tool.tool_id, "reason": reason})


def _argument_error(reason: str, where: str) -> PlatformError:
    return PlatformError("tool.input_invalid", details={"reason": reason, "where": where})


def _lookup(arguments: Mapping[str, JsonValue], path: str) -> object:
    node: object = arguments
    for part in path.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return _MISSING
        node = node[part]
    return _MISSING if node is None else node


def _scalar_text(value: object, where: str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str | int | float):
        return str(value)
    raise _argument_error("not_a_scalar", where)


def _encode(template: str, arguments: Mapping[str, JsonValue], where: str) -> str:
    def replace(match: re.Match[str]) -> str:
        value = _lookup(arguments, match.group(1))
        if value is _MISSING:
            raise _argument_error("missing", where)
        text = _scalar_text(value, where)
        if not text:
            raise _argument_error("empty", where)
        return quote(text, safe="")

    return _PLACEHOLDER.sub(replace, template)


def build_url(tool: ToolView, template: str, arguments: Mapping[str, JsonValue]) -> str:
    """The URL of the request: arguments in the path and query only, each encoded; the origin literal."""
    parts = urlsplit(template)
    if (
        parts.scheme not in ("http", "https")
        or not parts.netloc
        or "{" in parts.netloc
        or "}" in parts.netloc
    ):
        raise _template_error(tool, "url_template_origin")
    if parts.fragment:
        raise _template_error(tool, "url_template_fragment")
    path = _encode(parts.path, arguments, "path")
    if any(segment in (".", "..") for segment in path.split("/")):
        raise _argument_error("dot_segment", "path")
    query = _encode(parts.query, arguments, "query")
    # The origin is the template's own text: every argument went through `quote`, which leaves no `/`, `?`,
    # `#` or `@` that could end the path early or start another authority.
    return urlunsplit((parts.scheme, parts.netloc, path, query, ""))


def _whole(value: str, arguments: Mapping[str, JsonValue], where: str, tool: ToolView) -> object:
    """A template entry: the argument's value when it is exactly `{name}`, else the literal text."""
    match = _WHOLE.match(value)
    if match is not None:
        return _lookup(arguments, match.group(1))
    if _PLACEHOLDER.search(value):
        raise _template_error(tool, f"{where}_placeholder_not_whole")
    return value


def _body(node: JsonValue, arguments: Mapping[str, JsonValue], tool: ToolView) -> object:
    if isinstance(node, str):
        return _whole(node, arguments, "body", tool)
    if isinstance(node, dict):
        built: dict[str, object] = {}
        for key, item in node.items():
            value = _body(item, arguments, tool)
            if value is not _MISSING:
                built[key] = value
        return built
    if isinstance(node, list):
        items = [_body(item, arguments, tool) for item in node]
        if any(item is _MISSING for item in items):
            raise _argument_error("missing", "body")
        return items
    return node


def resolve_pointer(document: object, pointer: str) -> object:
    """RFC 6901: the value `pointer` names in `document`; `KeyError` when it names nothing."""
    if pointer == "":
        return document
    if not pointer.startswith("/"):
        raise KeyError(pointer)
    node = document
    for raw in pointer[1:].split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict):
            if token not in node:
                raise KeyError(pointer)
            node = node[token]
        elif isinstance(node, list):
            if not token.isdigit() or (len(token) > 1 and token.startswith("0")) or int(token) >= len(node):
                raise KeyError(pointer)
            node = node[int(token)]
        else:
            raise KeyError(pointer)
    return node


def _refuse_constant(name: str) -> object:
    raise ValueError(name)


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):  # `1e999` is valid JSON and parses to infinity, which nothing can store
        raise ValueError("not finite")
    return value


def _parse_json(content: bytes) -> object:
    # NaN and Infinity are not JSON and could not be stored, nor a number too large to be finite; a body
    # nested past the parser's depth is refused.
    try:
        return json.loads(content, parse_constant=_refuse_constant, parse_float=_finite_float)
    except (ValueError, RecursionError, UnicodeDecodeError):
        raise PlatformError("tool.output_invalid", details={"reason": "not_json"}) from None


_STATUS_ERRORS: Final[Mapping[int, tuple[str, str]]] = {
    404: ("tool.entity_not_found", "The system the tool calls did not find what was asked for."),
    409: ("tool.business_rule", "The system the tool calls refused the operation."),
    422: ("tool.business_rule", "The system the tool calls refused the operation."),
    429: ("tool.rate_limited", "The system the tool calls is limiting requests; try again later."),
}


def _status_error(tool: ToolView, status: int) -> ToolError:
    if status in _STATUS_ERRORS:
        code, message = _STATUS_ERRORS[status]
    elif 400 <= status < 500:
        code, message = "tool.upstream_error", "The system the tool calls refused the request."
    elif status >= 500 and tool.side_effect:
        code, message = (
            "tool.outcome_unknown",
            "The system the tool calls failed; the action may have happened.",
        )
    elif status >= 500:
        code, message = "tool.upstream_unavailable", "The system the tool calls is not available."
    else:
        code, message = (
            "tool.upstream_error",
            "The system the tool calls gave an answer that is not a result.",
        )
    return ToolError(code, message, details={"status": status})


class HttpToolAdapter:
    async def run(
        self, tool: ToolView, arguments: Mapping[str, JsonValue], tool_ctx: ToolContext
    ) -> dict[str, JsonValue]:
        spec = tool.http
        if tool.implementation_type != "http" or spec is None:
            raise _template_error(tool, "not_http")
        method = spec.method.upper()
        url = build_url(tool, spec.url_template, arguments)
        params = self._params(tool, spec, arguments)
        headers = self._headers(tool, spec, arguments)
        body = self._request_body(tool, spec, arguments)
        if body is None and tool.idempotency_key_field and method in _BODY_METHODS:
            body = {}
        self._idempotency(tool, method, headers, body, tool_ctx.idempotency_key)
        headers.update(getattr(tool_ctx, "connector_headers", {}))
        response = await tool_ctx.http.request(
            method,
            url,
            params=params or None,
            headers=headers,
            json=body if method in _BODY_METHODS and body is not None else None,
        )
        if not 200 <= response.status_code < 300:
            raise _status_error(tool, response.status_code)
        document = _parse_json(response.content)
        if not spec.response_mapping:
            if not isinstance(document, dict):
                raise PlatformError("tool.output_invalid", details={"reason": "not_an_object"})
            return cast(dict[str, JsonValue], document)
        output: dict[str, JsonValue] = {}
        for field, pointer in spec.response_mapping.items():
            try:
                output[field] = cast(JsonValue, resolve_pointer(document, pointer))
            except KeyError:
                continue
        return output

    def _params(
        self, tool: ToolView, spec: HttpToolView, arguments: Mapping[str, JsonValue]
    ) -> list[tuple[str, str | int | float | bool | None]]:
        params: list[tuple[str, str | int | float | bool | None]] = []
        for name, template in spec.query.items():
            value = _whole(template, arguments, "query", tool)
            if value is _MISSING:
                continue
            values = value if isinstance(value, list) else [value]
            params += [(name, _scalar_text(v, "query")) for v in values]
        return params

    def _headers(
        self, tool: ToolView, spec: HttpToolView, arguments: Mapping[str, JsonValue]
    ) -> dict[str, str]:
        headers: dict[str, str] = {}
        for name, template in spec.headers.items():
            value = _whole(template, arguments, "headers", tool)
            if value is _MISSING:
                continue
            text = _scalar_text(value, "headers")
            if _CONTROL.search(text):
                raise _argument_error("control_character", "headers")
            # Refused here rather than by httpx while it builds the request, where the failure would look
            # like one after sending, and a write's outcome would be reported unknown when nothing left.
            if not text.isascii():
                raise _argument_error("not_ascii", "headers")
            headers[name] = text
        return headers

    def _request_body(
        self, tool: ToolView, spec: HttpToolView, arguments: Mapping[str, JsonValue]
    ) -> dict[str, object] | None:
        if spec.body is None:
            return None
        built = _body(spec.body, arguments, tool)
        assert isinstance(built, dict)
        return built

    def _idempotency(
        self, tool: ToolView, method: str, headers: dict[str, str], body: dict[str, object] | None, key: str
    ) -> None:
        field, header = tool.idempotency_key_field, tool.idempotency_key_header
        if not (tool.idempotency_supported or field or header):
            return
        if field and method in _BODY_METHODS and body is not None:
            body[field] = key
        else:
            headers[header or _DEFAULT_KEY_HEADER] = key
