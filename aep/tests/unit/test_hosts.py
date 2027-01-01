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
