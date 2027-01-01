#!/usr/bin/env bash
# Databases, roles and extensions of the agentic enterprise platform (07 §3.1).
#
# Idempotent — safe on every start, and it is how an *existing* data volume (which will not re-run image init
# scripts) gets the new databases. Run by the one-shot `db-init` service of deploy/compose/aep.yml.
#
# Passwords below are local-development values. Staging and production roles are created by infrastructure
# code with generated secrets.
set -euo pipefail

ensure_role() {  # name, password, extra attributes
  psql -tAc "select 1 from pg_roles where rolname = '$1'" | grep -q 1 \
    || psql -c "create role \"$1\" login password '$2' $3"
}
ensure_db() {    # name, owner
  psql -tAc "select 1 from pg_database where datname = '$1'" | grep -q 1 \
    || psql -c "create database \"$1\" owner \"$2\""
}

ensure_role aep_migrator aep_migrator ""
ensure_role aep_app      aep_app      ""
ensure_role aep_control  aep_control  ""
ensure_role aep_ops      aep_ops      "bypassrls"
ensure_role aep_auditor  aep_auditor  ""
ensure_role aep_purge    aep_purge    ""          # a tenant's purge only; no service holds its URL outside dev
ensure_role keycloak     keycloak     ""
ensure_role litellm      litellm      ""
ensure_role cube_reader  cube_reader  ""

ensure_db aep      aep_migrator
ensure_db aep_test aep_migrator      # integration tests run here, never in `aep`
ensure_db keycloak keycloak
ensure_db litellm  litellm

# Extensions need a superuser, so they are created here rather than in a migration.
for db in aep aep_test; do
  psql -d "$db" -c "create extension if not exists vector"
  psql -d "$db" -c "create extension if not exists pg_trgm"
done

# Cube reads the marts and nothing else. The schema may not exist until dbt has run.
psql -c "do \$\$ begin
  if exists (select 1 from pg_namespace where nspname = '${MARTS_SCHEMA}') then
    execute 'grant usage on schema ${MARTS_SCHEMA} to cube_reader';
    execute 'grant select on all tables in schema ${MARTS_SCHEMA} to cube_reader';
    execute 'alter default privileges in schema ${MARTS_SCHEMA} grant select on tables to cube_reader';
  end if;
end \$\$;"
