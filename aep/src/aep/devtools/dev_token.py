"""Development tokens, obtained the way a person's or a machine's are — never by the password grant.

A person's token comes from a scripted browser sign-in on the local realm's public client `aep-dev-cli`: the
authorization request with PKCE (S256), Keycloak's sign-in form, the code exchange. The redirect URI is
`http://127.0.0.1:8765/callback`; nothing listens there — the script reads the `Location` header and never
follows it. The password grant is off for every client of the realm (04 §2.1): Keycloak issues its tokens
without `auth_time`, which the platform counts as a sign-in too old. A machine's token comes from the
client-credentials grant.

Standard library only, on purpose: a developer or a CI job can run it with any Python 3.12 — from a checkout
whose dependencies are not installed, or in a container that has only the interpreter — and a tool that
obtains tokens has no business adding to the platform's dependencies or depending on their versions.

    python -m aep.devtools.dev_token --user alice [--org acme] [--claims]
    python -m aep.devtools.dev_token --client kb-sync-acme [--claims]

A sign-in that meets a screen it does not expect — an error page, a required action, an organization chooser —
fails with one line naming what it saw. It never guesses.
"""

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from email.message import Message
from html.parser import HTMLParser
from typing import IO, Any

DEFAULT_ISSUER = "http://localhost:8180/realms/aep"
DEV_CLIENT_ID = "aep-dev-cli"
DEV_REDIRECT_URI = "http://127.0.0.1:8765/callback"
# The development realm's values (deploy/keycloak/bootstrap.py); `<CLIENT_ID>_CLIENT_SECRET` overrides one.
DEV_CLIENT_SECRETS: Mapping[str, str] = {"kb-sync-acme": "kb-sync-acme-dev-secret"}

_TIMEOUT_S = 10.0
_MAX_STEPS = 6
_LOGIN_FORM_ID = "kc-form-login"  # Keycloak's sign-in form: the username step and the password step
_LOGIN_INPUTS = frozenset({"username", "password"})
_IGNORED_INPUT_TYPES = frozenset({"hidden", "submit", "button", "image", "reset"})
_VOID_ELEMENTS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
)


class DevTokenError(Exception):
    """A token could not be obtained. The message is one line saying why."""


# --- PKCE and claims ----------------------------------------------------------------------------------------


def pkce_challenge(verifier: str) -> str:
    """The S256 code challenge of a verifier (RFC 7636 §4.2)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def pkce_pair() -> tuple[str, str]:
    """A fresh (verifier, challenge) pair. The verifier is 64 unreserved characters."""
    verifier = secrets.token_urlsafe(48)
    return verifier, pkce_challenge(verifier)


def decode_claims(token: str) -> dict[str, Any]:
    """The payload of a JWT, decoded **without checking its signature**.

    For display and tests only, never for a decision: anyone can write a payload. The platform verifies tokens
    in `aep.auth` (04 §3.1).
    """
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise DevTokenError(f"not a JWT: expected three dot-separated parts, found {len(parts)}")
    payload = parts[1]
    try:
        decoded = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError as exc:
        raise DevTokenError(f"the JWT payload is not base64url-encoded JSON: {exc}") from exc
    if not isinstance(decoded, dict):
        raise DevTokenError("the JWT payload is not a JSON object")
    return decoded


def user_scope(org: str | Sequence[str] | None) -> str:
    """`openid organization aep`, with one `organization:<alias>` per named organization instead.

    A member of several organizations must name one or more: Keycloak would otherwise show a chooser.
    """
    aliases = [org] if isinstance(org, str) else list(org or [])
    organization = " ".join(f"organization:{alias}" for alias in aliases) if aliases else "organization"
    return f"openid {organization} aep"


# --- reading Keycloak's sign-in pages -----------------------------------------------------------------------


@dataclass(frozen=True)
class FormField:
    name: str
    type: str
    value: str


@dataclass(frozen=True)
class Form:
    id: str
    action: str
    fields: tuple[FormField, ...]


@dataclass(frozen=True)
class Page:
    heading: str
    forms: tuple[Form, ...]
    messages: tuple[str, ...]


def _is_message(attributes: Mapping[str, str]) -> bool:
    element_id = attributes.get("id", "")
    classes = attributes.get("class", "").split()
    return (
        element_id == "kc-error-message"
        or (element_id.startswith("input-error") and not element_id.startswith("input-error-container"))
        or "kc-feedback-text" in classes
    )


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: list[str] = []
        self.h1: list[str] = []
        self.h2: list[str] = []
        self.forms: list[Form] = []
        self.messages: list[str] = []
        self._in: str | None = None  # "title", "h1" (the page title) or "h2" (the first one)
        self._seen_h2 = False
        self._form: tuple[str, str, list[FormField]] | None = None
        self._capture: list[str] | None = None
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        if self._capture is not None and tag not in _VOID_ELEMENTS:
            self._depth += 1
        elif self._capture is None and _is_message(attributes) and tag not in _VOID_ELEMENTS:
            self._capture, self._depth = [], 1
        if tag == "title":
            self._in = "title"
        elif tag == "h1" and attributes.get("id") == "kc-page-title":
            self._in = "h1"
        elif tag == "h2" and not self._seen_h2:
            self._in, self._seen_h2 = "h2", True
        elif tag == "form":
            self._form = (attributes.get("id", ""), attributes.get("action", ""), [])
        elif tag == "input" and self._form is not None and attributes.get("name"):
            self._form[2].append(
                FormField(
                    attributes["name"], attributes.get("type", "text").lower(), attributes.get("value", "")
                )
            )

    def handle_endtag(self, tag: str) -> None:
        if self._capture is not None and tag not in _VOID_ELEMENTS:
            self._depth -= 1
            if self._depth == 0:
                text = " ".join(" ".join(self._capture).split())
                if text and not any(text in seen or seen in text for seen in self.messages):
                    self.messages.append(text)
                self._capture = None
        if tag in ("title", "h1", "h2"):
            self._in = None
        elif tag == "form" and self._form is not None:
            self.forms.append(Form(self._form[0], self._form[1], tuple(self._form[2])))
            self._form = None

    def handle_data(self, data: str) -> None:
        if self._capture is not None:
            self._capture.append(data)
        if self._in == "title":
            self.title.append(data)
        elif self._in == "h1":
            self.h1.append(data)
        elif self._in == "h2":
            self.h2.append(data)


def parse_page(html_text: str) -> Page:
    """The heading, forms and error messages of a Keycloak sign-in page."""
    parser = _PageParser()
    parser.feed(html_text)
    parser.close()
    heading = next(
        (
            " ".join("".join(parts).split())
            for parts in (parser.h1, parser.h2, parser.title)
            if "".join(parts).strip()
        ),
        "",
    )
    return Page(heading=heading, forms=tuple(parser.forms), messages=tuple(parser.messages))


def login_form_post(page: Page, user: str, password: str) -> tuple[str, dict[str, str]]:
    """Where to post the sign-in form and with what — or `DevTokenError` naming the screen that was shown."""
    if page.messages:
        raise DevTokenError(f"the sign-in page says: {page.messages[0]}")
    form = next((f for f in page.forms if f.id == _LOGIN_FORM_ID), None)
    if form is None:
        found = ", ".join(f.id or "a form without an id" for f in page.forms) or "no form"
        hint = (
            " — a member of several organizations must name one (--org)"
            if "organization" in page.heading
            else ""
        )
        raise DevTokenError(f"unexpected sign-in screen {page.heading!r} ({found}){hint}")
    visible = {f.name for f in form.fields if f.type not in _IGNORED_INPUT_TYPES and f.type != "checkbox"}
    if not visible & _LOGIN_INPUTS or visible - _LOGIN_INPUTS:
        raise DevTokenError(f"unexpected fields on the sign-in form {page.heading!r}: {sorted(visible)}")
    fields = {f.name: f.value for f in form.fields if f.type == "hidden"}
    if "username" in visible:
        fields["username"] = user
    if "password" in visible:
        fields["password"] = password
    return form.action, fields


def code_from_redirect(location: str, redirect_uri: str, state: str) -> str:
    """The authorization code in the redirect to `redirect_uri`, after checking `state`."""
    base, _, query = location.partition("?")
    if base != redirect_uri:
        raise DevTokenError(f"redirected to {base}, not to {redirect_uri}")
    parameters = urllib.parse.parse_qs(query)
    if "error" in parameters:
        description = parameters.get("error_description", [""])[0]
        raise DevTokenError(
            f"sign-in refused: {parameters['error'][0]}{': ' + description if description else ''}"
        )
    if parameters.get("state", [""])[0] != state:
        raise DevTokenError("the redirect carries a different state than the request: not this sign-in")
    if not parameters.get("code"):
        raise DevTokenError("the redirect carries no authorization code")
    return parameters["code"][0]


# --- talking to Keycloak ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Response:
    status: int
    url: str
    headers: Message
    body: str


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect is read, never followed: the last one points at a URI where nothing listens.
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


class _Browser:
    """Just enough of a browser: no redirects followed, cookies kept by hand.

    Keycloak marks its sign-in cookies `Secure`; a browser still sends them to `http://localhost`, and so does
    this. Every cookie of the realm has the path `/realms/<realm>/`, so a single jar serves.
    """

    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirect)
        self._cookies: dict[str, str] = {}

    def request(self, url: str, form: Mapping[str, str] | None = None) -> _Response:
        data = urllib.parse.urlencode(form).encode("ascii") if form is not None else None
        request = urllib.request.Request(url, data=data, method="POST" if form is not None else "GET")
        if self._cookies:
            request.add_header(
                "Cookie", "; ".join(f"{name}={value}" for name, value in self._cookies.items())
            )
        try:
            with self._opener.open(request, timeout=_TIMEOUT_S) as response:
                result = _Response(
                    response.status, response.geturl(), response.headers, _text(response.read())
                )
        except urllib.error.HTTPError as exc:  # 3xx (not followed), 4xx and 5xx all arrive here
            result = _Response(exc.code, exc.geturl() or url, exc.headers, _text(exc.read()))
        except urllib.error.URLError as exc:
            raise DevTokenError(f"cannot reach {url.split('?')[0]}: {exc.reason}") from exc
        for cookie in result.headers.get_all("Set-Cookie") or []:
            name, _, rest = cookie.partition("=")
            self._cookies[name.strip()] = rest.split(";", 1)[0]
        return result


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _token_request(issuer: str, form: Mapping[str, str]) -> str:
    response = _Browser().request(f"{issuer}/protocol/openid-connect/token", form)
    try:
        body = json.loads(response.body)
    except ValueError:
        body = {}
    if response.status != 200 or not isinstance(body, dict) or not isinstance(body.get("access_token"), str):
        error = body.get("error", "no token") if isinstance(body, dict) else "no token"
        description = body.get("error_description", "") if isinstance(body, dict) else ""
        raise DevTokenError(
            f"token endpoint refused (HTTP {response.status}): {error}"
            + (f": {description}" if description else "")
        )
    token: str = body["access_token"]
    return token


def fetch_user_token(
    user: str,
    *,
    org: str | Sequence[str] | None = None,
    password: str = "password",
    issuer: str = DEFAULT_ISSUER,
    client_id: str = DEV_CLIENT_ID,
    redirect_uri: str = DEV_REDIRECT_URI,
    scope: str | None = None,
    client_secret: str | None = None,
) -> str:
    """A person's access token through Keycloak's sign-in pages, as a browser obtains it.

    `scope` replaces the scopes `user_scope(org)` would request; `client_secret` is for a confidential client.
    """
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    query = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": scope or user_scope(org),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    browser = _Browser()
    response = browser.request(f"{issuer}/protocol/openid-connect/auth?{query}")
    for _ in range(_MAX_STEPS):
        if response.status in (301, 302, 303, 307, 308):
            location = urllib.parse.urljoin(response.url, response.headers.get("Location", ""))
            if location.partition("?")[0] == redirect_uri:
                form = {
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": code_from_redirect(location, redirect_uri, state),
                    "redirect_uri": redirect_uri,
                    "code_verifier": verifier,
                }
                if client_secret:
                    form["client_secret"] = client_secret
                return _token_request(issuer, form)
            response = browser.request(location)
            continue
        page = parse_page(response.body)
        if response.status != 200:
            detail = page.messages[0] if page.messages else page.heading or "no message on the page"
            raise DevTokenError(f"Keycloak refused the sign-in (HTTP {response.status}): {detail}")
        action, fields = login_form_post(page, user, password)
        response = browser.request(urllib.parse.urljoin(response.url, action), fields)
    raise DevTokenError(f"the sign-in did not reach {redirect_uri} within {_MAX_STEPS} steps")


def fetch_client_token(
    client_id: str, secret: str, *, issuer: str = DEFAULT_ISSUER, scope: str | None = None
) -> str:
    """A machine's access token: the client-credentials grant of a confidential client."""
    form = {"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret}
    if scope:
        form["scope"] = scope
    return _token_request(issuer, form)


def client_secret_from_env(client_id: str) -> str:
    """`<CLIENT_ID>_CLIENT_SECRET` (upper case, `-` as `_`), else the development realm's value."""
    variable = client_id.upper().replace("-", "_") + "_CLIENT_SECRET"
    secret = os.environ.get(variable) or DEV_CLIENT_SECRETS.get(client_id)
    if not secret:
        raise DevTokenError(f"no secret for {client_id}: set {variable}")
    return secret


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m aep.devtools.dev_token", description="Print a development access token."
    )
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--user", help="a development user of the realm, signed in through the browser flow")
    who.add_argument("--client", help="a confidential client, by the client-credentials grant")
    parser.add_argument("--org", action="append", help="organization alias; repeat for several (users only)")
    parser.add_argument("--issuer", default=DEFAULT_ISSUER)
    parser.add_argument(
        "--claims", action="store_true", help="print the decoded payload (unverified) instead"
    )
    args = parser.parse_args(argv)
    try:
        if args.client:
            token = fetch_client_token(args.client, client_secret_from_env(args.client), issuer=args.issuer)
        else:
            token = fetch_user_token(args.user, org=args.org, issuer=args.issuer)
        print(json.dumps(decode_claims(token), indent=2, ensure_ascii=False) if args.claims else token)
    except DevTokenError as exc:
        print(f"dev_token: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
