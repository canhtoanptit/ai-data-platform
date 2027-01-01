"""The egress client (04 §8, 05 §9, 02 §11.7; WP-3.2), at the transport: no network, no DNS.

The real connecting transport is replaced by `httpx.MockTransport` (what would have been sent, and what comes
back) and the resolver by a table, so each check is seen doing its work: which requests reach the wire at all,
to which address, with which headers, and what a failure becomes for a read and for a write.
"""

import asyncio
import gzip
import zlib
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence

import httpx
import pytest

from aep.common.hosts import DeploymentHosts, HostLists
from aep.sdk.tools import ToolError
from aep.tools.egress import (
    EgressDenied,
    EgressTransport,
    build_egress_client,
    check_addresses,
    classify_address,
)

pytestmark = pytest.mark.unit

HOST = "api.example.com"
PUBLIC = "93.184.216.34"
PUBLIC_2 = "93.184.216.35"
# The operator's lists: `api` is first-party, everything under corp.example is internal; HOST is neither.
OPERATOR = DeploymentHosts(first_party_hosts=["api", "cube"], internal_hosts=["localhost", "*.corp.example"])


class Wire:
    """The inner transport: records each request that would have been sent and answers with `respond`."""

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response] | None = None) -> None:
        self.sent: list[httpx.Request] = []
        self._respond = respond or (lambda request: httpx.Response(200, json={"ok": True}))

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        return self._respond(request)


class Resolver:
    """A table of answers; each lookup takes the next answer for the name (the last one repeats)."""

    def __init__(self, table: dict[str, Sequence[Sequence[str]] | Exception]) -> None:
        self.table = table
        self.asked: list[tuple[str, int]] = []

    async def __call__(self, host: str, port: int) -> list[str]:
        self.asked.append((host, port))
        answer = self.table.get(host)
        if answer is None:
            raise OSError("no such name")
        if isinstance(answer, Exception):
            raise answer
        answers = list(answer)
        chosen = answers[0]
        if len(answers) > 1:
            self.table[host] = answers[1:]
        return list(chosen)


def client(
    wire: Wire | httpx.AsyncBaseTransport | Callable[[httpx.Request], Coroutine[None, None, httpx.Response]],
    allowed: Sequence[str] = (HOST,),
    *,
    resolver: Resolver | None = None,
    side_effect: bool = False,
    follow_redirects: bool = True,
    max_bytes: int = 1024,
    deadline: float = 5.0,
    proxy: str | None = None,
    monotonic: Callable[[], float] | None = None,
    hosts: HostLists = OPERATOR,
    credential_headers: Sequence[str] = (),
) -> httpx.AsyncClient:
    inner = wire if isinstance(wire, httpx.AsyncBaseTransport) else httpx.MockTransport(wire)
    extra = {"monotonic": monotonic} if monotonic else {}
    return build_egress_client(
        allowed,
        hosts=hosts,
        credential_headers=credential_headers,
        deadline=deadline,
        max_bytes=max_bytes,
        proxy=proxy,
        side_effect=side_effect,
        follow_redirects=follow_redirects,
        resolver=resolver or Resolver({HOST: [[PUBLIC]]}),
        inner=inner,
        **extra,
    )


# ------------------------------------------------------------------------------------------ the host


async def test_allowed_host_passes() -> None:
    wire, resolver = Wire(), Resolver({HOST: [[PUBLIC]]})
    async with client(wire, resolver=resolver) as http:
        response = await http.get(f"https://{HOST}/v1/items?q=1", headers={"Host": "evil.example.net"})
    assert response.status_code == 200 and response.json() == {"ok": True}
    [sent] = wire.sent
    # Connected to the checked address; the name is in the Host header and in SNI, whatever the tool set.
    assert sent.url.host == PUBLIC and sent.url.path == "/v1/items" and sent.url.query == b"q=1"
    assert sent.headers["host"] == HOST
    assert sent.extensions["sni_hostname"] == HOST
    assert sent.headers["accept-encoding"] == "identity"
    assert resolver.asked == [(HOST, 443)]


async def test_host_match_is_exact_and_case_insensitive() -> None:
    wire = Wire()
    async with client(wire, allowed=["API.Example.com"]) as http:
        assert (await http.get("http://api.EXAMPLE.com/")).status_code == 200
        for url in ("http://sub.api.example.com/", "http://api.example.com.evil.net/", "http://example.com/"):
            with pytest.raises(EgressDenied) as denied:
                await http.get(url)
            assert denied.value.reason == "host_not_allowed"
    assert len(wire.sent) == 1


async def test_other_host_denied() -> None:
    wire, resolver = Wire(), Resolver({HOST: [[PUBLIC]], "evil.example.net": [[PUBLIC]]})
    async with client(wire, resolver=resolver) as http:
        with pytest.raises(EgressDenied) as denied:
            await http.get("https://evil.example.net/steal?data=secret-argument")
    assert denied.value.code == "tool.egress_denied"
    assert denied.value.details == {"reason": "host_not_allowed"}
    # Nothing sent, and the name never looked up: a lookup would already carry it to a DNS server.
    assert wire.sent == [] and resolver.asked == []
    assert "evil" not in str(denied.value) and "secret-argument" not in str(denied.value)


async def test_empty_allow_list_reaches_nothing() -> None:
    wire = Wire()
    async with client(wire, allowed=[]) as http:
        with pytest.raises(EgressDenied):
            await http.get(f"https://{HOST}/")
    assert wire.sent == []


async def test_wildcard_entry_admits_hosts_below_the_suffix() -> None:
    resolver = Resolver(
        {h: [[PUBLIC]] for h in ("a.example.org", "a.b.example.org", "example.org", "badexample.org")}
    )
    wire = Wire()
    async with client(wire, allowed=["*.example.org"], resolver=resolver) as http:
        for host in ("a.example.org", "A.B.Example.org"):
            assert (await http.get(f"https://{host}/")).status_code == 200
        for host in ("example.org", "badexample.org", "a.example.org.evil.test"):
            with pytest.raises(EgressDenied) as denied:
                await http.get(f"https://{host}/")
            assert denied.value.reason == "host_not_allowed"
    assert [r.headers["host"] for r in wire.sent] == ["a.example.org", "a.b.example.org"]
    # The match is made before any lookup: the names it refused were never resolved.
    assert [h for h, _ in resolver.asked] == ["a.example.org", "a.b.example.org"]
    # Forms no entry may take admit nothing at run time.
    for entry in ("*", "*.com", "a.*.org", "*example.org", "*.org"):
        wire = Wire()
        async with client(wire, allowed=[entry], resolver=resolver) as http:
            with pytest.raises(EgressDenied):
                await http.get("https://a.example.org/")
        assert wire.sent == [], entry


async def test_other_schemes_denied() -> None:
    transport = EgressTransport(
        [HOST],
        hosts=OPERATOR,
        deadline=5,
        max_bytes=1024,
        side_effect=False,
        follow_redirects=True,
        credential_headers=(),
        inner=httpx.MockTransport(Wire()),
        resolver=Resolver({HOST: [[PUBLIC]]}),
        pin=True,
    )
    with pytest.raises(EgressDenied) as denied:
        await transport.handle_async_request(httpx.Request("GET", f"ftp://{HOST}/file"))
    assert denied.value.reason == "scheme_not_allowed"


async def test_redirect_to_other_host_denied() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://evil.example.net/collect"})

    wire = Wire(respond)
    resolver = Resolver({HOST: [[PUBLIC]], "evil.example.net": [[PUBLIC]]})
    async with client(wire, resolver=resolver) as http:
        with pytest.raises(EgressDenied) as denied:
            await http.get(f"https://{HOST}/start")
    assert denied.value.reason == "host_not_allowed"
    assert len(wire.sent) == 1 and resolver.asked == [(HOST, 443)]


async def test_redirect_within_the_allow_list_is_followed_and_checked_again() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/next"})
        return httpx.Response(200, json={"at": request.url.path})

    wire, resolver = Wire(respond), Resolver({HOST: [[PUBLIC], [PUBLIC_2]]})
    async with client(wire, resolver=resolver) as http:
        response = await http.get(f"https://{HOST}/start")
    assert response.json() == {"at": "/next"}
    # Each hop is resolved and pinned again: the second hop went to the second answer for the listed name.
    assert [r.url.host for r in wire.sent] == [PUBLIC, PUBLIC_2]
    assert [r.headers["host"] for r in wire.sent] == [HOST, HOST]
    assert resolver.asked == [(HOST, 443), (HOST, 443)]


async def test_at_most_three_redirects() -> None:
    wire = Wire(lambda request: httpx.Response(302, headers={"Location": "/again"}))
    async with client(wire) as http:
        with pytest.raises(httpx.TooManyRedirects):
            await http.get(f"https://{HOST}/")
    assert len(wire.sent) == 4  # the request and three redirects


async def test_redirect_not_followed_is_an_upstream_error() -> None:
    wire = Wire(lambda request: httpx.Response(301, headers={"Location": f"https://{HOST}/elsewhere"}))
    async with client(wire, follow_redirects=False) as http:
        with pytest.raises(ToolError) as error:
            await http.post(f"https://{HOST}/hook", json={"n": 1})
    assert error.value.code == "tool.upstream_error"
    assert error.value.details == {"reason": "redirect_not_followed", "status": 301}
    assert len(wire.sent) == 1


# --------------------------------------------------------------------------------------- the address


@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254",
        "169.254.0.1",
        "fe80::1",
        "fd00:ec2::254",
        "100.100.100.200",
        "0.0.0.0",
        "::",
        "224.0.0.1",
        "ff02::1",
        "255.255.255.255",
        "240.0.0.1",
        "192.0.2.1",
        "198.51.100.7",
        "203.0.113.9",
        "2001:db8::1",
        "198.18.0.1",
        "0.1.2.3",
        "::ffff:169.254.169.254",
        "64:ff9b::a9fe:a9fe",
        "2002:a9fe:a9fe::1",
        "64:ff9b:1::a9fe:a9fe",
        "not-an-address",
    ],
)
def test_addresses_no_host_may_reach(address: str) -> None:
    assert classify_address(address) == "forbidden"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.5.5.5",
        "10.1.2.3",
        "172.16.0.1",
        "172.31.255.254",
        "192.168.1.1",
        "100.64.0.1",
        "100.127.255.254",
        "::1",
        "fd00::1",
        "fc00::5",
        "::ffff:10.0.0.5",
        "::10.0.0.5",
        "64:ff9b::a00:5",
        "2002:a00:5::1",
    ],
)
def test_addresses_only_an_internal_host_may_reach(address: str) -> None:
    assert classify_address(address) == "internal"


@pytest.mark.parametrize(
    "address", [PUBLIC, "8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.8.8", "2002:808:808::1"]
)
def test_public_addresses(address: str) -> None:
    assert classify_address(address) == "public"


async def test_metadata_address_denied() -> None:
    wire, resolver = Wire(), Resolver({"169.254.169.254": [["169.254.169.254"]]})
    async with client(wire, resolver=resolver) as http:
        for url in (
            "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
            "http://[::ffff:169.254.169.254]/latest/meta-data/",
        ):
            with pytest.raises(EgressDenied) as denied:
                await http.get(url)
            assert denied.value.reason == "host_not_allowed"
    assert wire.sent == [] and resolver.asked == []
    # A redirect to it from a listed host is refused at the hop.
    redirect = Wire(lambda request: httpx.Response(302, headers={"Location": "http://169.254.169.254/"}))
    async with client(redirect) as http:
        with pytest.raises(EgressDenied):
            await http.get(f"https://{HOST}/")
    assert len(redirect.sent) == 1
    # Listed as an IP literal, and even declared internal by the operator: still no host may reach it.
    operator = DeploymentHosts(first_party_hosts=[], internal_hosts=["169.254.169.254"])
    async with client(wire, allowed=["169.254.169.254"], resolver=resolver, hosts=operator) as http:
        with pytest.raises(EgressDenied) as denied:
            await http.get("http://169.254.169.254/latest/meta-data/")
    assert denied.value.reason == "address_forbidden" and wire.sent == []


async def test_private_address_denied_unless_internal() -> None:
    # A listed host the operator has not declared internal, whose name points inside: refused, nothing sent.
    for address in ("10.0.0.5", "127.0.0.1", "100.64.0.1", "fd00::1"):
        wire = Wire()
        async with client(wire, resolver=Resolver({HOST: [[address]]})) as http:
            with pytest.raises(EgressDenied) as denied:
                await http.get(f"https://{HOST}/")
        assert denied.value.reason == "address_not_internal" and wire.sent == [], address
    # The same answers for a first-party host, and for one on the internal list (a pattern), pass.
    for host in ("api", "wiki.corp.example"):
        for address in ("10.0.0.5", "127.0.0.1", "100.64.0.1", "fd00::1"):
            wire = Wire()
            async with client(wire, allowed=[f"{host}:8000"], resolver=Resolver({host: [[address]]})) as http:
                assert (await http.get(f"http://{host}:8000/x")).status_code == 200
            [sent] = wire.sent
            assert sent.url.host == address and sent.headers["host"] == f"{host}:8000"
    # An IP literal is a host like any other: listed to be reached, internal only when the operator lists it.
    wire = Wire()
    async with client(
        wire, allowed=["10.0.0.5:8080"], resolver=Resolver({"10.0.0.5": [["10.0.0.5"]]})
    ) as http:
        with pytest.raises(EgressDenied) as denied:
            await http.get("http://10.0.0.5:8080/")
    assert denied.value.reason == "address_not_internal" and wire.sent == []
    operator = DeploymentHosts(first_party_hosts=[], internal_hosts=["10.0.0.5"])
    async with client(
        wire, allowed=["10.0.0.5:8080"], resolver=Resolver({"10.0.0.5": [["10.0.0.5"]]}), hosts=operator
    ) as http:
        assert (await http.get("http://10.0.0.5:8080/")).status_code == 200
    # Every address must pass: one inside address among public ones is enough to refuse an outside host.
    with pytest.raises(EgressDenied) as denied:
        check_addresses([PUBLIC, "10.0.0.5"], host_internal=False)
    assert denied.value.reason == "address_not_internal"
    check_addresses([PUBLIC, "10.0.0.5"], host_internal=True)
    check_addresses([PUBLIC], host_internal=False)


async def test_metadata_address_denied_for_internal_host() -> None:
    for answer in (
        ["169.254.169.254"],
        ["fe80::1"],
        ["fd00:ec2::254"],
        ["100.100.100.200"],
        ["0.0.0.0"],
        ["224.0.0.1"],
        ["255.255.255.255"],
        ["10.0.0.5", "169.254.169.254"],  # one address of several is enough
        [PUBLIC, "fd00:ec2::254"],
    ):
        wire = Wire()
        async with client(wire, allowed=["api:8000"], resolver=Resolver({"api": [answer]})) as http:
            with pytest.raises(EgressDenied) as denied:
                await http.get("http://api:8000/")
        assert denied.value.reason == "address_forbidden" and wire.sent == [], answer


async def test_dns_rebinding_uses_first_resolution() -> None:
    # The name answers a public address, then loopback: the connection goes to the first answer, taken once.
    wire, resolver = Wire(), Resolver({HOST: [[PUBLIC], ["127.0.0.1"]]})
    async with client(wire, resolver=resolver) as http:
        await http.get(f"http://{HOST}/")
    [sent] = wire.sent
    assert sent.url.host == PUBLIC and sent.headers["host"] == HOST
    assert resolver.asked == [(HOST, 80)]
    assert "sni_hostname" not in sent.extensions  # plain http: no TLS, no SNI


async def test_ipv6_answer_is_connected_to_in_brackets() -> None:
    wire = Wire()
    resolver = Resolver({HOST: [["2606:2800:220:1:248:1893:25c8:1946"]]})
    async with client(wire, allowed=[f"{HOST}:8443"], resolver=resolver) as http:
        await http.get(f"https://{HOST}:8443/")
    [sent] = wire.sent
    assert sent.url.host == "2606:2800:220:1:248:1893:25c8:1946" and sent.url.port == 8443
    assert sent.headers["host"] == f"{HOST}:8443"


async def test_a_tool_supplied_sni_is_replaced() -> None:
    wire = Wire()
    async with client(wire) as http:
        await http.get(f"https://{HOST}/", extensions={"sni_hostname": "evil.example.net"})
    assert wire.sent[0].extensions["sni_hostname"] == HOST


async def test_through_a_proxy_the_checks_run_and_the_name_is_sent() -> None:
    wire, resolver = Wire(), Resolver({HOST: [[PUBLIC]]})
    async with client(wire, resolver=resolver, proxy="http://proxy.internal:3128") as http:
        await http.get(f"https://{HOST}/")
        with pytest.raises(EgressDenied):
            await http.get("https://evil.example.net/")
    [sent] = wire.sent
    # The proxy connects; the request names the host, so TLS is verified against the name, not an address.
    assert sent.url.host == HOST and "sni_hostname" not in sent.extensions
    assert resolver.asked == [(HOST, 443)]


async def test_environment_proxies_and_netrc_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    wire = Wire()
    async with client(wire) as http:
        assert (await http.get(f"https://{HOST}/")).status_code == 200
    assert len(wire.sent) == 1  # through our transport, not a mount the environment added


async def test_failed_name_resolution_sends_nothing() -> None:
    wire = Wire()
    async with client(wire, resolver=Resolver({HOST: OSError("SERVFAIL")})) as http:
        with pytest.raises(httpx.ConnectError):
            await http.get(f"https://{HOST}/")
    async with client(wire, resolver=Resolver({HOST: [[]]})) as http:
        with pytest.raises(httpx.ConnectError):
            await http.get(f"https://{HOST}/")
    assert wire.sent == []


# ------------------------------------------------------------------------------------------ the body


async def test_response_over_cap_aborted() -> None:
    chunks_read = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal chunks_read
        while True:
            chunks_read += 1
            yield b"x" * 256

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            async for chunk in endless():
                yield chunk

    wire = Wire(lambda request: httpx.Response(200, stream=Stream()))
    async with client(wire, max_bytes=1024) as http:
        with pytest.raises(ToolError) as error:
            await http.get(f"https://{HOST}/big")
    assert error.value.code == "tool.upstream_error"
    assert error.value.details == {"reason": "response_too_large"}
    assert chunks_read <= 6  # stopped just past the cap, not read to the end
    # Exactly at the cap is fine.
    async with client(Wire(lambda r: httpx.Response(200, content=b"y" * 1024)), max_bytes=1024) as http:
        assert len((await http.get(f"https://{HOST}/")).content) == 1024


async def test_compressed_body_is_capped_after_inflating() -> None:
    bomb = gzip.compress(b"0" * 100_000)
    assert len(bomb) < 1024
    wire = Wire(lambda request: httpx.Response(200, content=bomb, headers={"Content-Encoding": "gzip"}))
    async with client(wire, max_bytes=1024) as http:
        with pytest.raises(ToolError) as error:
            await http.get(f"https://{HOST}/")
    assert error.value.details == {"reason": "response_too_large"}
    small = zlib.compress(b'{"ok": true}')
    wire = Wire(lambda request: httpx.Response(200, content=small, headers={"Content-Encoding": "deflate"}))
    async with client(wire) as http:
        response = await http.get(f"https://{HOST}/")
    assert response.json() == {"ok": True} and "content-encoding" not in response.headers


async def test_unknown_content_coding_is_not_read() -> None:
    wire = Wire(lambda request: httpx.Response(200, content=b"\x00\x01", headers={"Content-Encoding": "br"}))
    async with client(wire) as http:
        with pytest.raises(ToolError) as error:
            await http.get(f"https://{HOST}/")
    assert error.value.details == {"reason": "unsupported_content_encoding"}


async def test_the_deadline_bounds_the_whole_exchange() -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    async with client(slow, deadline=0.05) as http:
        with pytest.raises((TimeoutError, httpx.TimeoutException)):
            await http.get(f"https://{HOST}/")
    # Past the deadline before sending: nothing goes out.
    wire, now = Wire(), [0.0]
    async with client(wire, deadline=1.0, monotonic=lambda: now[0]) as http:
        now[0] = 2.0
        with pytest.raises(httpx.ConnectTimeout):
            await http.get(f"https://{HOST}/")
    assert wire.sent == []


# -------------------------------------------------------------------------- a write: sent or not sent


def raising(exc: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def respond(request: httpx.Request) -> httpx.Response:
        raise exc

    return respond


async def test_write_connect_error_is_upstream_unavailable() -> None:
    for exc in (httpx.ConnectError("refused"), httpx.ConnectTimeout("slow"), httpx.PoolTimeout("full")):
        async with client(Wire(raising(exc)), side_effect=True) as http:
            with pytest.raises(ToolError) as error:
                await http.post(f"https://{HOST}/orders", json={"n": 1})
        assert error.value.code == "tool.upstream_unavailable", exc
    # A name that does not resolve: nothing was sent either.
    async with client(Wire(), side_effect=True, resolver=Resolver({HOST: OSError("NXDOMAIN")})) as http:
        with pytest.raises(ToolError) as error:
            await http.post(f"https://{HOST}/orders", json={"n": 1})
    assert error.value.code == "tool.upstream_unavailable"
    # A refusal is a refusal, not an outage.
    async with client(Wire(), side_effect=True) as http:
        with pytest.raises(EgressDenied):
            await http.post("https://evil.example.net/orders", json={"n": 1})


async def test_write_read_timeout_is_outcome_unknown() -> None:
    for exc in (httpx.ReadTimeout("no answer"), httpx.WriteTimeout("stalled")):
        async with client(Wire(raising(exc)), side_effect=True) as http:
            with pytest.raises(ToolError) as error:
                await http.post(f"https://{HOST}/orders", json={"n": 1})
        assert error.value.code == "tool.outcome_unknown", exc

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(201)

    async with client(slow, side_effect=True, deadline=0.05) as http:
        with pytest.raises(ToolError) as error:
            await http.post(f"https://{HOST}/orders", json={"n": 1})
    assert error.value.code == "tool.outcome_unknown"


async def test_write_connection_lost_after_send_is_outcome_unknown() -> None:
    for exc in (
        httpx.ReadError("reset"),
        httpx.RemoteProtocolError("closed"),
        httpx.WriteError("broken pipe"),
    ):
        async with client(Wire(raising(exc)), side_effect=True) as http:
            with pytest.raises(ToolError) as error:
                await http.post(f"https://{HOST}/orders", json={"n": 1})
        assert error.value.code == "tool.outcome_unknown", exc

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b'{"id": '
            raise httpx.ReadError("connection reset mid-body")

    async with client(Wire(lambda r: httpx.Response(201, stream=Broken())), side_effect=True) as http:
        with pytest.raises(ToolError) as error:
            await http.post(f"https://{HOST}/orders", json={"n": 1})
    assert error.value.code == "tool.outcome_unknown"


async def test_write_5xx_is_outcome_unknown() -> None:
    for status in (500, 502, 503, 504):
        async with client(
            Wire(lambda r, s=status: httpx.Response(s, text="upstream text")),  # type: ignore[misc]
            side_effect=True,
        ) as http:
            with pytest.raises(ToolError) as error:
                await http.post(f"https://{HOST}/orders", json={"n": 1})
        assert error.value.code == "tool.outcome_unknown"
        assert "upstream text" not in str(error.value) and error.value.details == {"reason": "upstream_5xx"}


async def test_write_4xx_is_a_definite_answer() -> None:
    for status in (400, 404, 409, 422, 429):
        wire = Wire(lambda r, s=status: httpx.Response(s, json={"error": "refused"}))  # type: ignore[misc]
        async with client(wire, side_effect=True) as http:
            response = await http.post(f"https://{HOST}/orders", json={"n": 1})
        assert response.status_code == status and response.json() == {"error": "refused"}
    # A 2xx whose body cannot be read is not a definite answer for a write.
    big = Wire(lambda r: httpx.Response(201, content=b"z" * 2048))
    async with client(big, side_effect=True, max_bytes=1024) as http:
        with pytest.raises(ToolError) as error:
            await http.post(f"https://{HOST}/orders", json={"n": 1})
    assert error.value.code == "tool.outcome_unknown"
    # A 4xx whose body is too large is still the answer it states.
    big4 = Wire(lambda r: httpx.Response(409, content=b"z" * 2048))
    async with client(big4, side_effect=True, max_bytes=1024) as http:
        response = await http.post(f"https://{HOST}/orders", json={"n": 1})
    assert response.status_code == 409 and response.content == b""


async def test_read_failures_are_unchanged() -> None:
    for exc in (
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("no answer"),
        httpx.RemoteProtocolError("closed"),
    ):
        async with client(Wire(raising(exc))) as http:
            with pytest.raises(type(exc)):
                await http.get(f"https://{HOST}/")
    async with client(Wire(lambda r: httpx.Response(503))) as http:
        assert (await http.get(f"https://{HOST}/")).status_code == 503
    async with client(Wire(), resolver=Resolver({HOST: OSError("NXDOMAIN")})) as http:
        with pytest.raises(httpx.ConnectError):
            await http.get(f"https://{HOST}/")


async def test_an_unexpected_inner_failure_of_a_write_is_outcome_unknown() -> None:
    async with client(Wire(raising(RuntimeError("bug"))), side_effect=True) as http:
        with pytest.raises(ToolError) as error:
            await http.post(f"https://{HOST}/orders", json={"n": 1})
    assert error.value.code == "tool.outcome_unknown" and error.value.details == {"reason": "RuntimeError"}
    async with client(Wire(raising(RuntimeError("bug")))) as http:
        with pytest.raises(RuntimeError):
            await http.get(f"https://{HOST}/")


# ------------------------------------------------------------------------------------ redirects, credentials

CREDENTIALS = {
    "Authorization": "Bearer test-token-not-real-0001",
    "Proxy-Authorization": "Basic dGVzdDp0ZXN0",
    "Cookie": "session=test-cookie-0001",
    "X-Api-Key": "test-api-key-not-real-0001",
}
OTHER = "other.example.com"


def hops(*locations: str) -> Callable[[httpx.Request], httpx.Response]:
    """Answers the n-th request with a redirect to the n-th location, then 200."""
    count = [0]

    def respond(request: httpx.Request) -> httpx.Response:
        count[0] += 1
        if count[0] <= len(locations):
            return httpx.Response(302, headers={"Location": locations[count[0] - 1]})
        return httpx.Response(200, json={"ok": True})

    return respond


def carried(request: httpx.Request) -> set[str]:
    return {name for name in CREDENTIALS if name.lower() in request.headers}


async def follow(start: str, *locations: str) -> list[httpx.Request]:
    wire = Wire(hops(*locations))
    resolver = Resolver({HOST: [[PUBLIC]], OTHER: [[PUBLIC_2]]})
    async with client(
        wire, allowed=[HOST, f"{HOST}:8443", OTHER], resolver=resolver, credential_headers=["X-Api-Key"]
    ) as http:
        response = await http.get(start, headers={**CREDENTIALS, "X-Trace": "kept"})
    assert response.status_code == 200
    return wire.sent


async def test_credentials_are_not_sent_to_another_origin() -> None:
    everything = set(CREDENTIALS)
    # To another listed host: none of them arrive; an ordinary header does.
    first, second = await follow(f"https://{HOST}/start", f"https://{OTHER}/landing")
    assert carried(first) == everything and carried(second) == set()
    assert second.headers["host"] == OTHER and second.headers["x-trace"] == "kept"
    # The same host on another port, and http to https of the same host: other origins too.
    assert [carried(r) for r in await follow(f"https://{HOST}/a", f"https://{HOST}:8443/b")] == [
        everything,
        set(),
    ]
    assert [carried(r) for r in await follow(f"http://{HOST}/a", f"https://{HOST}/b")] == [everything, set()]
    # Within the origin they are kept.
    assert [carried(r) for r in await follow(f"https://{HOST}/a", "/b", f"https://{HOST}:443/c")] == [
        everything,
        everything,
        everything,
    ]
    # Dropped once, they are not added again when a later hop comes back to the first origin.
    sent = await follow(f"https://{HOST}/a", f"https://{OTHER}/b", f"https://{HOST}/c")
    assert [carried(r) for r in sent] == [everything, set(), set()]


@pytest.mark.parametrize(
    ("status", "method", "then", "keeps_body"),
    [
        (303, "POST", "GET", False),
        (302, "POST", "GET", False),
        (301, "POST", "GET", False),
        (301, "PUT", "PUT", True),
        (307, "POST", "POST", True),
        (308, "PUT", "PUT", True),
        (303, "HEAD", "HEAD", False),
    ],
)
async def test_redirect_method_and_body_follow_httpx(
    status: int, method: str, then: str, keeps_body: bool
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(status, headers={"Location": "/next"})
        return httpx.Response(200)

    wire = Wire(respond)
    async with client(wire) as http:
        content = None if method == "HEAD" else b'{"n": 1}'
        await http.request(method, f"https://{HOST}/start", content=content)
    first, second = wire.sent
    assert second.method == then and second.url.path == "/next"
    assert second.content == (first.content if keeps_body else b"")
    if not keeps_body:
        assert "content-length" not in second.headers or second.headers["content-length"] == "0"


async def test_a_write_whose_later_hop_fails_is_outcome_unknown() -> None:
    # The first request was written: whatever stops a later hop, the outcome of the write is not known.
    def connect_fails(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/orders":
            return httpx.Response(303, headers={"Location": "/orders/1"})
        raise httpx.ConnectError("refused")

    async with client(Wire(connect_fails), side_effect=True) as http:
        with pytest.raises(ToolError) as error:
            await http.post(f"https://{HOST}/orders", json={"n": 1})
    assert error.value.code == "tool.outcome_unknown" and error.value.details == {"reason": "ConnectError"}
    refused = Wire(lambda request: httpx.Response(303, headers={"Location": "https://evil.example.net/x"}))
    async with client(refused, side_effect=True) as http:
        with pytest.raises(ToolError) as error:
            await http.post(f"https://{HOST}/orders", json={"n": 1})
    assert error.value.code == "tool.outcome_unknown" and error.value.details == {
        "reason": "redirect_refused"
    }
    endless = Wire(lambda request: httpx.Response(307, headers={"Location": "/again"}))
    async with client(endless, side_effect=True) as http:
        with pytest.raises(ToolError) as error:
            await http.post(f"https://{HOST}/orders", json={"n": 1})
    assert error.value.code == "tool.outcome_unknown" and len(endless.sent) == 4


async def test_one_deadline_bounds_the_whole_chain() -> None:
    now = [0.0]

    def slow_first_hop(request: httpx.Request) -> httpx.Response:
        now[0] = 10.0  # the first hop used up the deadline
        return httpx.Response(302, headers={"Location": "/next"})

    wire = Wire(slow_first_hop)
    async with client(wire, deadline=5.0, monotonic=lambda: now[0]) as http:
        with pytest.raises(httpx.ConnectTimeout):
            await http.get(f"https://{HOST}/start")
    assert len(wire.sent) == 1
    now[0] = 0.0
    wire = Wire(slow_first_hop)
    async with client(wire, deadline=5.0, monotonic=lambda: now[0], side_effect=True) as http:
        with pytest.raises(ToolError) as error:
            await http.post(f"https://{HOST}/start", json={})
    assert error.value.code == "tool.outcome_unknown" and len(wire.sent) == 1


async def test_a_tool_asking_httpx_to_follow_still_goes_through_every_check() -> None:
    wire = Wire(lambda request: httpx.Response(302, headers={"Location": "http://evil.example.net/"}))
    async with client(wire) as http:
        with pytest.raises(EgressDenied):
            await http.get(f"https://{HOST}/", follow_redirects=True)
    assert len(wire.sent) == 1


# ------------------------------------------------------------------------------------------ ports (round 3)


async def test_an_entry_without_a_port_admits_the_schemes_own_only() -> None:
    wire = Wire()
    resolver = Resolver({HOST: [[PUBLIC]]})
    async with client(wire, allowed=[HOST], resolver=resolver) as http:
        assert (await http.get(f"https://{HOST}/")).status_code == 200
        assert (await http.get(f"http://{HOST}/")).status_code == 200
        assert (await http.get(f"https://{HOST}:443/")).status_code == 200
        for url in (
            f"https://{HOST}:8443/",
            f"http://{HOST}:8000/",
            f"https://{HOST}:80/",
            f"http://{HOST}:443/",
        ):
            with pytest.raises(EgressDenied) as denied:
                await http.get(url)
            assert denied.value.reason == "host_not_allowed", url
    # Refused before any lookup, as another host would be.
    assert len(wire.sent) == 3 and len(resolver.asked) == 3


async def test_an_entry_with_a_port_admits_that_port_only() -> None:
    wire = Wire()
    resolver = Resolver({"api": [["10.0.0.5"]], "::1": [["::1"]]})
    operator = DeploymentHosts(first_party_hosts=["api"], internal_hosts=["::1"])
    async with client(wire, allowed=["api:8000", "[::1]:8080"], resolver=resolver, hosts=operator) as http:
        assert (await http.get("http://api:8000/x")).status_code == 200
        assert (await http.get("http://[::1]:8080/x")).status_code == 200
        for url in ("http://api/x", "http://api:8001/x", "https://api/x", "http://[::1]/x"):
            with pytest.raises(EgressDenied):
                await http.get(url)
    assert [r.headers["host"] for r in wire.sent] == ["api:8000", "[::1]:8080"]


async def test_a_redirect_to_another_port_of_a_listed_host_is_refused() -> None:
    wire = Wire(lambda request: httpx.Response(302, headers={"Location": f"https://{HOST}:8443/admin"}))
    async with client(wire) as http:
        with pytest.raises(EgressDenied) as denied:
            await http.get(f"https://{HOST}/start")
    assert denied.value.reason == "host_not_allowed" and len(wire.sent) == 1
    # Admitted when an entry names that port.
    follows = Wire(hops(f"https://{HOST}:8443/admin"))
    async with client(follows, allowed=[HOST, f"{HOST}:8443"]) as http:
        assert (await http.get(f"https://{HOST}/start")).status_code == 200
    assert [r.url.port for r in follows.sent] == [None, 8443]


@pytest.mark.parametrize("address", ["fec0::1", "fec0:1:2::3", "192.88.99.1", "::ffff:192.88.99.1"])
def test_site_local_and_the_6to4_relay_are_forbidden(address: str) -> None:
    assert classify_address(address) == "forbidden"
