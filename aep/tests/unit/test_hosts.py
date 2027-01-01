import pytest

from aep.common.hosts import DeploymentHosts, is_external, is_internal

pytestmark = pytest.mark.unit

LISTS = DeploymentHosts(first_party_hosts=["api", "cube"], internal_hosts=["localhost", "*.corp.example"])


def test_exact_and_suffix_match() -> None:
    assert is_internal("localhost", LISTS)
    assert is_internal("wiki.corp.example", LISTS)
    assert is_internal("a.b.corp.example", LISTS)
    assert not is_internal("corp.example", LISTS)  # the pattern is `*.suffix`: the bare suffix is not covered
    assert not is_internal("evilcorp.example", LISTS)
    assert not is_internal("wiki.corp.example.evil.test", LISTS)


def test_first_party_is_internal() -> None:
    assert is_internal("api", LISTS) and is_internal("cube", LISTS)
    assert not is_external(["api", "cube"], LISTS)


def test_any_outside_host_makes_external() -> None:
    assert is_external(["api", "api.example.com"], LISTS)
    assert is_external(["api.example.com"], LISTS)


def test_empty_host_list_is_not_external() -> None:
    assert not is_external([], LISTS)


def test_a_wildcard_entry_is_internal_only_when_a_pattern_covers_all_of_it() -> None:
    assert is_internal("*.corp.example", LISTS)
    assert is_internal("*.eu.corp.example", LISTS)  # a shorter suffix pattern covers it
    assert not is_internal("*.example", LISTS)
    assert not is_internal("*", LISTS)
    assert not is_internal("*.other.example", LISTS)


def test_matching_ignores_case() -> None:
    assert is_internal("WIKI.Corp.Example", LISTS)


def test_settings_satisfy_the_same_interface(settings) -> None:  # type: ignore[no-untyped-def]
    assert is_internal("localhost", settings)
    assert is_external(["example.com"], settings)


def test_first_party_accepts_a_suffix_pattern_as_well() -> None:
    lists = DeploymentHosts(first_party_hosts=["*.svc.corp.example"], internal_hosts=[])
    assert is_internal("cube.svc.corp.example", lists)
    assert not is_internal("svc.corp.example", lists)


def test_too_broad_patterns() -> None:
    from aep.common.hosts import is_too_broad

    assert is_too_broad("*") and is_too_broad("*.com")
    assert not is_too_broad("*.corp.example") and not is_too_broad("api") and not is_too_broad("localhost")


def test_host_matches_is_the_one_matcher() -> None:
    from aep.common.hosts import host_matches

    assert host_matches("a.example.org", "*.example.org") and host_matches("a.b.example.org", "*.Example.org")
    assert not host_matches("example.org", "*.example.org")  # never the suffix itself
    assert not host_matches("badexample.org", "*.example.org")
    assert not host_matches("a.example.org.evil.test", "*.example.org")
    assert host_matches("API", "api") and not host_matches("api2", "api")
    # Forms no list may hold match nothing, whatever the host.
    for pattern in ("*", "*.com", "a.*.org", "*example.org", "**.example.org", "*.*.org", ""):
        assert not host_matches("a.example.org", pattern), pattern
        assert not host_matches("x.a.b.org", pattern), pattern
    # IP literals are exact only: a pattern never admits an address.
    assert (
        host_matches("10.0.0.5", "10.0.0.5") and host_matches("::1", "[::1]") and host_matches("[::1]", "::1")
    )
    assert not host_matches("1.10.0.5", "*.0.5") and not host_matches("1.2.0.5", "*.2.0.5")
    assert not host_matches("*.example.org", "*.example.org")  # a host is never a pattern


def test_host_entries() -> None:
    from aep.common.hosts import is_host_entry

    for good in (
        "api",
        "api.example.com",
        "aep_api",
        "10.0.0.5",
        "::1",
        "[::1]",
        "*.example.org",
        "*.a.b.example",
    ):
        assert is_host_entry(good), good
    for bad in (
        "*",
        "*.com",
        "a.*.org",
        "*example.org",
        "https://api.example.com",
        "api.example.com:0",
        "api.example.com:65536",
        "api.example.com:080",
        "api.example.com:",
        "api.example.com:http",
        "[::1]8080",
        "[::1",
        "api.example.com/path",
        "api.example.com.",
        " api",
        "",
        "[api]",
        "-api",
        "a..b",
        "user@api",
    ):
        assert not is_host_entry(bad), bad


def test_entries_may_name_a_port() -> None:
    from aep.common.hosts import is_host_entry

    for good in (
        "api:8000",
        "api.example.com:443",
        "10.0.0.5:8080",
        "[::1]:8080",
        "*.example.org:8443",
        "a:65535",
    ):
        assert is_host_entry(good), good


def test_entry_admits_host_and_port() -> None:
    from aep.common.hosts import entry_admits

    # Without a port: the scheme's own, and no other.
    assert entry_admits("api.example.com", "api.example.com", None, "https")
    assert entry_admits("api.example.com", "api.example.com", 443, "https")
    assert entry_admits("api.example.com", "api.example.com", 80, "http")
    assert not entry_admits("api.example.com", "api.example.com", 8443, "https")
    assert not entry_admits("api.example.com", "api.example.com", 443, "http")
    assert not entry_admits("api.example.com", "api.example.com", 443, "ftp")
    # With one: that port, whatever the scheme.
    assert entry_admits("api:8000", "api", 8000, "http") and entry_admits("api:8000", "api", 8000, "https")
    assert not entry_admits("api:8000", "api", None, "http") and not entry_admits(
        "api:8000", "api", 8001, "http"
    )
    assert entry_admits("[::1]:8080", "::1", 8080, "http") and not entry_admits(
        "[::1]:8080", "::1", 80, "http"
    )
    assert entry_admits("*.example.org:8443", "a.example.org", 8443, "https")
    assert not entry_admits("*.example.org:8443", "example.org", 8443, "https")
    # A malformed port part admits nothing.
    for entry in ("api:", "api:0", "api:99999", "api:x", "[::1"):
        assert not entry_admits(entry, "api", 80, "http"), entry


def test_the_inside_questions_ignore_a_port() -> None:
    lists = DeploymentHosts(first_party_hosts=["api:8000"], internal_hosts=["*.corp.example"])
    assert is_internal("api", lists) and is_internal("api:9000", lists)
    assert is_internal("wiki.corp.example:8443", lists) and is_internal("*.eu.corp.example:443", lists)
    assert not is_external(["api:8000", "wiki.corp.example:8443"], lists)
    assert is_external(["api:8000", "example.com:443"], lists)
