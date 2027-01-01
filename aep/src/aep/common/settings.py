"""Every configuration variable of 02 §19, with its local default, and the start-up refusals.

Later work packages do not add variables here; they add the refusals, validation and tests for the
variables they use.
"""

import os
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from aep.common.hosts import is_internal, is_too_broad

_NON_PRODUCTION_ENVS = ("dev", "test")

# Passwords of the local compose stack. A deployment that still carries one has not been configured.
_DEV_DB_PASSWORDS = frozenset({"aep_app", "aep_control", "aep_ops", "aep_migrator", "aep_purge"})
_DEV_GATEWAY_KEY = "sk-aep-dev-master"
# The signature algorithms a token may be verified with. Asymmetric only: with a symmetric algorithm allowed,
# the identity provider's *public* key could be used as an HMAC secret by anyone who has read it (04 §3.1).
ASYMMETRIC_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)
# 02 §3.4: the order of `content_capture`, least content first.
CONTENT_CAPTURE_ORDER: tuple[str, ...] = ("metadata_only", "reference", "full")
_DEV_MODEL_KEY_SECRET = "dev-only-model-key-secret"


def _split_list(value: Any) -> Any:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


def _split_pairs(value: Any) -> Any:
    """`a=b,c=d` -> {'a': 'b', 'c': 'd'}."""
    if not isinstance(value, str):
        return value
    pairs: dict[str, str] = {}
    for item in value.split(","):
        if not item.strip():
            continue
        key, sep, rest = item.partition("=")
        if not sep or not key.strip() or not rest.strip():
            raise ValueError(f"expected key=value, got {item.strip()!r}")
        pairs[key.strip()] = rest.strip()
    return pairs


# `NoDecode` stops pydantic-settings reading a comma list as JSON; the validators above parse it.
CommaList = Annotated[list[str], NoDecode]
CommaPairs = Annotated[dict[str, str], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AEP_", extra="ignore")

    # No default: a deployment that forgets to say what it is must not quietly become `dev`, where the seed
    # and the development defaults are allowed (02 §19). `load_settings()` turns its absence into one line.
    env: Literal["dev", "test", "staging", "prod"]
    http_port: int = 8100
    metrics_port: int = 9464
    log_level: str = "INFO"
    cors_origins: CommaList = ["http://localhost:3000", "http://localhost:5173"]

    # Passwords live in these URLs, so none of them is shown by repr().
    db_runtime_url: str = Field("postgresql+asyncpg://aep_app:aep_app@localhost:5440/aep", repr=False)
    db_control_url: str = Field("postgresql+asyncpg://aep_control:aep_control@localhost:5440/aep", repr=False)
    db_ops_url: str = Field("postgresql+asyncpg://aep_ops:aep_ops@localhost:5440/aep", repr=False)
    db_migrations_url: str = Field(
        "postgresql+psycopg://aep_migrator:aep_migrator@localhost:5440/aep", repr=False
    )
    # Dev and test only: filled in by `_fill_env_defaults`; elsewhere the job that runs a purge supplies it.
    db_purge_url: str | None = Field(None, repr=False)
    db_statement_timeout_ms: int = 10000
    valkey_url: str = "redis://localhost:6379/0"

    auth_issuer: str = "http://localhost:8180/realms/aep"
    auth_jwks_url: str = "http://localhost:8180/realms/aep/protocol/openid-connect/certs"
    auth_audience: str = "aep-api"
    auth_algorithms: CommaList = ["RS256"]
    auth_tenant_claim: str = "organization"
    auth_roles_source: Literal["organization", "claim"] = "organization"
    auth_group_attributes: CommaPairs = {"team": "/teams", "department": "/departments", "region": "/regions"}
    auth_roles_claim: str = "roles"
    auth_attribute_claims: CommaList = ["team", "department", "region"]
    auth_allowed_clients: CommaList = ["aep-portal", "aep-console", "aep-dev-cli"]
    auth_dpop_exempt_clients: CommaList = ["aep-console"]
    auth_leeway_seconds: int = 30

    operator_tenant: str | None = None  # `acme` when unset in dev/test; see `_fill_env_defaults`
    admin_max_auth_age_s: int = Field(900, ge=300, le=86400)
    admin_two_person: bool = True
    admin_change_ttl_s: int = 259200
    subject_lock_cache_s: int = Field(30, ge=5, le=300)
    subject_seen_interval_s: int = 600
    policy_input_retention_days: int = Field(30, ge=0)

    cell_id: str = "local"
    cell_region: str = "any"
    tenant_purge_grace_days: int = 30

    policy_engine: Literal["opa", "static"] = "opa"
    opa_url: str = "http://localhost:8181"
    policy_timeout_ms: int = 500

    model_gateway: Literal["litellm", "fake"] = "litellm"
    model_gateway_url: str = "http://localhost:4001/v1"
    model_gateway_key: str = Field(_DEV_GATEWAY_KEY, repr=False)
    model_timeout_seconds: int = 30
    model_key_secret: str = Field(_DEV_MODEL_KEY_SECRET, repr=False)
    embedding_dim: int = 1024

    knowledge_max_document_bytes: int = 20971520
    knowledge_parse_timeout_seconds: int = 120
    knowledge_max_pages: int = 500
    knowledge_sweep_max_share: float = 0.3

    durable_engine: Literal["none", "temporal"] = "none"
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "aep"
    temporal_task_queue: str = "aep-main"

    sync_timeout_s: int = Field(25, ge=5, le=120)
    inline_detached_max_per_subject: int = Field(3, ge=1, le=20)
    # The progress stream (02 §5.4): streams one subject holds open at once in one process, and a stream's
    # longest life before the server ends it for the client to resume.
    stream_max_per_subject: int = Field(5, ge=1, le=50)
    stream_max_seconds: int = Field(900, ge=30, le=3600)
    # Starts of a candidate evaluation, and of a containment check, per release and kind per day (02 §6); the
    # endpoints that read it are WP-8.1's.
    release_check_starts_per_day: int = Field(10, ge=1, le=1000)
    confirmation_ttl_s: int = Field(900, ge=60, le=3600)
    reconcile_delays_s: Annotated[list[int], NoDecode] = Field([5, 30, 120], min_length=3, max_length=3)
    proposal_ttl_s: int = 86400
    notify_allowed_hosts: CommaList = []
    compound_max_parts: int = Field(3, ge=2, le=5)
    review_collect_lag_seconds: int = 300
    agent_context_max_chars: int = 12000
    semantic_meta_ttl_seconds: int = 60
    semantic_values_ttl_seconds: int = 600

    packs_dir: str = "../domain_packs"
    packs_autoload: CommaList = []  # `sample_pack` when AEP_ENV=dev, else empty; see `_fill_env_defaults`
    registry_auto_approve: bool = True  # `true` in dev/test, else `false`; see `_fill_env_defaults`

    txn_issuer: str = "aep-tts"
    txn_signing_key_file: str = "./.dev/txn_signing_key.pem"
    txn_key_id: str = "dev-1"
    txn_ttl_s: int = Field(120, ge=1, le=300)
    txn_retiring_keys: CommaPairs = {}
    first_party_hosts: CommaList = ["api", "cube"]
    internal_hosts: CommaList = ["localhost"]

    guard_detector_url: str = ""
    guard_detector_timeout_ms: int = 300
    guard_finding_retention_days: int = 90

    pack_trusted_signers: CommaList = []
    secrets_backend: Literal["env", "file", "openbao"] = "env"
    object_store_url: str = "file://./.dev/objects"
    egress_proxy_url: str = ""
    content_capture: Literal["metadata_only", "reference", "full"] = "metadata_only"

    otel_enabled: bool = True
    trace_ui_url_template: str = (
        'http://localhost:3001/explore?left={"datasource":"tempo","queries":[{"query":"{trace_id}"}]}'
    )
    git_sha: str = ""
    eval_warehouse_url: str = Field("", repr=False)
    eval_gate_mode: Literal["mock", "live"] = "mock"  # `mock` in dev/test, else `live`

    # Standard OpenTelemetry names, deliberately without the AEP_ prefix.
    otel_exporter_otlp_endpoint: str = Field(
        "http://localhost:4318", validation_alias=AliasChoices("OTEL_EXPORTER_OTLP_ENDPOINT")
    )
    otel_service_name: str = Field("aep-api", validation_alias=AliasChoices("OTEL_SERVICE_NAME"))

    @model_validator(mode="before")
    @classmethod
    def _fill_env_defaults(cls, data: Any) -> Any:
        """Defaults that depend on `AEP_ENV` (02 §19). A value the caller gave always wins."""
        if not isinstance(data, dict):
            return data
        filled: dict[str, Any] = dict(data)
        relaxed = str(filled.get("env")) in _NON_PRODUCTION_ENVS
        if relaxed:
            filled.setdefault("operator_tenant", "acme")
            filled.setdefault("db_purge_url", "postgresql+asyncpg://aep_purge:aep_purge@localhost:5440/aep")
        # The development stack gets the sample pack; test, staging and production get none unless told.
        filled.setdefault("packs_autoload", "sample_pack" if str(filled.get("env")) == "dev" else "")
        filled.setdefault("registry_auto_approve", relaxed)
        filled.setdefault("eval_gate_mode", "mock" if relaxed else "live")
        return filled

    _split_lists = field_validator(
        "cors_origins",
        "auth_algorithms",
        "auth_attribute_claims",
        "auth_allowed_clients",
        "auth_dpop_exempt_clients",
        "notify_allowed_hosts",
        "packs_autoload",
        "first_party_hosts",
        "internal_hosts",
        "pack_trusted_signers",
        mode="before",
    )(_split_list)
    _split_pair_fields = field_validator("auth_group_attributes", "txn_retiring_keys", mode="before")(
        _split_pairs
    )

    @field_validator("reconcile_delays_s", mode="before")
    @classmethod
    def _split_delays(cls, value: Any) -> Any:
        if isinstance(value, str):
            return [int(item) for item in value.split(",") if item.strip()]
        return value

    def validate_for_env(self) -> None:
        """Refuse to start with a configuration that is only acceptable for local work.

        Raises `ValueError` naming the offending variable.
        """
        if self.env != "test":
            # Test doubles are for tests only: `dev` is a real environment people run against.
            if self.policy_engine == "static":
                raise ValueError(
                    f"AEP_POLICY_ENGINE=static is refused unless AEP_ENV=test (AEP_ENV={self.env})"
                )
            if self.model_gateway == "fake":
                raise ValueError(
                    f"AEP_MODEL_GATEWAY=fake is refused unless AEP_ENV=test (AEP_ENV={self.env})"
                )
        if self.env not in _NON_PRODUCTION_ENVS:
            self._refuse_outside_dev()
        self._refuse_everywhere()

    def _refuse_outside_dev(self) -> None:
        env = self.env
        if self.registry_auto_approve:
            raise ValueError(f"AEP_REGISTRY_AUTO_APPROVE=true is refused when AEP_ENV={env}")
        if self.packs_autoload:
            raise ValueError(f"AEP_PACKS_AUTOLOAD must be empty when AEP_ENV={env}")
        for name, url in (
            ("AEP_DB_RUNTIME_URL", self.db_runtime_url),
            ("AEP_DB_CONTROL_URL", self.db_control_url),
            ("AEP_DB_OPS_URL", self.db_ops_url),
            ("AEP_DB_MIGRATIONS_URL", self.db_migrations_url),
            ("AEP_DB_PURGE_URL", self.db_purge_url or ""),
        ):
            if urlsplit(url).password in _DEV_DB_PASSWORDS:
                raise ValueError(f"{name} contains a development password; refused when AEP_ENV={env}")
        if self.model_gateway_key == _DEV_GATEWAY_KEY:
            raise ValueError(f"AEP_MODEL_GATEWAY_KEY is the development key; refused when AEP_ENV={env}")
        if self.model_key_secret == _DEV_MODEL_KEY_SECRET:
            raise ValueError(f"AEP_MODEL_KEY_SECRET is the development secret; refused when AEP_ENV={env}")
        if self.content_capture == "full":
            raise ValueError(f"AEP_CONTENT_CAPTURE=full is refused when AEP_ENV={env}")
        for name, hosts in (
            ("AEP_FIRST_PARTY_HOSTS", self.first_party_hosts),
            ("AEP_INTERNAL_HOSTS", self.internal_hosts),
        ):
            for host in hosts:
                if is_too_broad(host):
                    raise ValueError(f"{name} entry {host!r} is too broad")
        if not self.admin_two_person:
            raise ValueError(f"AEP_ADMIN_TWO_PERSON=false is refused when AEP_ENV={env}")
        if not self.auth_allowed_clients:
            raise ValueError("AEP_AUTH_ALLOWED_CLIENTS must not be empty")
        if "aep-dev-cli" in self.auth_allowed_clients:
            raise ValueError(f"AEP_AUTH_ALLOWED_CLIENTS must not contain aep-dev-cli when AEP_ENV={env}")
        if not self.operator_tenant:
            raise ValueError("AEP_OPERATOR_TENANT must be set")
        if self.cell_region == "any":
            raise ValueError(f"AEP_CELL_REGION=any is refused when AEP_ENV={env}")
        if self.tenant_purge_grace_days < 7:
            raise ValueError(f"AEP_TENANT_PURGE_GRACE_DAYS below 7 is refused when AEP_ENV={env}")

    def _refuse_everywhere(self) -> None:
        if not self.auth_algorithms or not set(self.auth_algorithms) <= ASYMMETRIC_ALGORITHMS:
            raise ValueError(
                "AEP_AUTH_ALGORITHMS must list asymmetric signature algorithms only "
                f"({', '.join(sorted(ASYMMETRIC_ALGORITHMS))})"
            )
        if self.guard_detector_url:
            host = urlsplit(self.guard_detector_url).hostname or ""
            if not is_internal(host, self):
                # Text sent to a detector is the tenant's content; it does not leave the boundary.
                raise ValueError("AEP_GUARD_DETECTOR_URL must name a first-party or internal host")


def effective_content_capture(platform: str, tenant: str) -> str:
    """The lower of the platform ceiling `AEP_CONTENT_CAPTURE` and a tenant's `content_capture` (02 §3.4).

    The one place the two are compared: WP-1.5's tightening check and WP-7.1's capture level both call it. An
    unknown value is a `ValueError`, never mapped to a level.
    """
    for value in (platform, tenant):
        if value not in CONTENT_CAPTURE_ORDER:
            raise ValueError(f"{value!r} is not a content capture level ({', '.join(CONTENT_CAPTURE_ORDER)})")
    return min(platform, tenant, key=CONTENT_CAPTURE_ORDER.index)


class SettingsError(ValueError):
    """A configuration the process cannot start with, in one line that names the variable."""


_ENVS = "dev, test, staging or prod"


def _variable(location: tuple[int | str, ...]) -> str:
    name = str(location[0]) if location else "?"
    return name if name.isupper() else f"AEP_{name.upper()}"


def load_settings(**overrides: Any) -> Settings:
    """`Settings()` for a process that is starting: a refusal is one line, never a validation dump.

    The line names the variable and never repeats a value (a database URL carries its password); `AEP_ENV`,
    which holds no secret, is the one exception.
    """
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_input=False)
        for error in errors:
            if tuple(error["loc"]) == ("env",):
                if error["type"] == "missing":
                    raise SettingsError(f"AEP_ENV must be set: {_ENVS}") from None
                given = overrides.get("env", os.environ.get("AEP_ENV", ""))
                raise SettingsError(f"AEP_ENV must be one of {_ENVS}, not {str(given)!r}") from None
        problems = "; ".join(f"{_variable(tuple(e['loc']))}: {e['msg']}" for e in errors)
        raise SettingsError(f"invalid configuration: {problems}") from None
