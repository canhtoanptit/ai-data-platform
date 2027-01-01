"""The only HTTP client a tool is given (04 §8, 05 §9, 02 §11.7).

`build_egress_client(allowed_hosts, *, hosts, deadline, max_bytes, proxy, side_effect=False,
follow_redirects=True, credential_headers=())` returns an `httpx.AsyncClient` whose transport
(`EgressTransport`) makes every check below on **every request and every redirect hop**. The transport follows
redirects itself — the client's own following is off — so a hop can never leave without passing through here,
and no private part of httpx is relied on.

For each request, in this order:

1. **Scheme** — `http` or `https`; anything else is `EgressDenied("scheme_not_allowed")`.
2. **Which host** — the URL's host (its IDNA form, lower-cased) and port must be admitted by an entry of the
   manifest's `allowedHosts` (`aep.common.hosts.entry_admits`): an exact host or a `*.suffix` pattern with at
   least two labels after the star, matched by `host_matches`, the same function that reads the deployment's
   host lists — a pattern admits a host below its suffix, never the suffix itself — and the entry's `:<port>`,
   or the scheme's own port (80, 443) when it names none: a listed host is not a way to its other services,
   and a redirect to another port of it is refused unless an entry admits that port. This is decided
   **before any lookup**: resolving a name the manifest does not list would already send that name somewhere.
   Otherwise `EgressDenied("host_not_allowed")`.
3. **Resolution** — once, with `loop.getaddrinfo`. No answer is a failure before anything was sent.
4. **Which address** — every address of the answer must pass, an IPv4 address carried inside an IPv6 one
   (mapped, compatible, NAT64, 6to4, Teredo) judged as that IPv4 address (`classify_address`):
   - link-local (the metadata address `169.254.169.254` among them), the cloud metadata addresses outside that
     range (`fd00:ec2::254`, `100.100.100.200`), unspecified, multicast, broadcast, reserved and documentation
     addresses, site-local (`fec0::/10`) and the 6to4 relay (`192.88.99.0/24`) — anything not global that is
     not on the next line — are refused **for every host**:
     `EgressDenied("address_forbidden")`;
   - loopback, private (RFC 1918), shared (`100.64.0.0/10`) and unique-local (`fc00::/7`) addresses are
     reached only by a host the **operator** declared internal — `is_internal(host, hosts)`, over
     `AEP_FIRST_PARTY_HOSTS` and `AEP_INTERNAL_HOSTS`; for any other host
     `EgressDenied("address_not_internal")`. Listing a name in a manifest never opens the enterprise's
     network: a name an outside party controls and points at `10.0.0.5` is not the operator's;
   - public addresses are reached by every listed host.
   An IP literal in a URL is a host like any other: listed to be reached, internal only if the operator
   lists it.
5. **Where it connects** — to the address it checked, with the `Host` header and TLS SNI (and so certificate
   verification) taken from the name, so a second DNS answer cannot move the connection. `Host` is always the
   URL's, whatever the tool set; `Accept-Encoding` is `identity`. Behind a proxy (`AEP_EGRESS_PROXY_URL`) the
   request names the host and the proxy resolves it again and connects: the same address rule is then the
   proxy's to enforce (07 §5), and this check, made on our own resolution, is the first of two.
6. **Deadline** — one deadline for the whole chain of hops, bodies included; a hop that would start after it
   is not sent.
7. **Body** — read here, chunk by chunk as the connection delivers it, at most `max_bytes` — compressed or
   not: gzip and deflate are inflated here under the same cap, and no other content coding is accepted.

**Redirects.** At most three hops, each through all of the above. The method and body follow httpx's rules:
303, and 302, turn any method but `HEAD` into `GET` without a body; 301 turns `POST` into `GET`; 307 and 308
keep both. A hop to another origin (scheme, host or port) is sent without `Authorization`,
`Proxy-Authorization`, `Cookie` and the connector's credential header (`credential_headers`), and what is
dropped is not added again on a later hop. With `follow_redirects=False` any 3xx is `tool.upstream_error`
(the notification webhook, WP-5.7).

**Side effects.** With `side_effect=True` failures are told apart by whether a request can have left
(02 §11.7): a failed resolution, `ConnectError`, `ConnectTimeout`, `PoolTimeout`, `UnsupportedProtocol` and
`ProxyError` on the **first** hop happen before anything is written and raise
`ToolError("tool.upstream_unavailable")`; everything after a request was written — a read or write timeout,
a lost connection, the deadline, a 5xx, an unreadable answer, too many redirects, and any failure or refusal
on a later hop, since the first request already went — raises `ToolError("tool.outcome_unknown")`. A 4xx is
an answer and is returned. With `side_effect=False` httpx's own exceptions pass unchanged.

An `EgressDenied` names a reason, never the host or the URL: a URL can carry a tool's arguments.
"""

import asyncio
import ipaddress
import socket
import time
import zlib
from collections.abc import Awaitable, Callable, Iterable
from typing import Final, Literal

import httpx

from aep.common.hosts import DEFAULT_PORTS, HostLists, entry_admits, is_internal
from aep.sdk.tools import ToolError

__all__ = [
    "DEFAULT_MAX_BYTES",
    "MAX_REDIRECTS",
    "EgressDenied",
    "EgressTransport",
    "Reach",
    "Resolver",
    "build_egress_client",
    "check_addresses",
    "classify_address",
    "system_resolver",
]

DEFAULT_MAX_BYTES: Final = 1024 * 1024  # 04 §8: response size cap, 1 MiB
MAX_REDIRECTS: Final = 3

# host, port -> the addresses it resolves to, in the resolver's order
Resolver = Callable[[str, int], Awaitable[list[str]]]
# public: any listed host; internal: only a host the operator declared internal; forbidden: no host at all
Reach = Literal["public", "internal", "forbidden"]

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
_METADATA: Final[frozenset[IPAddress]] = frozenset(
    {ipaddress.ip_address("100.100.100.200"), ipaddress.ip_address("fd00:ec2::254")}
)
_INTERNAL_ONLY: Final = tuple(
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "::1/128",
        "fc00::/7",
    )
)
# Global by the standard library's reckoning, refused here all the same: site-local (deprecated, RFC 3879, and
# routed inside a site where it still exists) and the 6to4 relay anycast (RFC 7526), which forwards elsewhere.
_FORBIDDEN: Final = tuple(ipaddress.ip_network(n) for n in ("fec0::/10", "192.88.99.0/24"))
_NAT64: Final = ipaddress.ip_network("64:ff9b::/96")
_COMPATIBLE: Final = ipaddress.ip_network("::/96")
_REDIRECTS: Final = frozenset({301, 302, 303, 307, 308})
_ALWAYS_DROPPED: Final = ("authorization", "proxy-authorization", "cookie")
# Failures that happen before a byte of the request is written (02 §11.7).
_NOT_SENT: Final = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.UnsupportedProtocol,
    httpx.ProxyError,
)
# Headers describing the body as it came off the wire; the body handed on is the decoded one.
_WIRE_HEADERS: Final = ("content-encoding", "content-length", "transfer-encoding")


class EgressDenied(ToolError):
    """The tool tried to reach what it may not: `tool.egress_denied`, with a one-word reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            "tool.egress_denied",
            "The tool tried to reach a host or an address it may not reach.",
            details={"reason": reason},
        )
        self.reason = reason


# ------------------------------------------------------------------------------------------ addresses


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address] | None:
    """The IPv4 addresses an IPv6 address carries, or None when it carries none."""
    if ip.ipv4_mapped is not None:
        return [ip.ipv4_mapped]
    if ip.teredo is not None:
        return list(ip.teredo)
    if ip.sixtofour is not None:
        return [ip.sixtofour]
    if ip in _NAT64 or (ip in _COMPATIBLE and int(ip) > 1):
        return [ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)]
    return None


def _judge(ip: IPAddress) -> Reach:
    if ip in _METADATA or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return "forbidden"
    if any(ip in network for network in _FORBIDDEN):
        return "forbidden"
    if any(ip in network for network in _INTERNAL_ONLY):
        return "internal"
    if ip.is_reserved or not ip.is_global:
        return "forbidden"
    return "public"


def classify_address(address: str) -> Reach:
    """Who may reach `address` (05 §9): `public`, `internal` or `forbidden`. Unparseable is forbidden."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return "forbidden"
    candidates: list[IPAddress] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(ip)
        if embedded is not None:
            candidates = list(embedded)
    reaches = {_judge(c) for c in candidates}
    if "forbidden" in reaches:
        return "forbidden"
    return "internal" if "internal" in reaches else "public"


def check_addresses(addresses: Iterable[str], *, host_internal: bool) -> None:
    """Step 4: every address of the answer must pass, for the connection may go to any of them."""
    reaches = [classify_address(a) for a in addresses]
    if "forbidden" in reaches:
        raise EgressDenied("address_forbidden")
    if "internal" in reaches and not host_internal:
        raise EgressDenied("address_not_internal")


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    return [str(info[4][0]) for info in infos]


# ------------------------------------------------------------------------------------------ redirects


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port or DEFAULT_PORTS.get(url.scheme)


def _redirect_method(method: str, status: int) -> str:
    # httpx's own rules (`httpx.Client._redirect_method`), written out so no private method is relied on.
    if status in (302, 303) and method != "HEAD":
        return "GET"
    if status == 301 and method == "POST":
        return "GET"
    return method


class EgressTransport(httpx.AsyncBaseTransport):
    """The checks of the module docstring, around the transport that actually connects."""

    def __init__(
        self,
        allowed_hosts: Iterable[str],
        *,
        hosts: HostLists,
        deadline: float,
        max_bytes: int,
        side_effect: bool,
        follow_redirects: bool,
        credential_headers: Iterable[str],
        inner: httpx.AsyncBaseTransport,
        resolver: Resolver,
        pin: bool,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._allowed = tuple(h for h in allowed_hosts if h.strip())
        self._hosts = hosts
        self._max_bytes = max_bytes
        self._side_effect = side_effect
        self._follow = follow_redirects
        self._dropped = frozenset((*_ALWAYS_DROPPED, *(h.lower() for h in credential_headers if h)))
        self._inner = inner
        self._resolve = resolver
        self._pin = pin
        self._monotonic = monotonic
        self._expires = monotonic() + deadline

    async def aclose(self) -> None:
        await self._inner.aclose()

    def _unknown(self, reason: str) -> ToolError:
        return ToolError(
            "tool.outcome_unknown",
            "The request was sent and no definite answer came back; it may have been carried out.",
            details={"reason": reason},
        )

    # --------------------------------------------------------------------------------- one request

    async def _admit(self, request: httpx.Request) -> tuple[str, list[str]]:
        """Steps 1-4: the host, and the addresses the connection may go to."""
        url = request.url
        if url.scheme not in ("http", "https"):
            raise EgressDenied("scheme_not_allowed")
        host = url.raw_host.decode("ascii").lower()
        port = url.port or DEFAULT_PORTS[url.scheme]
        if not host or not any(entry_admits(entry, host, port, url.scheme) for entry in self._allowed):
            raise EgressDenied("host_not_allowed")
        try:
            resolved = await self._resolve(host, port)
        except (OSError, UnicodeError):
            raise httpx.ConnectError("name resolution failed") from None
        addresses = list(dict.fromkeys(resolved))
        if not addresses:
            raise httpx.ConnectError("name resolution failed")
        check_addresses(addresses, host_internal=is_internal(host, self._hosts))
        return host, addresses

    def _outgoing(self, request: httpx.Request, host: str, address: str) -> httpx.Request:
        """Step 5: the request as it is sent — to the checked address unless a proxy connects for us."""
        url = request.url
        headers = httpx.Headers(request.headers)
        # The Host header and SNI are the checked name's, whatever the tool set: a Host header of its own
        # would address another virtual host behind the same address.
        headers["Host"] = url.netloc.decode("ascii")
        # A body is measured as it will be used: no content coding the cap could not see through.
        headers["Accept-Encoding"] = "identity"
        extensions = {k: v for k, v in request.extensions.items() if k != "sni_hostname"}
        if self._pin:
            url = url.copy_with(host=address)
            if request.url.scheme == "https":
                extensions["sni_hostname"] = host
        return httpx.Request(
            request.method, url, headers=headers, stream=request.stream, extensions=extensions
        )

    def _next_hop(self, request: httpx.Request, response: httpx.Response, location: str) -> httpx.Request:
        """The request a redirect asks for: httpx's method and body rules, and no credential to another
        origin. Built from the previous hop's request, so a header dropped once stays dropped."""
        try:
            url = httpx.URL(location)
        except httpx.InvalidURL:
            raise httpx.RemoteProtocolError("invalid Location header", request=request) from None
        if url.scheme and not url.host:
            url = url.copy_with(host=request.url.host)
        if url.is_relative_url:
            url = request.url.join(url)
        if request.url.fragment and not url.fragment:
            url = url.copy_with(fragment=request.url.fragment)
        method = _redirect_method(request.method, response.status_code)
        headers = httpx.Headers(request.headers)
        if _origin(url) != _origin(request.url):
            for name in self._dropped:
                headers.pop(name, None)
        stream: httpx.SyncByteStream | httpx.AsyncByteStream | None = request.stream
        if method != request.method and method == "GET":
            headers.pop("Content-Length", None)
            headers.pop("Transfer-Encoding", None)
            stream = None
        return httpx.Request(method, url, headers=headers, stream=stream, extensions=request.extensions)

    # ------------------------------------------------------------------------------------ the chain

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        sent = [False]  # whether any hop has been written: after that, no failure is "nothing was sent"
        try:
            return await self._chain(request, sent)
        except EgressDenied:
            if self._side_effect and sent[0]:
                raise self._unknown("redirect_refused") from None
            raise
        except ToolError:
            raise
        except _NOT_SENT as exc:
            if not self._side_effect:
                raise
            if sent[0]:
                raise self._unknown(type(exc).__name__) from None
            raise ToolError(
                "tool.upstream_unavailable",
                "The system the tool calls could not be reached; nothing was sent.",
                details={"reason": type(exc).__name__},
            ) from None
        except Exception as exc:
            if self._side_effect:
                raise self._unknown(type(exc).__name__) from None
            raise

    async def _chain(self, request: httpx.Request, sent: list[bool]) -> httpx.Response:
        current = request
        for hop in range(MAX_REDIRECTS + 1):
            host, addresses = await self._admit(current)
            outgoing = self._outgoing(current, host, addresses[0])
            remaining = self._expires - self._monotonic()
            if remaining <= 0:
                raise httpx.ConnectTimeout("the deadline passed before the request was sent")
            async with asyncio.timeout(remaining):
                response = await self._inner.handle_async_request(outgoing)
                sent[0] = True
                try:
                    status = response.status_code
                    if 300 <= status < 400 and not self._follow:
                        raise ToolError(
                            "tool.upstream_error",
                            "The system the tool calls answered with a redirect; this call follows none.",
                            details={"reason": "redirect_not_followed", "status": status},
                        )
                    location = response.headers.get("location") if status in _REDIRECTS else None
                    if location is None:
                        return await self._answer(request, response)
                    if hop == MAX_REDIRECTS:
                        raise httpx.TooManyRedirects("more than three redirects", request=current)
                    current = self._next_hop(current, response, location)
                finally:
                    await response.aclose()
        raise AssertionError("unreachable: the loop returns or raises")

    # ----------------------------------------------------------------------------------- the answer

    async def _answer(self, request: httpx.Request, response: httpx.Response) -> httpx.Response:
        status = response.status_code
        if status >= 500 and self._side_effect:
            raise self._unknown("upstream_5xx")
        try:
            body = await self._read(response)
        except _Unreadable as exc:
            if status >= 400:
                body = b""  # the status is the answer; what came with it is not needed to know it
            elif self._side_effect:
                raise self._unknown(exc.reason) from None
            else:
                raise ToolError(
                    "tool.upstream_error",
                    "The system the tool calls sent an answer that cannot be read.",
                    details={"reason": exc.reason},
                ) from None
        headers = [(k, v) for k, v in response.headers.multi_items() if k.lower() not in _WIRE_HEADERS]
        extensions = {k: v for k, v in response.extensions.items() if k in ("http_version", "reason_phrase")}
        return httpx.Response(status, headers=headers, content=body, request=request, extensions=extensions)

    async def _read(self, response: httpx.Response) -> bytes:
        """Step 7: the body, at most `max_bytes` on the wire and after decoding."""
        raw = bytearray()
        # The stream itself, chunk by chunk as the connection delivers it: `aiter_raw` would gather 64 KiB
        # before the cap is looked at, and refuses a body an in-memory transport has already buffered.
        stream = response.stream
        if not isinstance(stream, httpx.AsyncByteStream):
            raise _Unreadable("not_an_async_stream")
        async for chunk in stream:
            raw += chunk
            if len(raw) > self._max_bytes:
                raise _Unreadable("response_too_large")
        codings = [
            c.strip().lower()
            for c in response.headers.get("content-encoding", "").split(",")
            if c.strip().lower() not in ("", "identity")
        ]
        if not codings:
            return bytes(raw)
        if len(codings) == 1 and codings[0] in ("gzip", "x-gzip", "deflate"):
            return _inflate(bytes(raw), codings[0], self._max_bytes)
        raise _Unreadable("unsupported_content_encoding")


class _Unreadable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _inflate(data: bytes, coding: str, limit: int) -> bytes:
    """Decompress under the cap: a small body must not become a large one here (a compression bomb)."""
    attempts = [16 + zlib.MAX_WBITS] if coding != "deflate" else [zlib.MAX_WBITS, -zlib.MAX_WBITS]
    for wbits in attempts:
        inflater = zlib.decompressobj(wbits)
        try:
            out = inflater.decompress(data, limit + 1)
        except zlib.error:
            continue
        if len(out) > limit or inflater.unconsumed_tail:
            raise _Unreadable("response_too_large")
        out += inflater.flush()
        if len(out) > limit:
            raise _Unreadable("response_too_large")
        return out
    raise _Unreadable("undecodable_body")


def build_egress_client(
    allowed_hosts: Iterable[str],
    *,
    hosts: HostLists,
    deadline: float,
    max_bytes: int,
    proxy: str | None,
    side_effect: bool = False,
    follow_redirects: bool = True,
    credential_headers: Iterable[str] = (),
    resolver: Resolver | None = None,
    inner: httpx.AsyncBaseTransport | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> httpx.AsyncClient:
    """A client that reaches `allowed_hosts` only, for `deadline` seconds from now. `hosts` — the
    deployment's first-party and internal host lists — is required: whether a private address may be reached
    is the operator's answer. `credential_headers` names the connector's credential header, dropped on a
    redirect to another origin. `resolver` and `inner` are for tests: the system resolver and httpx's own
    transport otherwise."""
    if inner is None:
        inner = httpx.AsyncHTTPTransport(
            trust_env=False,
            proxy=proxy or None,
            retries=0,
            # A connection is not kept for the next request: two listed names behind one address must not
            # share a TLS session made for the other.
            limits=httpx.Limits(max_keepalive_connections=0),
        )
    transport = EgressTransport(
        allowed_hosts,
        hosts=hosts,
        deadline=deadline,
        max_bytes=max_bytes,
        side_effect=side_effect,
        follow_redirects=follow_redirects,
        credential_headers=credential_headers,
        inner=inner,
        resolver=resolver or system_resolver,
        pin=not proxy,
        monotonic=monotonic,
    )
    return httpx.AsyncClient(
        transport=transport,
        # The transport follows redirects itself, each hop through its own checks.
        follow_redirects=False,
        timeout=httpx.Timeout(max(deadline, 0.001)),
        # Neither the environment's proxies nor its .netrc: what leaves is what this module decides.
        trust_env=False,
    )
