import base64
import json
import re
import stat
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from aep.common.settings import Settings
from aep.devtools.dev_keys import generate_dev_keys
from aep.devtools.dev_token import (
    DevTokenError,
    client_secret_from_env,
    code_from_redirect,
    decode_claims,
    login_form_post,
    parse_page,
    pkce_challenge,
    pkce_pair,
    user_scope,
)
from aep.devtools.mock_llm import NO_FIXTURE_MESSAGE, create_app

pytestmark = pytest.mark.unit


def _mock() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://mock")


async def test_mock_llm_health() -> None:
    async with _mock() as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_mock_llm_chat_completion_without_fixture_is_422() -> None:
    async with _mock() as client:
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "mock-general", "messages": [{"role": "user", "content": "hi"}]},
        )
    assert response.status_code == 422
    # WP-2.2: the message names the prompt (here there is none); the text a test looks for is unchanged.
    assert response.json()["error"]["message"].startswith(NO_FIXTURE_MESSAGE)


async def test_mock_llm_embeddings_are_served() -> None:
    # The WP-0.2 skeleton answered 501; WP-2.2 serves them (the shape is tested in test_mock_llm.py).
    async with _mock() as client:
        response = await client.post("/v1/embeddings", json={"model": "mock-embed", "input": "hi"})
    assert response.status_code == 200
    assert len(response.json()["data"][0]["embedding"]) == 1024


def test_dev_key_written_once_with_owner_only_mode(tmp_path: Path) -> None:
    target = tmp_path / ".dev" / "txn_signing_key.pem"
    assert generate_dev_keys(target) is True
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    key = serialization.load_pem_private_key(target.read_bytes(), password=None)
    assert isinstance(key, rsa.RSAPrivateKey)
    assert key.key_size == 2048

    first = target.read_bytes()
    assert generate_dev_keys(target) is False
    assert target.read_bytes() == first, "an existing key is never replaced"


def test_dev_key_refuses_a_directory(tmp_path: Path) -> None:
    # What Docker leaves at a bind-mounted path that was missing when the stack started.
    target = tmp_path / "txn_signing_key.pem"
    target.mkdir()
    with pytest.raises(IsADirectoryError, match="Docker"):
        generate_dev_keys(target)


def test_dev_key_path_defaults_to_the_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "configured.pem"
    monkeypatch.setenv("AEP_TXN_SIGNING_KEY_FILE", str(target))
    assert Settings().txn_signing_key_file == str(target)
    assert generate_dev_keys() is True
    assert target.is_file()


# --- dev_token: the scripted sign-in, without a network ----------------------------------------------------

# Small pages shaped like Keycloak 26.8's sign-in screens (theme keycloak.v2).
ACTION = "http://localhost:8180/realms/aep/login-actions/authenticate?session_code=abc&amp;execution=e1"
USERNAME_STEP = f"""<html><head><title>Sign in to aep</title></head><body>
<h1 id="kc-page-title"><!-- template: login-username.ftl --> Sign in to your account</h1>
<div id="input-error-container-username"></div>
<form id="kc-form-login" action="{ACTION}" method="post">
  <input id="username" name="username" value="" type="text"/>
  <button type="submit" name="login">Sign In</button>
</form></body></html>"""
PASSWORD_STEP = f"""<html><body>
<h1 id="kc-page-title">Sign in to your account</h1>
<form id="kc-form-login" action="{ACTION}" method="post">
  <input id="kc-attempted-username" value="alice" readonly>
  <input id="password" name="password" value="" type="password"/>
  <div id="input-error-container-password"></div>
  <input type="hidden" id="id-hidden-input" name="credentialId" value="cred-1"/>
</form></body></html>"""
WRONG_PASSWORD = PASSWORD_STEP.replace(
    '<div id="input-error-container-password"></div>',
    '<div id="input-error-container-password"><div class="pf-m-error" id="input-error-password">'
    '<span class="pf-m-error kc-feedback-text"> Invalid username or password. </span></div></div>',
)
ORGANIZATION_CHOOSER = f"""<html><body><h1 id="kc-page-title"></h1>
<form action="{ACTION}" method="post"><div id="kc-user-organizations">
  <h2>Select an organization to proceed:</h2>
  <button type="submit" name="kc.org" value="acme">Acme</button>
  <button type="submit" name="kc.org" value="globex">Globex</button>
</div></form></body></html>"""
REQUIRED_ACTION = f"""<html><body><h1 id="kc-page-title">Update password</h1>
<form id="kc-passwd-update-form" action="{ACTION}" method="post">
  <input id="password-new" name="password-new" type="password"/>
  <input id="password-confirm" name="password-confirm" type="password"/>
</form></body></html>"""
ERROR_PAGE = """<html><body><h1 id="kc-page-title">We are sorry...</h1>
<div id="kc-error-message"><p class="instruction">Invalid parameter: redirect_uri</p></div></body></html>"""
OTP_STEP = f"""<html><body><h1 id="kc-page-title">Sign in to your account</h1>
<form id="kc-form-login" action="{ACTION}" method="post"><input name="otp" type="text"/></form>
</body></html>"""


def _jwt(payload: dict[str, object]) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"eyJhbGciOiJSUzI1NiJ9.{body}.c2lnbmF0dXJl"


def test_pkce_challenge_matches_rfc_7636_appendix_b() -> None:
    assert pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == (
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )


def test_pkce_pair_is_fresh_and_consistent() -> None:
    first, second = pkce_pair(), pkce_pair()
    verifier, challenge = first
    assert first != second
    assert 43 <= len(verifier) <= 128
    assert re.fullmatch(r"[A-Za-z0-9\-._~]+", verifier)
    assert challenge == pkce_challenge(verifier)


@pytest.mark.parametrize("name", ["a", "ab", "abc", "abcd", "héllo-wörld", "?>~"])
def test_decode_claims_pads_every_payload_length(name: str) -> None:
    # Payload lengths fall on every remainder modulo 4, and some encode to '-' or '_'.
    payload = {"sub": name, "groups": ["/teams/early_stage"], "n": len(name)}
    assert decode_claims(_jwt(payload)) == payload


def test_decode_claims_refuses_what_is_not_a_jwt() -> None:
    with pytest.raises(DevTokenError, match="three"):
        decode_claims("not-a-token")
    with pytest.raises(DevTokenError, match="JSON object"):
        decode_claims(_jwt([1, 2]))  # type: ignore[arg-type]


def test_user_scope() -> None:
    assert user_scope(None) == "openid organization aep"
    assert user_scope("globex") == "openid organization:globex aep"
    assert user_scope(["acme", "globex"]) == "openid organization:acme organization:globex aep"


def test_username_step_posts_the_username_only() -> None:
    action, fields = login_form_post(parse_page(USERNAME_STEP), "alice", "password")
    assert action == ACTION.replace("&amp;", "&")
    assert fields == {"username": "alice"}


def test_password_step_keeps_hidden_fields() -> None:
    page = parse_page(PASSWORD_STEP)
    assert page.heading == "Sign in to your account"
    assert page.messages == ()
    _, fields = login_form_post(page, "alice", "s3cret")
    assert fields == {"password": "s3cret", "credentialId": "cred-1"}


@pytest.mark.parametrize(
    ("html_text", "expected"),
    [
        (WRONG_PASSWORD, "the sign-in page says: Invalid username or password."),
        (ORGANIZATION_CHOOSER, "unexpected sign-in screen 'Select an organization to proceed:'"),
        (REQUIRED_ACTION, "unexpected sign-in screen 'Update password' (kc-passwd-update-form)"),
        (ERROR_PAGE, "the sign-in page says: Invalid parameter: redirect_uri"),
        (OTP_STEP, "unexpected fields on the sign-in form"),
    ],
)
def test_unexpected_screens_fail_with_one_line(html_text: str, expected: str) -> None:
    with pytest.raises(DevTokenError) as raised:
        login_form_post(parse_page(html_text), "alice", "password")
    message = str(raised.value)
    assert expected in message
    assert "\n" not in message


def test_chooser_names_the_way_out() -> None:
    with pytest.raises(DevTokenError, match=r"must name one \(--org\)"):
        login_form_post(parse_page(ORGANIZATION_CHOOSER), "heidi", "password")


REDIRECT = "http://127.0.0.1:8765/callback"


def test_code_from_redirect() -> None:
    location = f"{REDIRECT}?state=s1&session_state=x&iss=http%3A%2F%2Flocalhost&code=c-123"
    assert code_from_redirect(location, REDIRECT, "s1") == "c-123"


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        (f"{REDIRECT}?state=other&code=c-1", "different state"),
        (f"{REDIRECT}?state=s1", "no authorization code"),
        (
            f"{REDIRECT}?error=invalid_scope&error_description=Invalid+scopes&state=s1",
            "invalid_scope: Invalid",
        ),
        ("http://elsewhere.example/cb?state=s1&code=c-1", "not to http://127.0.0.1:8765/callback"),
    ],
)
def test_code_from_redirect_refuses(location: str, expected: str) -> None:
    with pytest.raises(DevTokenError, match=re.escape(expected)):
        code_from_redirect(location, REDIRECT, "s1")


def test_client_secret_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KB_SYNC_ACME_CLIENT_SECRET", raising=False)
    assert client_secret_from_env("kb-sync-acme") == "kb-sync-acme-dev-secret"
    monkeypatch.setenv("KB_SYNC_ACME_CLIENT_SECRET", "rotated")
    assert client_secret_from_env("kb-sync-acme") == "rotated"
    with pytest.raises(DevTokenError, match="set NO_SUCH_CLIENT_SECRET"):
        client_secret_from_env("no-such")


def test_dev_token_imports_only_the_standard_library() -> None:
    # It must import in the production image, which has no HTTP client library.
    import ast
    import sys

    import aep.devtools.dev_token as module

    tree = ast.parse(Path(module.__file__).read_text())
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    imported |= {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert imported - set(sys.stdlib_module_names) == set()
