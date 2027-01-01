"""What a request body may contain, decided in one place for every route (02 §5).

- **Numbers.** JSON is parsed by `strict_loads`: `NaN`, `Infinity` and `-Infinity`, a literal that overflows
  to infinity (`1e999`) and an integer outside the signed 64-bit range are refused before any model sees the
  body — `422 request.invalid`, like any other body that is not valid JSON. Python's own parser accepts all
  of them, and each one used to travel on to a hash, a database column or a comparison and answer `500`.
- **No coercion.** A request body model derives from `StrictBody`, which validates strictly: a JSON string
  is never a boolean or a number, nor a number a boolean (`{"enabled": "yes"}` is `422`, not `true`). A
  structural test walks the routes and fails for a body model with a lax `bool`, `int` or `float`.

Every router is an `APIRouter(route_class=StrictJsonRoute)`; the structural test checks that too.
"""

import json
from collections.abc import Callable, Coroutine
from typing import Any, Final

from fastapi import Request, Response
from fastapi.routing import APIRoute
from pydantic import ConfigDict

from aep.common.types import ContractModel

INT64_MIN: Final = -(2**63)
INT64_MAX: Final = 2**63 - 1


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON number this API accepts")


def _finite(text: str) -> float:
    value = float(text)
    if value in (float("inf"), float("-inf")):
        raise ValueError("a number too large to represent")
    return value


def _int64(text: str) -> int:
    value = int(text)
    if not INT64_MIN <= value <= INT64_MAX:
        raise ValueError("an integer outside the signed 64-bit range")
    return value


def strict_loads(raw: bytes | str) -> Any:
    """JSON as this API accepts it; anything else raises `json.JSONDecodeError`, which FastAPI answers as an
    invalid body (`422 request.invalid`)."""
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    try:
        return json.loads(text, parse_constant=_no_constant, parse_float=_finite, parse_int=_int64)
    except ValueError as exc:
        if isinstance(exc, json.JSONDecodeError):
            raise
        raise json.JSONDecodeError(str(exc), text, 0) from None


class StrictJsonRequest(Request):
    async def json(self) -> Any:
        if not hasattr(self, "_json"):
            self._json = strict_loads(await self.body())
        return self._json


class StrictJsonRoute(APIRoute):
    """A route whose JSON body is parsed by `strict_loads`."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def strict(request: Request) -> Response:
            return await handler(StrictJsonRequest(request.scope, request.receive))

        return strict


class StrictBody(ContractModel):
    """The base of every request body model: unknown fields refused, nothing coerced."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
