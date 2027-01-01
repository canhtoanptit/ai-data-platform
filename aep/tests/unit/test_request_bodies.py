"""What a request body may contain (02 §5, D4 and D5), and what a refusal may tell (02 §4.1, D11).

The structural tests walk every router the application includes, so a later work package that adds a route
with a lax body model, or a router without the strict route class, fails here.
"""

import json
import types
import typing
from typing import Any, get_args, get_origin

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from aep.api.body import INT64_MAX, INT64_MIN, StrictJsonRoute, strict_loads
from aep.api.errors import install_error_handlers
from aep.api.routers import admin, capabilities, conversations, health, me, registry, requests
from aep.common.errors import PlatformError

pytestmark = pytest.mark.unit

ROUTERS = (
    admin.router,
    capabilities.router,
    conversations.router,
    health.router,
    me.router,
    registry.router,
    requests.router,
)
SCALARS = (bool, int, float)


def test_strict_loads_refuses_what_python_would_accept() -> None:
    for text in ('{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}', '{"a": 1e999}', '{"a": -1e999}',
                 f'{{"a": {INT64_MAX + 1}}}', f'{{"a": {INT64_MIN - 1}}}', "[NaN]"):  # fmt: skip
        with pytest.raises(json.JSONDecodeError):
            strict_loads(text)
    assert strict_loads(f'{{"a": {INT64_MAX}, "b": {INT64_MIN}, "c": 1.5e300, "d": -0.0}}') == {
        "a": INT64_MAX,
        "b": INT64_MIN,
        "c": 1.5e300,
        "d": -0.0,
    }
    assert strict_loads(b'{"text": "NaN"}') == {"text": "NaN"}  # a string is a string


def _routes() -> list[APIRoute]:
    return [route for router in ROUTERS for route in router.routes if isinstance(route, APIRoute)]


def test_every_route_parses_json_strictly() -> None:
    routes = _routes()
    assert routes and all(isinstance(route, StrictJsonRoute) for route in routes)
    for router in ROUTERS:
        assert router.route_class is StrictJsonRoute


def _models(annotation: Any) -> list[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    return [m for arg in get_args(annotation) for m in _models(arg)]


def _lax_scalars(model: type[BaseModel], seen: set[type[BaseModel]]) -> list[str]:
    """The fields of `model` (and of the models it nests) that would coerce: a `bool`, `int` or `float`
    validated without strict mode."""
    if model in seen:
        return []
    seen.add(model)
    found: list[str] = []
    strict_model = bool(model.model_config.get("strict"))
    for name, field in model.model_fields.items():
        if _scalar(field.annotation) and not strict_model and not _strict_field(field):
            found.append(f"{model.__name__}.{name}")
        for nested in _models(field.annotation):
            found += _lax_scalars(nested, seen)
    return found


def _scalar(annotation: Any) -> bool:
    if annotation in SCALARS:
        return True
    origin = get_origin(annotation)
    if origin in (typing.Union, types.UnionType, list, tuple, set, frozenset, dict, typing.Annotated):
        return any(_scalar(arg) for arg in get_args(annotation))
    return False


def _strict_field(field: FieldInfo) -> bool:
    return any(getattr(m, "strict", False) for m in field.metadata)


def test_no_request_body_model_coerces() -> None:
    lax: list[str] = []
    bodies = 0
    for route in _routes():
        if route.body_field is None:
            continue
        for model in _models(route.body_field.field_info.annotation):
            bodies += 1
            lax += _lax_scalars(model, set())
    assert bodies >= 8 and lax == [], lax


def test_the_walk_finds_a_lax_field() -> None:
    class Lax(BaseModel):
        enabled: bool
        count: int | None = None

    assert _lax_scalars(Lax, set()) == ["Lax.enabled", "Lax.count"]


async def test_a_problem_body_carries_only_the_listed_details() -> None:
    """D11: besides `reason`, only `cause`, `problems` and `fields`, and only on the three codes that carry a
    reason; any other key of `details` stays on the server."""
    app = FastAPI()
    install_error_handlers(app)
    details: dict[str, Any] = {
        "reason": "superseded",
        "cause": "stale",
        "problems": [{"rule": 1, "reason": "stale", "message": "server text", "code": "conflict.state"}] * 25,
        "fields": ["approvals.authz_window_seconds", 7],
        "subject_id": "656e97a8",
        "status": "applied",
        "permission": "platform.access.admin",
    }

    @app.get("/conflict")
    async def conflict() -> None:
        raise PlatformError("conflict.state", details=details)

    @app.get("/unavailable")
    async def unavailable() -> None:
        raise PlatformError("policy.unavailable", details=details)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        body = (await client.get("/conflict")).json()
        other = (await client.get("/unavailable")).json()
    assert body["reason"] == "superseded" and body["cause"] == "stale"
    assert len(body["problems"]) == 20 and body["problems"][0] == {"rule": 1, "reason": "stale"}
    assert body["fields"] == ["approvals.authz_window_seconds"]
    assert not {"subject_id", "permission"} & set(body) and body["status"] == 409
    assert not {"reason", "cause", "problems", "fields", "subject_id"} & set(other)
