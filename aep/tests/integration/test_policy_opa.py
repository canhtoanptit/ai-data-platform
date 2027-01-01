"""The policy decision point against the real OPA of the stack (WP-3.1), recording in `aep_test`.

OPA serves `aep/policies/build` — `make aep-policies` builds it; `make aep-up` runs that first — at
`AEP_OPA_URL` (default http://localhost:8181). The fail-closed cases use stand-ins for a broken engine — a
port nothing listens on, a server that never answers, answers that are not decisions — and never touch the
OPA container.
"""

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from aep.api.deps import CtxDep
from aep.common.errors import PlatformError
from aep.policies.bundle import build_bundle, packs_with_policies
from aep.policies.models import PolicyDecision, PolicyInput
from aep.policies.opa import DECISION_PATH, OpaPolicyDecisionPoint
from aep.policies.resources import capability_resource, owned_resource, tenant_resource
from aep.policies.service import DatabaseDecisionRecorder, PolicyService, input_hash
from aep.policies.static import StaticPolicyDecisionPoint, evaluate_document, input_whole
from aep.runtime.container import Container
from tests.conftest import TokenHeaders
from tests.support.context import make_ctx
from tests.support.db import admin_conn, count
from tests.support.determinism import FixedClock
from tests.support.policy_cases import CASES, INVALID_CASES, PACK_CASES, SAMPLE_PACK, Case
from tests.support.policy_generated import generated
from tests.support.registry import copy_packs
from tests.support.tokens import TokenFactory, bearer

pytestmark = pytest.mark.integration

AEP = Path(__file__).resolve().parents[2]
BUILD = AEP / "policies" / "build"
NOWHERE = "http://127.0.0.1:1"
KB_SYNC = "d27dcdcb-af9c-4071-a683-792cdfc145f7"


def built_revision() -> str:
    match = re.search(
        r'^revision := "([^"]+)"$', (BUILD / "meta.rego").read_text(encoding="utf-8"), re.MULTILINE
    )
    assert match is not None, "no bundle built: run make aep-policies"
    return match.group(1)


class Weather:
    capability_id = "weather.current.read"
    version = "1.0.0"
    pack_id = "sample_pack"
    domain = "sample"
    permission = "weather.read"
    execution_type = "tool"
    risk_tier = "R1"
    side_effect = False
    external_communication = False
    approval_mode = "policy"
    confirmation_mode = "auto"
    classification = "internal"
    residency = "any"
    status = "active"


def opa(
    container: Container, url: str | None = None, timeout_ms: int | None = None
) -> OpaPolicyDecisionPoint:
    settings = container.settings
    return OpaPolicyDecisionPoint(
        url or settings.opa_url, container.http, timeout_ms=timeout_ms or settings.policy_timeout_ms
    )


async def decisions(where: str = "true", *params: object) -> list[tuple[Any, ...]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select decision_id, tenant_id, subject_id, action, resource_type, resource_id, allow, reasons,"
            " obligations, policy_revision, input_hash, input, latency_ms from runtime.policy_decisions"
            f" where {where}"
            " order by created_at, decision_id",
            params,
        )
        return list(await cursor.fetchall())


async def evaluated_events() -> list[tuple[Any, ...]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select tenant_id, outcome, policy_decision_id, details from audit.audit_events"
            " where event_type = 'policy.evaluated' order by seq"
        )
        return list(await cursor.fetchall())


async def test_allow_roundtrip(container: Container) -> None:
    allowed = next(c for c in CASES if c.name == "allow")
    decision = await opa(container).evaluate(PolicyInput.model_validate(allowed.document))
    assert (decision.allow, decision.reasons) == (True, ["ok"])
    assert decision.policy_revision == built_revision() == await opa(container).revision()
    meta = await opa(container).meta()
    assert meta.revision == built_revision() and "sample_pack" in meta.pack_policies


# --- fail closed: six ways for the engine not to give a decision --------------------------------------------


async def _silent_server() -> tuple[asyncio.Server, int]:
    """Accepts a connection and never answers."""

    async def hold(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(30)
        writer.close()

    server = await asyncio.start_server(hold, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def _answering(status: int, body: bytes) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(status, content=body))
    )


ANSWERS: dict[str, tuple[int, bytes]] = {
    "non-200": (500, b'{"code": "internal_error"}'),
    "not json": (200, b"<html>maintenance</html>"),
    "no result": (200, b"{}"),  # what OPA answers when the rule is undefined
    "invalid result": (200, json.dumps({"result": {"allow": "yes", "reasons": []}}).encode()),
}


@pytest.mark.parametrize("mode", ["timeout", "connection error", *ANSWERS])
async def test_policy_fail_closed(container: Container, mode: str) -> None:
    request = PolicyInput.model_validate(next(c for c in CASES if c.name == "allow").document)
    server = None
    answering = None
    if mode == "timeout":
        server, port = await _silent_server()
        point = OpaPolicyDecisionPoint(f"http://127.0.0.1:{port}", container.http, timeout_ms=200)
    elif mode == "connection error":
        point = OpaPolicyDecisionPoint(NOWHERE, container.http, timeout_ms=500)
    else:
        answering = _answering(*ANSWERS[mode])
        point = OpaPolicyDecisionPoint("http://opa.invalid", answering, timeout_ms=500)
    try:
        with pytest.raises(PlatformError) as refused:
            await point.evaluate(request)
        assert refused.value.code == "policy.unavailable"
        with pytest.raises(PlatformError):
            await point.revision()
    finally:
        if server is not None:
            server.close()
        if answering is not None:
            await answering.aclose()


async def test_an_allow_without_ok_is_not_a_decision(container: Container) -> None:
    """`allow` and `reasons` must agree: an engine saying allow with a denial reason gives no decision."""
    body = json.dumps(
        {
            "result": {
                "allow": True,
                "reasons": ["permission.missing"],
                "obligations": {
                    "require_approval": {
                        "required": False,
                        "approver_principals": [],
                        "min_approvals": 1,
                        "expires_in_seconds": 86400,
                        "rule": "risk.approval_required",
                    },
                    "require_confirmation": {"required": False, "rule": "confirmation.required"},
                    "redact_fields": [],
                    "max_rows": None,
                    "log_level": "metadata_only",
                },
                "policy_revision": "r",
            }
        }
    ).encode()
    async with _answering(200, body) as answering:
        point = OpaPolicyDecisionPoint("http://opa.invalid", answering, timeout_ms=500)
        with pytest.raises(PlatformError) as refused:
            await point.evaluate(PolicyInput.model_validate(CASES[0].document))
    assert refused.value.code == "policy.unavailable"


# --- recording ----------------------------------------------------------------------------------------------


async def test_decision_is_stored_with_input_hash(container: Container) -> None:
    ctx = make_ctx("alice")
    decision = await container.policy.authorize(
        "capability.invoke", capability_resource(Weather(), enabled=True, reaches_outside=False), ctx
    )
    (
        (
            decision_id,
            tenant,
            subject,
            action,
            kind,
            resource_id,
            allow,
            reasons,
            obligations,
            revision,
            digest,
            stored,
            ms,
        ),
    ) = await decisions()
    assert decision_id == decision.decision_id and decision_id.startswith("pdn_")
    assert (tenant, subject, action, kind, resource_id) == (
        "acme",
        ctx.principal.subject_id,
        "capability.invoke",
        "capability",
        "weather.current.read",
    )
    assert (allow, reasons, revision) == (decision.allow, decision.reasons, built_revision())
    assert obligations["require_approval"]["required"] is False
    assert stored is not None and digest == input_hash(stored)
    assert stored["subject"]["tenant_id"] == "acme" and stored["action"] == {"name": "capability.invoke"}
    assert isinstance(ms, int) and ms >= 0


def _service(container: Container, **settings: Any) -> PolicyService:
    async def residency(_tenant: str) -> str:
        return "any"

    return PolicyService(
        opa(container),
        DatabaseDecisionRecorder(container.engines, container.audit),
        container.permissions,
        residency,
        container.settings.model_copy(update=settings),
        container.clock,
    )


async def test_input_not_stored_when_retention_is_zero(container: Container) -> None:
    await _service(container, policy_input_retention_days=0).authorize(
        "capability.invoke",
        capability_resource(Weather(), enabled=True, reaches_outside=False),
        make_ctx("alice"),
    )
    ((*_, digest, stored, _ms),) = await decisions()
    assert stored is None and re.fullmatch(r"[0-9a-f]{64}", digest)


async def test_check_stores_nothing(container: Container) -> None:
    """`check` (02 §12.5): the same question, nothing stored, nothing audited — counted as a check."""
    from aep.observability import counters

    ctx = make_ctx("dave")  # holds no permission in acme's pack: a denial, which a decision would audit
    before = counters.value("aep_policy_checks_total", action="capability.invoke", allow="false")
    answer = await container.policy.check(
        "capability.invoke", capability_resource(Weather(), enabled=True, reaches_outside=False), ctx
    )
    assert answer.allow is False and answer.decision_id is None and answer.reasons == ["permission.missing"]
    assert await decisions() == [] and await evaluated_events() == []
    assert counters.value("aep_policy_checks_total", action="capability.invoke", allow="false") == before + 1


async def test_listing_capabilities_stores_no_decision(
    container: Container, client: httpx.AsyncClient, token_headers: TokenHeaders, tmp_path: Path
) -> None:
    """A list is filtered by checks: no row, no audit event, whoever lists and whatever they may not use. The
    read of one capability by id is a decision, and is stored."""
    from tests.support.registry import install_packs

    await install_packs(container.registry, tmp_path, "valid_minimal")
    await container.registry.installer.enable("acme", "valid_minimal", "system:test")
    for user in ("alice", "carol", "frank"):
        listed = await client.get("/v1/capabilities", headers=token_headers(user))
        assert listed.status_code == 200, listed.text
        assert [c["capability_id"] for c in listed.json()] == ["weather.current.read"]
    agents = await client.get("/v1/agents", headers=token_headers("alice"))
    assert agents.status_code == 200
    assert await decisions() == [] and await evaluated_events() == []
    one = await client.get("/v1/capabilities/weather.current.read", headers=token_headers("alice"))
    assert one.status_code == 200
    ((_id, tenant, _subject, action, _kind, resource_id, allow, *_rest),) = await decisions()
    assert (tenant, action, resource_id, allow) == ("acme", "capability.invoke", "weather.current.read", True)


async def test_platform_denial_is_recorded_like_any_other(container: Container) -> None:
    ctx = make_ctx("alice")
    decision = await container.policy.record_platform_denial(
        "capability.invoke",
        capability_resource(Weather(), enabled=True, reaches_outside=False),
        ctx,
        "subject.locked",
    )
    ((decision_id, tenant, *_rest),) = rows = await decisions()
    assert (rows[0][6], rows[0][7]) == (False, ["subject.locked"])
    assert decision_id == decision.decision_id and tenant == "acme"
    ((event_tenant, outcome, event_decision, details),) = await evaluated_events()
    assert (event_tenant, outcome, event_decision) == ("acme", "denied", decision_id)
    assert details["reasons"] == ["subject.locked"] and details["action"] == "capability.invoke"
    with pytest.raises(ValueError, match="not a reason the platform decides"):
        await container.policy.record_platform_denial(
            "capability.invoke",
            capability_resource(Weather(), enabled=True, reaches_outside=False),
            ctx,
            "permission.missing",
        )


async def test_denial_is_audited_and_allow_is_not(container: Container) -> None:
    alice = make_ctx("alice")
    # alice reads her own request: allowed, in the table only
    await container.policy.authorize(
        "request.read", owned_resource("request", "req_1", "acme", alice.principal.subject_id), alice
    )
    assert len(await decisions()) == 1 and await evaluated_events() == []
    refused = await container.policy.authorize(
        "request.read", owned_resource("request", "req_2", "acme", "u-bob"), alice
    )
    assert refused.reasons == ["owner.mismatch"]
    ((tenant, outcome, decision_id, details),) = await evaluated_events()
    assert (tenant, outcome, decision_id) == ("acme", "denied", refused.decision_id)
    # identifiers and codes, never the input
    assert set(details) == {
        "decision_id",
        "action",
        "allow",
        "reasons",
        "policy_revision",
        "approval_required",
        "confirmation_required",
    }


async def test_service_identity_is_refused_administration_with_its_reason(
    client: httpx.AsyncClient, tokens: TokenFactory
) -> None:
    """S72, the administration half: bindings of the administrative permissions written straight into the
    database for `service:kb-sync-acme` change nothing — the engine refuses it, `service.not_permitted`."""
    async with admin_conn() as conn:
        for permission in ("platform.access.admin", "platform.tenant.admin", "platform.subjects.lock"):
            await conn.execute(
                "insert into control.role_bindings (tenant_id, principal, permission, source, changed_by)"
                " values ('acme', 'service:kb-sync-acme', %s, 'tenant_admin', 'sub:test')",
                [permission],
            )
    machine = bearer(tokens.mint_service("kb-sync-acme", roles=[]))
    calls: list[tuple[str, str, dict[str, Any] | None, dict[str, str]]] = [
        ("GET", "/v1/admin/tenants/acme/role-bindings", None, {}),
        (
            "POST",
            "/v1/admin/tenants/acme/role-bindings",
            {
                "base_version": 1,
                "add": [{"principal": "role:hr_staff", "permission": "platform.insights.read"}],
            },
            {},
        ),
        ("GET", "/v1/admin/tenants/acme/settings", None, {}),
        ("PATCH", "/v1/admin/tenants/acme/settings", {"default_locale": "de"}, {"If-Match": "1"}),
        # Held changes are read under `admin_change.read`, which a machine is refused (02 §12.3).
        ("GET", "/v1/admin/changes", None, {}),
        ("GET", "/v1/admin/changes/chg_00000000000000000000000001", None, {}),
    ]
    for method, path, body, extra in calls:
        response = await client.request(method, path, headers={**machine, **extra}, json=body)
        assert (response.status_code, response.json()["code"], response.json()["reason"]) == (
            403,
            "policy.denied",
            "service.not_permitted",
        ), (method, path, response.text)
        assert "decision_id" not in response.text and "permission.missing" not in response.text
    stored = await decisions("subject_id = %s", KB_SYNC)
    # Each route's refusal asks its action on the caller's own tenant; the second route with the same action
    # repeats the first refusal and is folded into it (02 §12.5): one row per action.
    assert sorted((row[3], "service.not_permitted" in row[7], row[6]) for row in stored) == [
        ("access.admin", True, False),
        ("admin_change.read", True, False),
        ("tenant.admin", True, False),
    ]
    assert all(row[1] == "acme" and row[4] == "tenant" for row in stored)


# --- nothing to decide; a repeated denial is folded (02 §12.5) ---------------------------------------------


async def test_probing_unknown_ids_writes_nothing(
    client: httpx.AsyncClient, token_headers: TokenHeaders
) -> None:
    """An id that names nothing in the caller's tenant is a plain `404`: no decision, no audit event —
    however often it is asked, for a request, a conversation, its messages or its deletion."""
    headers = token_headers("alice")
    unknown_conversation = "/v1/conversations/conv_00000000000000000000000001"
    for _ in range(15):
        for method, path in (
            ("GET", unknown_conversation),
            ("GET", f"{unknown_conversation}/messages"),
            ("DELETE", unknown_conversation),
            ("GET", "/v1/requests/req_00000000000000000000000001"),
        ):
            response = await client.request(method, path, headers=headers)
            assert response.status_code == 404 and response.json()["code"] == "resource.not_found", path
    assert await decisions() == [] and await evaluated_events() == []


async def test_repeated_refusals_on_an_admin_route_write_one_row(
    container: Container, client: httpx.AsyncClient, token_headers: TokenHeaders, clock: FixedClock
) -> None:
    """Sixty refused reads of an administrative route: one stored decision and one `policy.evaluated` event
    at once; when the window closes, one more event with the first decision's id and `repeats = 59`."""
    headers = token_headers("alice")
    for _ in range(60):
        refused = await client.get("/v1/admin/tenants/acme/role-bindings", headers=headers)
        assert refused.status_code == 403 and refused.json()["code"] == "policy.denied"
    [row] = await decisions("action = 'access.admin'")
    first = row[0]
    assert row[6] is False and "permission.missing" in row[7]
    [(tenant, outcome, decision_id, details)] = await evaluated_events()
    assert (tenant, outcome, decision_id) == ("acme", "denied", first) and "repeats" not in details
    clock.advance(seconds=60)
    container.policy_denials.flush_due()
    await container.policy_denials.drain()
    events = await evaluated_events()
    assert len(events) == 2 and len(await decisions()) == 1
    (_, outcome, decision_id, details) = events[1]
    assert (outcome, decision_id, details["decision_id"], details["repeats"]) == ("denied", first, first, 59)


# --- static and OPA -----------------------------------------------------------------------------------------


def _compared(d: PolicyDecision) -> tuple[Any, ...]:
    return (
        d.allow,
        d.reasons,
        d.obligations.require_approval.model_dump(),
        d.obligations.require_confirmation.required,
    )


async def raw_decision(container: Container, document: object) -> dict[str, Any]:
    """OPA's decision for a document as it is — one the platform could not build, a query by hand can."""
    response = await container.http.post(
        container.settings.opa_url + DECISION_PATH, json={"input": document}, timeout=10
    )
    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()["result"]
    return result


def _not_whole_agrees(ours: PolicyDecision, theirs: dict[str, Any]) -> bool:
    """For an input that is not whole the static engine stops at `input.invalid` (and `action.unknown`);
    OPA evaluates the rest too and may add reasons a rule can still read."""
    return (
        ours.allow is False
        and "input.invalid" in ours.reasons
        and theirs.get("allow") is False
        and "input.invalid" in theirs.get("reasons", [])
        and set(ours.reasons) <= set(theirs["reasons"])
    )


async def test_static_and_opa_agree(container: Container) -> None:
    """Every case, through both engines: for a whole input the same `allow`, `reasons` and obligations; for
    one that is not whole, both deny with `input.invalid` and OPA's reasons hold the static's. The bundle
    holds the sample pack's rule, so the static engine is given its rendering (`SAMPLE_PACK`)."""
    cases: list[Case] = CASES + PACK_CASES
    assert len(cases) >= 40 and len(INVALID_CASES) >= 15
    for action in ("quality.review", "quality.read", "request.inspect"):
        outcomes = {c.reasons == ["ok"] for c in cases if c.document["action"] == {"name": action}}  # type: ignore[comparison-overlap]
        assert outcomes == {True, False}, action
    static = StaticPolicyDecisionPoint(env="test", packs=SAMPLE_PACK)
    point = opa(container)
    differ = []
    for case in cases:
        request = PolicyInput.model_validate(case.document)
        ours, theirs = await static.evaluate(request), await point.evaluate(request)
        if _compared(ours) != _compared(theirs):
            differ.append((case.name, [_compared(ours), _compared(theirs)]))
        assert theirs.reasons == case.reasons, case.name
    for case in INVALID_CASES:
        ours = evaluate_document(case.document, packs=SAMPLE_PACK)
        raw = await raw_decision(container, case.document)
        assert ours.reasons == case.reasons, case.name
        if not _not_whole_agrees(ours, raw):
            differ.append((case.name, [ours.reasons, raw.get("reasons")]))
    assert differ == []


async def test_static_and_opa_agree_on_generated_inputs(container: Container) -> None:
    """A thousand and more inputs drawn with a fixed seed from pools of the values the rules compare, about
    one in ten not whole (tests/support/policy_generated.py). A difference prints the document."""
    documents = list(generated())
    assert len(documents) >= 1000
    broken = sum(1 for _, d in documents if not input_whole(d))
    assert 0.05 * len(documents) < broken < 0.2 * len(documents), broken
    gate = asyncio.Semaphore(16)

    async def ask(document: dict[str, Any]) -> dict[str, Any]:
        async with gate:
            return await raw_decision(container, document)

    answers = await asyncio.gather(*(ask(d) for _, d in documents))
    differ: list[tuple[str, dict[str, Any], object]] = []
    reasons_seen: set[str] = set()
    raised = {"approval": set(), "confirmation": set()}
    for (how, document), raw in zip(documents, answers, strict=True):
        ours = evaluate_document(document, packs=SAMPLE_PACK)
        reasons_seen |= set(raw.get("reasons", []))
        if input_whole(document):
            theirs = PolicyDecision.model_validate(raw, strict=True)
            raised["approval"].add(theirs.obligations.require_approval.required)
            raised["confirmation"].add(theirs.obligations.require_confirmation.required)
            if _compared(ours) != _compared(theirs):
                differ.append((how, document, [_compared(ours), _compared(theirs)]))
        elif not _not_whole_agrees(ours, raw):
            differ.append((how, document, [ours.reasons, raw.get("reasons")]))
    for how, document, seen in differ[:5]:
        print(f"--- {how}\n{json.dumps(document, indent=1, sort_keys=True)}\nstatic, opa: {seen}")
    assert differ == [], f"{len(differ)} of {len(documents)} differ; the first are printed above"
    # The pools reach the rules: each of these is both raised and not, and most reasons are met.
    assert raised == {"approval": {True, False}, "confirmation": {True, False}}
    assert {
        "ok",
        "input.invalid",
        "action.unknown",
        "permission.missing",
        "tenant.mismatch",
        "owner.mismatch",
        "scope.operator_only",
        "service.not_permitted",
        "capability.disabled",
        "capability.not_active",
        "agent.not_allowlisted",
        "agent.side_effect_forbidden",
        "risk.r4_restricted",
        "classification.exceeds_clearance",
        "residency.violation",
        "approval.invalid",
        "pack.sample_pack.po_external_channel",
    } <= reasons_seen, sorted(reasons_seen)


# --- the running bundle -------------------------------------------------------------------------------------


@pytest.fixture
async def rebuilt_bundle(container: Container) -> AsyncIterator[Callable[[], Any]]:
    """Rebuilds the served bundle with the same rules under another revision (a build dated 2030), and puts
    the real one back afterwards, whatever happens. OPA reloads it: nothing is restarted."""
    platform = AEP / "policies" / "platform"
    packs = packs_with_policies(AEP.parent / "domain_packs")
    point = opa(container)

    async def served(revision: str) -> None:
        for _ in range(100):
            try:
                if await point.revision() == revision:
                    return
            except PlatformError:
                pass
            await asyncio.sleep(0.1)
        raise AssertionError(f"OPA did not load {revision}")

    async def rebuild() -> str:
        info = await asyncio.to_thread(
            build_bundle, platform, packs, BUILD, clock=FixedClock(datetime(2030, 1, 1, tzinfo=UTC))
        )
        await served(info.revision)
        return info.revision

    try:
        yield rebuild
    finally:
        info = await asyncio.to_thread(build_bundle, platform, packs, BUILD)
        await served(info.revision)


async def test_revision_change_is_recorded(
    container: Container,
    app: FastAPI,
    client: httpx.AsyncClient,
    token_headers: TokenHeaders,
    rebuilt_bundle: Any,
) -> None:
    @app.get("/v1/test/policy-revision")
    async def revision(ctx: CtxDep) -> dict[str, str]:
        return {"revision": ctx.policy_revision}

    alice = token_headers("alice")
    before = (await client.get("/v1/test/policy-revision", headers=alice)).json()["revision"]
    assert before == built_revision()
    new = await rebuilt_bundle()
    assert new != before and new.startswith("2030-01-01.")
    await container.policy_revision.refresh()  # the watcher's 30-second read, now
    after = (await client.get("/v1/test/policy-revision", headers=alice)).json()["revision"]
    assert after == new
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select revision, activated_by from control.policy_bundles order by activated_at"
        )
        rows = await cursor.fetchall()
    assert [r[0] for r in rows] == [before, new]
    assert {r[1] for r in rows} == {"system:policy_watcher"}


async def test_activation_blocked_without_pack_policy_in_bundle(container: Container, tmp_path: Path) -> None:
    """A release whose policy file the running bundle does not hold stays where it is: the autoload — and so
    anyone — cannot activate it (04 §4.2)."""
    packs = copy_packs(tmp_path, "valid_minimal")
    (packs / "valid_minimal" / "policies").mkdir()
    (packs / "valid_minimal" / "policies" / "policy.rego").write_text(
        'package aep.packs.valid_minimal\n\ndeny contains "never" if false\n', encoding="utf-8"
    )
    with pytest.raises(PlatformError) as refused:
        await container.registry.installer.autoload(packs, ["valid_minimal"])
    assert refused.value.code == "conflict.state"
    assert refused.value.details == {
        "reason": "activation_preconditions",
        "unmet": ["pack_policy_not_in_bundle"],
    }
    async with admin_conn() as conn:
        cursor = await conn.execute("select status, policy_hash from control.domain_pack_releases")
        ((status, policy_hash),) = await cursor.fetchall()
    assert status == "approved" and policy_hash is not None and policy_hash.startswith("sha256:")
    assert await count_active(container) == 0


async def count_active(container: Container) -> int:
    async with admin_conn() as conn:
        return await count(conn, "select count(*) from control.domain_pack_releases where status = 'active'")


async def test_a_release_without_a_policy_file_records_none(container: Container, tmp_path: Path) -> None:
    await container.registry.installer.autoload(copy_packs(tmp_path, "valid_minimal"), ["valid_minimal"])
    async with admin_conn() as conn:
        cursor = await conn.execute("select status, policy_hash from control.domain_pack_releases")
        assert await cursor.fetchall() == [("active", None)]


async def test_tenant_resource_names_the_tenant_acted_on(container: Container) -> None:
    """An operator's decision about another tenant is stored in the operator's tenant, with the resource's
    tenant in the input (03 §6)."""
    carol = make_ctx("carol")
    await container.policy.authorize("tenants.manage", tenant_resource("globex"), carol)
    (
        (_id, tenant, _subject, action, kind, resource_id, allow, reasons, *_rest, stored, _ms),
    ) = await decisions()
    assert (tenant, action, kind, resource_id) == ("acme", "tenants.manage", "tenant", "globex")
    assert stored["resource"]["tenant_id"] == "globex"
    # carol's token roles grant her the operator permission in acme (the seed); the engine reaches globex
    assert (allow, reasons) == (True, ["ok"])
