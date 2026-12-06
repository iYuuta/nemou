-- Supabase-provided objects that schema.sql depends on but a vanilla Postgres
-- image lacks. Applied BEFORE schema.sql for local/CI integration tests only —
-- NOT part of the real schema (Supabase supplies these).
CREATE SCHEMA IF NOT EXISTS auth;
CREATE TABLE IF NOT EXISTS auth.users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid()
);
-- In real Supabase, auth.uid() reads the JWT claim; the service-role path the
-- bot uses bypasses RLS anyway, so a NULL stub is sufficient for these tests.
CREATE OR REPLACE FUNCTION auth.uid() RETURNS uuid
  LANGUAGE sql STABLE AS $$ SELECT NULL::uuid $$;

DO $$ BEGIN
  CREATE ROLE service_role;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
  CREATE ROLE authenticated;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
  CREATE ROLE anon;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
