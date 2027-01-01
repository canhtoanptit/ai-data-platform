"""Secret references and the two resolvers of WP-3.2 (04 §9.5, 08 §5). Values here are made up."""

from pathlib import Path

import pytest
import structlog
from hypothesis import given, settings
from hypothesis import strategies as st

from aep.common.secrets import (
    EnvSecretResolver,
    FileSecretResolver,
    SecretMissing,
    SecretRef,
    env_variable,
    pack_scope,
    parse_secret_ref,
)

pytestmark = pytest.mark.unit

VALUE = "made-up-secret-value-1234"
OWN = "secret://pack.testing_pack/api_key"


def test_a_reference_names_one_of_three_scopes() -> None:
    assert parse_secret_ref(OWN) == SecretRef("pack.testing_pack", "api_key")
    assert parse_secret_ref("secret://tenant.acme/webhook-signing") == SecretRef(
        "tenant.acme", "webhook-signing"
    )
    assert parse_secret_ref("secret://platform/model-key") == SecretRef("platform", "model-key")
    assert str(parse_secret_ref("secret://tenant.kb-sync/token-v2")) == "secret://tenant.kb-sync/token-v2"
    assert pack_scope("testing_pack") == "pack.testing_pack"
    for bad in (
        "pack.testing_pack/api_key",
        "secret://",
        "secret://testing/api_key",  # a bare scope: whose is it?
        "secret://crm.prod/token",
        "secret://pack/api_key",
        "secret://pack.ab/x",  # a pack id has three characters or more
        "secret://pack.Testing/x",
        "secret://pack.testing-pack/x",  # no '-' in a pack id
        "secret://tenant./x",
        "secret://tenant.-acme/x",
        "secret://platform.x/y",
        "secret://pack.testing_pack",
        "secret://pack.testing_pack/",
        "secret:///api_key",
        "secret://../etc",
        "secret://pack.testing_pack/../../etc/passwd",
        "secret://pack.testing_pack/a/b",
        "secret://pack.testing_pack/..",
        "secret://pack.testing_pack/.hidden",
        "secret://pack.testing_pack/" + "x" * 200,
    ):
        with pytest.raises(ValueError, match="secret"):
            parse_secret_ref(bad)


def test_environment_variable_names() -> None:
    assert env_variable(SecretRef("pack.testing_pack", "api_key")) == "AEP_SECRET_PACK_TESTING_PACK__API_KEY"
    assert env_variable(SecretRef("tenant.acme", "token-v2")) == "AEP_SECRET_TENANT_ACME__TOKEN_V2"
    assert env_variable(SecretRef("platform", "model.key")) == "AEP_SECRET_PLATFORM__MODEL_KEY"


@pytest.mark.parametrize(
    "ref",
    [
        SecretRef("pack.testing_pack", "Api_Key"),  # upper case folds with lower case
        SecretRef("tenant.a-b", "key"),  # would fold like tenant.a_b
        SecretRef("pack.a__b", "key"),  # where does the scope end?
        SecretRef("pack.abc_", "key"),
        SecretRef("pack.testing_pack", "a__b"),
        SecretRef("pack.testing_pack", "a-_b"),
        SecretRef("pack.testing_pack", "a..b"),
    ],
)
def test_a_fold_that_could_be_read_two_ways_is_refused(ref: SecretRef) -> None:
    with pytest.raises(ValueError):
        env_variable(ref)


_PACK_IDS = st.from_regex(r"[a-z][a-z0-9_]{2,40}", fullmatch=True)
_TENANT_IDS = st.from_regex(r"[a-z0-9][a-z0-9_-]{1,62}", fullmatch=True)
_SCOPES = st.one_of(
    _PACK_IDS.map(lambda p: f"pack.{p}"), _TENANT_IDS.map(lambda t: f"tenant.{t}"), st.just("platform")
)
_NAMES = st.from_regex(r"[A-Za-z0-9][A-Za-z0-9._-]{0,20}", fullmatch=True)
# Small alphabets make near-collisions (`a_b` / `a-b`, `a__b`, trailing `_`) likely rather than rare.
_NEAR_SCOPES = st.one_of(
    st.from_regex(r"pack\.[ab][ab_]{2,6}", fullmatch=True),
    st.from_regex(r"tenant\.[ab][ab_-]{1,6}", fullmatch=True),
    st.just("platform"),
)
_NEAR_NAMES = st.from_regex(r"[ab][ab._-]{0,6}", fullmatch=True)


def _variable(ref: SecretRef) -> str | None:
    try:
        return env_variable(ref)
    except ValueError:
        return None


@settings(max_examples=3000)
@given(_NEAR_SCOPES, _NEAR_NAMES, _NEAR_SCOPES, _NEAR_NAMES)
def test_no_two_references_of_different_scopes_read_one_variable(
    scope: str, name: str, scope2: str, name2: str
) -> None:
    """Over small alphabets, where `a_b`/`a-b`, `a__b` and a trailing `_` keep turning up."""
    a, b = _variable(SecretRef(scope, name)), _variable(SecretRef(scope2, name2))
    if a is not None and b is not None and scope != scope2:
        assert a != b, (scope, name, scope2, name2)


@settings(max_examples=2000)
@given(_SCOPES, _NAMES, _SCOPES, _NAMES)
def test_the_scope_is_recovered_from_the_variable(scope: str, name: str, scope2: str, name2: str) -> None:
    """Over the full grammars of 02 §2: a variable the backend reads names one scope."""
    a, b = _variable(SecretRef(scope, name)), _variable(SecretRef(scope2, name2))
    if a is not None and b is not None and scope != scope2:
        assert a != b
        assert a.split("__", 1)[0] != b.split("__", 1)[0]


def _preimages(variable: str) -> set[SecretRef]:
    """Every reference the backend would read through `variable`: each `_` undone as `_`, `-`, `.` or the
    boundary between scope and name — brute force, so a collision is found rather than hoped for."""
    body = variable.removeprefix("AEP_SECRET_")
    found: set[SecretRef] = set()

    def spellings(folded: str) -> set[str]:
        out = {""}
        for char in folded.lower():
            out = {prefix + c for prefix in out for c in (("_", "-", ".") if char == "_" else (char,))}
        return out

    for cut in range(len(body) - 1):
        if body[cut : cut + 2] != "__":
            continue
        scope_fold, name_fold = body[:cut], body[cut + 2 :]
        scopes = {"platform"} if scope_fold == "PLATFORM" else set()
        for prefix, kind in (("PACK_", "pack."), ("TENANT_", "tenant.")):
            if scope_fold.startswith(prefix):
                scopes |= {kind + rest for rest in spellings(scope_fold.removeprefix(prefix))}
        for scope in scopes:
            for name in spellings(name_fold):
                try:
                    ref = parse_secret_ref(f"secret://{scope}/{name}")
                except ValueError:
                    continue
                if _variable(ref) == variable:
                    found.add(ref)
    return found


@settings(max_examples=1500)
@given(_NEAR_SCOPES, _NEAR_NAMES)
def test_every_reference_read_through_a_variable_is_of_one_scope(scope: str, name: str) -> None:
    """Injective across scopes, checked from the variable's side: whatever reads the same variable is a
    reference of the same scope."""
    variable = _variable(SecretRef(scope, name))
    if variable is None:
        return
    assert {ref.scope for ref in _preimages(variable)} == {scope}, variable


async def test_env_resolver() -> None:
    resolver = EnvSecretResolver(
        {"AEP_SECRET_PACK_TESTING_PACK__API_KEY": VALUE, "AEP_SECRET_PACK_TESTING_PACK__EMPTY": ""}
    )
    secret = await resolver.resolve(OWN)
    assert secret.get_secret_value() == VALUE and VALUE not in repr(secret) and VALUE not in str(secret)
    for missing in ("secret://pack.testing_pack/other", "secret://pack.testing_pack/empty"):
        with structlog.testing.capture_logs() as logs, pytest.raises(SecretMissing) as caught:
            await resolver.resolve(missing)
        assert str(caught.value) == missing
        assert logs[0]["event"] == "secret.missing" and logs[0]["secret"] == missing
    with pytest.raises(ValueError):
        await resolver.resolve("not-a-reference")


async def test_an_ambiguous_reference_is_missing_not_read() -> None:
    # The variable `tenant.a_b` would read is set: `tenant.a-b` must not be answered with its value.
    resolver = EnvSecretResolver(
        {"AEP_SECRET_TENANT_A_B__KEY": VALUE, "AEP_SECRET_PACK_TESTING_PACK__API_KEY": VALUE}
    )
    assert (await resolver.resolve("secret://tenant.a_b/key")).get_secret_value() == VALUE
    for ref in ("secret://tenant.a-b/key", "secret://pack.testing_pack/API_KEY"):
        with structlog.testing.capture_logs() as logs, pytest.raises(SecretMissing):
            await resolver.resolve(ref)
        assert logs[0]["event"] == "secret.ambiguous" and VALUE not in str(logs)


async def test_env_resolver_reads_the_process_environment_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEP_SECRET_PACK_TESTING_PACK__FROM_ENV", VALUE)
    assert (
        await EnvSecretResolver().resolve("secret://pack.testing_pack/from_env")
    ).get_secret_value() == VALUE


async def test_file_resolver(tmp_path: Path) -> None:
    own = tmp_path / "pack.testing_pack"
    own.mkdir()
    (own / "api_key").write_text(VALUE + "\n", encoding="utf-8")
    (own / "two_lines").write_text("a\nb\n\n", encoding="utf-8")
    (own / "empty").write_text("\n", encoding="utf-8")
    (own / "adir").mkdir()
    (tmp_path / "outside").write_text("not reachable", encoding="utf-8")
    resolver = FileSecretResolver(tmp_path)
    assert (await resolver.resolve(OWN)).get_secret_value() == VALUE
    # Only the final line break goes: the value is the file's text otherwise.
    assert (await resolver.resolve("secret://pack.testing_pack/two_lines")).get_secret_value() == "a\nb\n"
    with structlog.testing.capture_logs() as logs:
        for missing in (
            "secret://pack.testing_pack/none",
            "secret://pack.testing_pack/empty",
            "secret://pack.testing_pack/adir",
            "secret://pack.other_pack/api_key",  # another scope is another directory
        ):
            with pytest.raises(SecretMissing):
                await resolver.resolve(missing)
    assert all(entry["event"] == "secret.missing" and "backend" in entry for entry in logs)
    assert VALUE not in str(logs)
