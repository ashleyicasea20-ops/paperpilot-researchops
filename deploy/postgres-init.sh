#!/bin/sh
(
set -eu
# Init-only environment, no shell tracing or password command arguments.
export PAPERPILOT_OWNER_PASSWORD="$(cat /run/secrets/db_owner_password)"
export PAPERPILOT_APP_PASSWORD="$(cat /run/secrets/db_app_password)"
test -n "$PAPERPILOT_OWNER_PASSWORD" && test -n "$PAPERPILOT_APP_PASSWORD"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv owner_password PAPERPILOT_OWNER_PASSWORD
\getenv app_password PAPERPILOT_APP_PASSWORD
\getenv dbname POSTGRES_DB
CREATE ROLE paperpilot_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'owner_password';
CREATE ROLE paperpilot_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'app_password';
CREATE EXTENSION IF NOT EXISTS vector;
REVOKE ALL ON DATABASE :"dbname" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"dbname" TO paperpilot_owner,paperpilot_app;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO paperpilot_owner;
GRANT USAGE ON SCHEMA public TO paperpilot_app;
ALTER DEFAULT PRIVILEGES FOR ROLE paperpilot_owner IN SCHEMA public GRANT SELECT,INSERT,UPDATE,DELETE ON TABLES TO paperpilot_app;
SQL
unset PAPERPILOT_OWNER_PASSWORD PAPERPILOT_APP_PASSWORD
)
