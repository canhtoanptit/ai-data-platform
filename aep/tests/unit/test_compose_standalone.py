"""The platform's local stack is a compose project of its own (WP-4.6, ADR-027, 07 §2.2).

Parses `deploy/compose/aep.yml`, the Makefile, `.env.example`, the workflow and `settings.py` as YAML or text;
no Docker. What these hold is that the file runs alone (nothing of the demonstration application in it),
that the ports agree everywhere they are written, and that no document still starts the stack the old way.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
AEP = REPO / "aep"
COMPOSE = REPO / "deploy" / "compose" / "aep.yml"
MAKEFILE = REPO / "Makefile"
ENV_EXAMPLE = REPO / ".env.example"
WORKFLOW = REPO / ".github" / "workflows" / "aep.yml"
SETTINGS = AEP / "src" / "aep" / "common" / "settings.py"
DOCS = REPO / "docs"

OTHER_APPLICATION = ("./api", "./web", "./airflow", "./anz_banking", "./cube", "./snowflake")
PG_PORT = "5440"


def _compose() -> dict[str, Any]:
    loaded = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _services() -> dict[str, dict[str, Any]]:
    services: dict[str, dict[str, Any]] = _compose()["services"]
    return services


def _targets(service: dict[str, Any], key: str) -> list[str]:
    value = service.get(key) or []
    return list(value)  # a list of names or a mapping name -> condition: either way, its keys or items


def test_compose_is_standalone() -> None:
    compose = _compose()
    services = _services()
    assert compose["name"] == "aep"
    assert "postgres" in services
    for name, service in services.items():
        for target in _targets(service, "depends_on") + _targets(service, "volumes_from"):
            assert target in services, f"{name} depends on {target}, which is not a service of this file"
        build = service.get("build")
        context = build if isinstance(build, str) else (build or {}).get("context", "")
        assert not str(context).startswith(OTHER_APPLICATION), f"{name} builds the other application"
        for volume in service.get("volumes") or []:
            source = volume.split(":", 1)[0] if isinstance(volume, str) else str(volume.get("source", ""))
            assert not source.startswith(OTHER_APPLICATION), f"{name} mounts {source}"
    assert not {"api", "web", "airflow"} & set(services)
    assert "anz_" not in COMPOSE.read_text(encoding="utf-8")


def test_no_profile_aep_and_the_three_kept() -> None:
    profiles: set[str] = set()
    for service in _services().values():
        profiles |= set(service.get("profiles") or [])
    assert "aep" not in profiles
    assert profiles <= {"durable", "llmops", "guards"}


def test_host_settings_reach_the_containers() -> None:
    compose = _compose()
    services = _services()
    expected = {
        "AEP_INTERNAL_HOSTS": "${AEP_INTERNAL_HOSTS:-localhost}",
        "AEP_FIRST_PARTY_HOSTS": "${AEP_FIRST_PARTY_HOSTS:-api,cube}",
    }
    # `aep-api` (and `aep-worker` once it exists) take the shared anchor; `aep-migrate` names its own.
    shared = compose["x-aep-env"]
    for key, value in expected.items():
        assert shared[key] == value
        assert services["aep-migrate"]["environment"][key] == value
    assert services["aep-api"]["environment"] == shared
    if "aep-worker" in services:
        assert services["aep-worker"]["environment"]["AEP_INTERNAL_HOSTS"] == expected["AEP_INTERNAL_HOSTS"]
    example = ENV_EXAMPLE.read_text(encoding="utf-8")
    for key in expected:
        assert re.search(rf"^# {key}=", example, re.MULTILINE), f".env.example does not document {key}"


def test_make_has_phony_for_every_platform_target() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")
    block = text.split(".PHONY:", 1)[1].split("\n\n", 1)[0].replace("\\\n", " ")
    assert "aep-legacy-stop" in block.split()
    targets = set(re.findall(r"^(aep-[a-z0-9-]+):", text, re.MULTILINE))
    assert targets <= set(block.split())


def test_images_are_pinned_by_digest() -> None:
    for name, service in _services().items():
        if "build" in service:
            continue
        assert re.search(r"@sha256:[0-9a-f]{64}$", service["image"]), f"{name} is not pinned by digest"


def test_postgres_is_local_only_and_on_the_agreed_port() -> None:
    assert _services()["postgres"]["ports"] == [f"127.0.0.1:${{AEP_PG_PORT:-{PG_PORT}}}:5432"]


def test_the_usecases_network_is_named_and_narrow() -> None:
    assert _compose()["networks"]["usecases"]["name"] == "aep-usecases"
    on_it = {name for name, service in _services().items() if "usecases" in (service.get("networks") or [])}
    assert on_it <= {"aep-api", "keycloak", "aep-worker"}
    assert {"aep-api", "keycloak"} <= on_it
    for name in on_it:
        assert "default" in _services()[name]["networks"], f"{name} must stay on the default network too"


def test_port_defaults_agree() -> None:
    compose_text = COMPOSE.read_text(encoding="utf-8")
    assert f"${{AEP_PG_PORT:-{PG_PORT}}}" in compose_text

    settings = SETTINGS.read_text(encoding="utf-8")
    urls = re.findall(r"@localhost:(\d+)/aep", settings)
    assert len(urls) == 5 and set(urls) == {PG_PORT}, urls

    example = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert re.search(rf"^# AEP_PG_PORT={PG_PORT}\b", example, re.MULTILINE)

    db_support = (AEP / "tests" / "support" / "db.py").read_text(encoding="utf-8")
    assert f'os.environ.get("AEP_PG_PORT") or "{PG_PORT}"' in db_support
    assert f"url.port or {PG_PORT}" in db_support

    smoke = (AEP / "tests" / "e2e" / "test_stack_smoke.py").read_text(encoding="utf-8")
    assert f'os.environ.get("AEP_PG_PORT", "{PG_PORT}")' in smoke

    makefile = MAKEFILE.read_text(encoding="utf-8")
    assert f"$(call env_or,AEP_PG_PORT,{PG_PORT})" in makefile

    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert f'ports: ["{PG_PORT}:5432"]' in workflow
    assert f"aep_admin@localhost:{PG_PORT}/aep_test".replace("aep_admin@", "aep_admin:aep_admin@") in workflow
    assert f"PGPORT: {PG_PORT}" in workflow

    # The other platform services keep the host ports they had; none is the demonstration application's.
    host_ports = {
        "keycloak": "${KEYCLOAK_PORT:-8180}:8080",
        "opa": "127.0.0.1:${OPA_PORT:-8181}:8181",
        "valkey": "${VALKEY_PORT:-6379}:6379",
        "mock-llm": "${MOCK_LLM_PORT:-8090}:8090",
        "litellm": "${LITELLM_PORT:-4001}:4000",
        "aep-api": "${AEP_PORT:-8100}:8100",
    }
    services = _services()
    for name, published in host_ports.items():
        assert published in services[name]["ports"], name
    assert services["otel-lgtm"]["ports"] == ["3001:3000", "4317:4317", "4318:4318"]


def test_make_targets_use_the_standalone_file() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")
    assert "COMPOSE_AEP := docker compose --project-directory . -f deploy/compose/aep.yml\n" in text
    assert "profile_services" not in text
    assert "--profile aep" not in text
    platform_lines = [line for line in text.splitlines() if "$(COMPOSE_AEP)" in line]
    assert platform_lines
    assert not [line for line in platform_lines if "-f docker-compose.yml" in line]
    # The demonstration application's targets are untouched: plain `docker compose`.
    assert (
        "stack-up:        ## Start the whole stack (Postgres + API + dashboard), wait until healthy\n"
        "\tdocker compose up -d --wait\n" in text
    )
    assert "stack-down:      ## Stop the whole stack (keeps the data volume)\n\tdocker compose down\n" in text


def test_mock_llm_mounts_extra_fixtures_with_an_empty_default() -> None:
    service = _services()["mock-llm"]
    volumes = service["volumes"]
    assert any(v.endswith(":/srv/domain_packs:ro") for v in volumes)
    assert any(v.endswith(":/srv/extra_fixtures:ro") for v in volumes)
    extra = next(v for v in service["volumes"] if ":/srv/extra_fixtures" in v)
    match = re.match(r"\$\{AEP_EXTRA_FIXTURES_DIR:-([^}]+)\}:", extra)
    assert match is not None
    default = REPO / match.group(1)
    assert default.is_dir()
    assert not list(default.rglob("*.yaml")) and not list(default.rglob("*.yml"))
    command = service["command"]
    assert command.count("--fixtures") == 2
    assert command.index("/srv/domain_packs") < command.index("/srv/extra_fixtures")


def test_init_script_has_no_use_case_objects() -> None:
    script = (REPO / "deploy" / "postgres" / "init-aep.sh").read_text(encoding="utf-8")
    assert "cube_reader" not in script
    assert "MARTS_SCHEMA" not in script
    assert "MARTS_SCHEMA" not in COMPOSE.read_text(encoding="utf-8")


def _without_exceptions(path: Path, text: str) -> str:
    """What `test_documents_do_not_use_the_old_invocation` reads: the dated note of M0 and this work package's
    own section of M4 quote the old invocation to say what replaces it."""
    if path.name == "M0-foundation.md":
        return "\n".join(line for line in text.splitlines() if not line.startswith("> **Note of"))
    if path.name == "M4-planning-orchestration-agents.md":
        head, _, rest = text.partition("## WP-4.6 ")
        return head + rest.partition("\n---\n")[2]
    return text


def test_documents_do_not_use_the_old_invocation() -> None:
    offenders: list[str] = []
    for path in sorted(DOCS.rglob("*.md")):
        relative = path.relative_to(DOCS)
        if relative.parts[0] in {"decisions", "deep-dives"}:
            continue
        text = _without_exceptions(path, path.read_text(encoding="utf-8"))
        for needle in ("--profile aep", "-f docker-compose.yml -f deploy/compose/aep.yml"):
            if needle in text:
                offenders.append(f"{relative}: {needle}")
    assert not offenders, offenders
