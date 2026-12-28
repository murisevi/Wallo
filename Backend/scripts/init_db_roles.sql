-- T2.2 / T2.7 — One PostgreSQL role for migrations and another, with less power, for the app.
--
--   wallo_migrator  owns the tables and changes the schema. It is not a superuser.
--   wallo_app       reads and writes rows. It cannot create, change or drop tables.
--
-- docker-compose.prod.yml runs this file with its "roles" service before each migration.
-- It can be repeated: it creates what is missing, sets the passwords again and hands over
-- to wallo_migrator the tables that an older installation created with the administrator.
--
-- To run it by hand, as the administrator of a PostgreSQL 16 server and with psql 15 or
-- later. The passwords are only read from the environment, never from the arguments, which
-- any user of the machine can see. Export MIGRATION_DB_PASSWORD, APP_DB_PASSWORD and the
-- PGHOST, PGUSER, PGDATABASE and PGPASSWORD of the administrator, and then:
--   psql -X -f Backend/scripts/init_db_roles.sql

\set ON_ERROR_STOP on
\set QUIET on
-- An error must not print the statement either.
\set VERBOSITY terse

-- The server log must not keep the statements with a password, not even if they fail.
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET log_min_duration_statement = -1;
SET password_encryption = 'scram-sha-256';

\set migration_password ''
\set app_password ''
\getenv migration_password MIGRATION_DB_PASSWORD
\getenv app_password APP_DB_PASSWORD

-- MIGRATION_DB_PASSWORD and APP_DB_PASSWORD are part of a URL, so only characters that need
-- no escaping are valid.
SELECT :'migration_password' ~ '^[A-Za-z0-9_-]{24,}$'
   AND :'app_password' ~ '^[A-Za-z0-9_-]{24,}$'
   AND :'migration_password' <> :'app_password' AS passwords_ok
\gset
\if :passwords_ok
\else
DO $$
BEGIN
    RAISE EXCEPTION 'Use two different passwords of 24 or more letters, digits, "-" or "_"';
END
$$;
\endif

BEGIN;

-- Changing the owner waits for whoever is using the table: better to fail and repeat than
-- to keep the application blocked.
SET LOCAL lock_timeout = '30s';

SELECT format('CREATE ROLE %I', wanted.role_name)
FROM (VALUES ('wallo_migrator'), ('wallo_app')) AS wanted (role_name)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = wanted.role_name)
\gexec

ALTER ROLE wallo_migrator WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
    NOREPLICATION NOBYPASSRLS PASSWORD :'migration_password';
ALTER ROLE wallo_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
    NOREPLICATION NOBYPASSRLS PASSWORD :'app_password';

REVOKE ALL ON DATABASE :"DBNAME" FROM PUBLIC, wallo_migrator, wallo_app;
GRANT CONNECT ON DATABASE :"DBNAME" TO wallo_migrator, wallo_app;

REVOKE ALL ON SCHEMA public FROM PUBLIC, wallo_migrator, wallo_app;
GRANT USAGE, CREATE ON SCHEMA public TO wallo_migrator;
GRANT USAGE ON SCHEMA public TO wallo_app;

-- Only the owner of a table can change it. Its indexes and the sequences of its columns
-- follow the table. What belongs to an extension stays as it is.
SELECT format(
    'ALTER %s public.%I OWNER TO wallo_migrator',
    CASE c.relkind
        WHEN 'S' THEN 'SEQUENCE'
        WHEN 'v' THEN 'VIEW'
        WHEN 'm' THEN 'MATERIALIZED VIEW'
        ELSE 'TABLE'
    END,
    c.relname
)
FROM pg_class AS c
WHERE c.relnamespace = 'public'::regnamespace
  AND c.relkind IN ('r', 'p', 'S', 'v', 'm')
  AND c.relowner <> 'wallo_migrator'::regrole
  AND NOT EXISTS (
      SELECT 1
      FROM pg_depend AS d
      WHERE d.classid = 'pg_class'::regclass
        AND d.objid = c.oid
        AND (d.deptype = 'e' OR (c.relkind = 'S' AND d.deptype IN ('a', 'i')))
  )
\gexec

SELECT format('ALTER TYPE public.%I OWNER TO wallo_migrator', t.typname)
FROM pg_type AS t
WHERE t.typnamespace = 'public'::regnamespace
  AND t.typtype = 'e'
  AND t.typowner <> 'wallo_migrator'::regrole
\gexec

-- What exists now, and what later migrations create.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, wallo_app;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, wallo_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO wallo_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO wallo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE wallo_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO wallo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE wallo_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO wallo_app;

COMMIT;
