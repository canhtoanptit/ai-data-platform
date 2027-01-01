import functools
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import AliasChoices, ValidationError

from aep.common.settings import Settings, SettingsError, load_settings

pytestmark = pytest.mark.unit

# Each test starts from the `settings` fixture so the shell's AEP_ variables cannot leak in.


def _prod(**override: Any) -> Settings:
    """A production configuration that passes `validate_for_env()`; a test breaks one thing in it."""
    values: dict[str, Any] = {
        "env": "prod",
        "db_runtime_url": "postgresql+asyncpg://app:s3cret-a@db.internal:5432/aep",
        "db_control_url": "postgresql+asyncpg://control:s3cret-b@db.internal:5432/aep",
        "db_ops_url": "postgresql+asyncpg://ops:s3cret-c@db.internal:5432/aep",
        "db_migrations_url": "postgresql+psycopg://migrator:s3cret-d@db.internal:5432/aep",
        "model_gateway_key": "sk-live-1",
        "model_key_secret": "a-real-secret",
        "operator_tenant": "operations",
        "cell_region": "eu",
        "auth_allowed_clients": "aep-portal,aep-console",
    }
    values.update(override)
    return Settings(**values)


def test_defaults_load_with_only_the_environment_named(settings: Settings) -> None:
    assert settings.env == "test"
    assert settings.http_port == 8100
    assert settings.metrics_port == 9464
    assert settings.cors_origins == ["http://localhost:3000", "http://localhost:5173"]
    assert settings.db_runtime_url == "postgresql+asyncpg://aep_app:aep_app@localhost:5440/aep"
    assert settings.auth_group_attributes == {
        "team": "/teams",
        "department": "/departments",
        "region": "/regions",
    }
    assert settings.reconcile_delays_s == [5, 30, 120]
    assert settings.packs_autoload == []  # `test` autoloads nothing
    assert settings.registry_auto_approve is True
    assert settings.operator_tenant == "acme"
    assert settings.eval_gate_mode == "mock"
    assert settings.otel_service_name == "aep-api"
    settings.validate_for_env()  # the local defaults are valid where they are meant to be used


def test_refuses_to_start_without_an_environment(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    # A deployment that forgets AEP_ENV must not quietly become `dev` (02 §19).
    monkeypatch.delenv("AEP_ENV")
    with pytest.raises(ValidationError):
        Settings()
    with pytest.raises(SettingsError) as refused:
        load_settings()
    assert str(refused.value) == "AEP_ENV must be set: dev, test, staging or prod"
    monkeypatch.setenv("AEP_ENV", "production")
    with pytest.raises(
        SettingsError, match=r"^AEP_ENV must be one of dev, test, staging or prod, not 'production'$"
    ):
        load_settings()


def test_a_refused_configuration_is_one_line_without_values(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AEP_HTTP_PORT", "not-a-port")
    with pytest.raises(SettingsError) as refused:
        load_settings(db_runtime_url=123)
    message = str(refused.value)
    assert "\n" not in message and message.startswith("invalid configuration: ")
    assert "AEP_HTTP_PORT" in message and "AEP_DB_RUNTIME_URL" in message
    assert "not-a-port" not in message  # a value is never repeated: it may be a password
    monkeypatch.delenv("AEP_HTTP_PORT")
    assert load_settings().env == "test"


def test_defaults_that_depend_on_the_environment(settings: Settings) -> None:
    prod = _prod()
    assert prod.registry_auto_approve is False
    assert prod.eval_gate_mode == "live"
    assert prod.operator_tenant == "operations"
    assert Settings(env="prod").operator_tenant is None
    assert Settings(env="prod").db_purge_url is None
    assert settings.db_purge_url is not None


def test_environment_variables_are_read(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AEP_HTTP_PORT", "9000")
    monkeypatch.setenv("AEP_CORS_ORIGINS", "https://a.example, https://b.example")
    monkeypatch.setenv("AEP_TXN_RETIRING_KEYS", "dev-0=/keys/old.pem")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "aep-worker")
    reloaded = Settings()
    assert reloaded.http_port == 9000
    assert reloaded.cors_origins == ["https://a.example", "https://b.example"]
    assert reloaded.txn_retiring_keys == {"dev-0": "/keys/old.pem"}
    assert reloaded.otel_service_name == "aep-worker"


def test_a_valid_production_configuration_passes(settings: Settings) -> None:
    _prod().validate_for_env()


@pytest.mark.parametrize(
    ("override", "variable"),
    [
        ({"policy_engine": "static"}, "AEP_POLICY_ENGINE"),
        ({"model_gateway": "fake"}, "AEP_MODEL_GATEWAY"),
        ({"registry_auto_approve": True}, "AEP_REGISTRY_AUTO_APPROVE"),
        ({"packs_autoload": "sample_pack"}, "AEP_PACKS_AUTOLOAD"),
        ({"model_gateway_key": "sk-aep-dev-master"}, "AEP_MODEL_GATEWAY_KEY"),
        ({"content_capture": "full"}, "AEP_CONTENT_CAPTURE"),
        ({"internal_hosts": "*"}, "AEP_INTERNAL_HOSTS"),
        ({"internal_hosts": "*.com"}, "AEP_INTERNAL_HOSTS"),
        ({"admin_two_person": False}, "AEP_ADMIN_TWO_PERSON"),
        ({"auth_allowed_clients": ""}, "AEP_AUTH_ALLOWED_CLIENTS"),
        ({"auth_allowed_clients": "aep-portal,aep-dev-cli"}, "AEP_AUTH_ALLOWED_CLIENTS"),
        ({"operator_tenant": ""}, "AEP_OPERATOR_TENANT"),
        ({"cell_region": "any"}, "AEP_CELL_REGION"),
        ({"tenant_purge_grace_days": 6}, "AEP_TENANT_PURGE_GRACE_DAYS"),
        ({"model_key_secret": "dev-only-model-key-secret"}, "AEP_MODEL_KEY_SECRET"),
    ],
)
def test_prod_refuses(settings: Settings, override: dict[str, Any], variable: str) -> None:
    with pytest.raises(ValueError, match=variable):
        _prod(**override).validate_for_env()


@pytest.mark.parametrize("env", ["staging", "prod"])
def test_prod_refuses_two_person_off(settings: Settings, env: str) -> None:
    """Without a second person a sensitive grant is one person's act; only development may (02 §21.3)."""
    with pytest.raises(ValueError, match="AEP_ADMIN_TWO_PERSON=false is refused when AEP_ENV=" + env):
        _prod(env=env, admin_two_person=False).validate_for_env()
    _prod(env=env).validate_for_env()  # on, the default
    for development in ("dev", "test"):
        Settings(env=development, admin_two_person=False).validate_for_env()


def test_prod_refuses_unset_operator_tenant(settings: Settings) -> None:
    values = _prod().model_dump()
    values["operator_tenant"] = None
    with pytest.raises(ValueError, match="AEP_OPERATOR_TENANT"):
        Settings(**values).validate_for_env()


def test_prod_refuses_empty_allowed_clients(settings: Settings) -> None:
    for empty in ("", " , "):
        with pytest.raises(ValueError, match="AEP_AUTH_ALLOWED_CLIENTS"):
            _prod(auth_allowed_clients=empty).validate_for_env()


def test_prod_refuses_dev_cli_client(settings: Settings) -> None:
    # The development client signs in with a redirect where nothing listens; it exists in the dev realm only.
    with pytest.raises(ValueError, match="AEP_AUTH_ALLOWED_CLIENTS"):
        _prod(auth_allowed_clients="aep-portal,aep-dev-cli").validate_for_env()
    with pytest.raises(ValueError, match="AEP_AUTH_ALLOWED_CLIENTS"):
        _prod(auth_allowed_clients="aep-dev-cli").validate_for_env()
    Settings(env="dev", auth_allowed_clients="aep-portal,aep-dev-cli").validate_for_env()


def test_dev_defaults_operator_tenant_to_acme(settings: Settings) -> None:
    for env in ("dev", "test"):
        assert Settings(env=env).operator_tenant == "acme"
        assert Settings(env=env, operator_tenant="operations").operator_tenant == "operations"
    assert Settings(env="staging").operator_tenant is None


def test_prod_refuses_cell_region_any(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_CELL_REGION"):
        _prod(cell_region="any").validate_for_env()
    with pytest.raises(ValueError, match="AEP_CELL_REGION"):
        _prod(cell_region="any", env="staging").validate_for_env()
    _prod(cell_region="eu").validate_for_env()


def test_refuses_an_algorithm_list_that_is_not_asymmetric_everywhere(settings: Settings) -> None:
    # With HS256 allowed, the identity provider's public key would work as an HMAC secret (04 §3.1 check 1).
    for env in ("dev", "test", "prod"):
        build: Callable[..., Settings] = _prod if env == "prod" else functools.partial(Settings, env=env)
        for algorithms in ("RS256,HS256", "none", "HS512", " "):
            with pytest.raises(ValueError, match="AEP_AUTH_ALGORITHMS"):
                build(auth_algorithms=algorithms).validate_for_env()
        build(auth_algorithms="RS256,PS256,ES256").validate_for_env()


def test_prod_refuses_static_policy(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_POLICY_ENGINE"):
        _prod(policy_engine="static").validate_for_env()


def test_dev_refuses_static_policy(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_POLICY_ENGINE"):
        Settings(env="dev", policy_engine="static").validate_for_env()
    Settings(env="test", policy_engine="static").validate_for_env()


def test_dev_refuses_fake_model_gateway(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_MODEL_GATEWAY"):
        Settings(env="dev", model_gateway="fake").validate_for_env()
    Settings(env="test", model_gateway="fake").validate_for_env()


def test_prod_refuses_dev_model_key_secret(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_MODEL_KEY_SECRET"):
        _prod(model_key_secret="dev-only-model-key-secret").validate_for_env()


def test_prod_refuses_fake_model_gateway(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_MODEL_GATEWAY"):
        _prod(model_gateway="fake").validate_for_env()


def test_prod_refuses_auto_approve(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_REGISTRY_AUTO_APPROVE"):
        _prod(registry_auto_approve=True).validate_for_env()


def test_prod_refuses_autoload(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_PACKS_AUTOLOAD"):
        _prod(packs_autoload="sample_pack").validate_for_env()


@pytest.mark.parametrize(
    ("field", "variable"),
    [
        ("db_runtime_url", "AEP_DB_RUNTIME_URL"),
        ("db_control_url", "AEP_DB_CONTROL_URL"),
        ("db_ops_url", "AEP_DB_OPS_URL"),
        ("db_migrations_url", "AEP_DB_MIGRATIONS_URL"),
        ("db_purge_url", "AEP_DB_PURGE_URL"),
    ],
)
def test_prod_refuses_dev_database_password(settings: Settings, field: str, variable: str) -> None:
    dev_url = "postgresql+asyncpg://aep_app:aep_app@localhost:5440/aep"
    with pytest.raises(ValueError, match=variable):
        _prod(**{field: dev_url}).validate_for_env()


def test_prod_refuses_dev_gateway_key(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_MODEL_GATEWAY_KEY"):
        _prod(model_gateway_key="sk-aep-dev-master").validate_for_env()


def test_prod_refuses_full_content_capture(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_CONTENT_CAPTURE"):
        _prod(content_capture="full").validate_for_env()


def test_content_capture_accepts_three_values(settings: Settings) -> None:
    for env in ("dev", "test"):
        for value in ("metadata_only", "reference", "full"):
            loaded = Settings(env=env, content_capture=value)
            assert loaded.content_capture == value
            loaded.validate_for_env()
    for bad in ("", "none", "FULL", "metadata"):
        with pytest.raises(ValidationError):
            Settings(env="dev", content_capture=bad)


def test_prod_allows_reference_content_capture(settings: Settings) -> None:
    _prod(content_capture="reference").validate_for_env()
    with pytest.raises(ValueError, match="AEP_CONTENT_CAPTURE"):
        _prod(content_capture="full").validate_for_env()


def test_dev_allows_what_prod_refuses(settings: Settings) -> None:
    Settings(env="dev", cell_region="any").validate_for_env()


def test_staging_is_not_a_development_environment(settings: Settings) -> None:
    with pytest.raises(ValueError, match="AEP_PACKS_AUTOLOAD"):
        # Staging has no autoload by default, so the test names one: staging refuses what dev allows.
        Settings(env="staging", packs_autoload="sample_pack").validate_for_env()


def test_detector_host_must_be_first_party_or_internal_everywhere(settings: Settings) -> None:
    for env in ("dev", "prod"):
        build: Callable[..., Settings] = Settings if env == "dev" else _prod
        build(guard_detector_url="http://localhost:9000/scan").validate_for_env()
        build(guard_detector_url="http://api:9000/scan").validate_for_env()
        with pytest.raises(ValueError, match="AEP_GUARD_DETECTOR_URL"):
            build(guard_detector_url="https://detector.example.org/scan").validate_for_env()
    _prod(internal_hosts="*.corp.example", guard_detector_url="https://d.corp.example/x").validate_for_env()


def test_allowed_clients_default(settings: Settings) -> None:
    assert settings.auth_allowed_clients == ["aep-portal", "aep-console", "aep-dev-cli"]


def test_ranges_are_enforced(settings: Settings) -> None:
    with pytest.raises(ValidationError):
        Settings(sync_timeout_s=4)
    with pytest.raises(ValidationError):
        Settings(reconcile_delays_s="5,30")
    with pytest.raises(ValidationError):
        Settings(txn_ttl_s=301)


@pytest.mark.parametrize(("value", "valid"), [(1, False), (2, True), (3, True), (5, True), (6, False)])
def test_compound_max_parts_is_two_to_five(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, value: int, valid: bool
) -> None:
    """`AEP_COMPOUND_MAX_PARTS` (02 §19, WP-4.5): 3 by default; a compound request answers 2 to 5 parts."""
    assert settings.compound_max_parts == 3
    monkeypatch.setenv("AEP_COMPOUND_MAX_PARTS", str(value))
    if valid:
        assert Settings().compound_max_parts == value
    else:
        with pytest.raises(ValidationError):
            Settings()


# Rows of the 02 §19 table that are not `Settings` fields, with the reason. None today: the two OTEL_* rows
# are standard OpenTelemetry names and are fields with a `validation_alias`.
_NOT_SETTINGS_FIELDS: dict[str, str] = {}


def test_every_documented_variable_has_a_field() -> None:
    text = (Path(__file__).resolve().parents[3] / "docs" / "platform" / "02-contracts.md").read_text("utf-8")
    start = text.index("## 19. Configuration")
    table = text[start : text.index("Start-up validation", start)]
    documented = set(re.findall(r"^\| `((?:AEP|OTEL)_[A-Z0-9_]+)` \|", table, re.M))
    assert len(documented) > 80  # the parser found the table

    fields: set[str] = set()
    for name, info in Settings.model_fields.items():
        alias = info.validation_alias
        if isinstance(alias, AliasChoices):
            fields.update(a for a in alias.choices if isinstance(a, str))
        else:
            fields.add(alias if isinstance(alias, str) else f"AEP_{name.upper()}")

    assert documented - fields - set(_NOT_SETTINGS_FIELDS) == set(), "documented, but no field"
    assert fields - documented == set(), "a field with no row in the table"


@pytest.mark.parametrize("pattern", ["*", "*.com"])
def test_prod_refuses_broad_first_party_pattern(pattern: str) -> None:
    with pytest.raises(ValueError, match="AEP_FIRST_PARTY_HOSTS"):
        _prod(first_party_hosts=pattern).validate_for_env()
    Settings(first_party_hosts=pattern).validate_for_env()  # dev and test keep their latitude


def test_a_first_party_pattern_counts_for_the_detector_host() -> None:
    _prod(
        first_party_hosts="*.svc.corp.example", guard_detector_url="http://det.svc.corp.example/x"
    ).validate_for_env()
    with pytest.raises(ValueError, match="AEP_GUARD_DETECTOR_URL"):
        _prod(
            first_party_hosts="*.svc.corp.example", guard_detector_url="http://det.other.example/x"
        ).validate_for_env()


def test_autoload_default_follows_the_environment(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the development stack installs the sample pack by default; a deployment that never mentions
    the variable starts with none, so production is not refused for a default it did not choose (02 §19)."""
    assert Settings(env="dev").packs_autoload == ["sample_pack"]
    for env in ("test", "staging", "prod"):
        assert Settings(env=env).packs_autoload == []
    assert Settings(env="dev", packs_autoload="").packs_autoload == []  # a value given always wins
    monkeypatch.setenv("AEP_ENV", "dev")
    monkeypatch.setenv("AEP_PACKS_AUTOLOAD", "")
    assert Settings().packs_autoload == []
    monkeypatch.delenv("AEP_PACKS_AUTOLOAD")
    assert Settings().packs_autoload == ["sample_pack"]
    _prod().validate_for_env()  # never names the variable, and is not refused
