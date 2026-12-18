-- Canonical PostgreSQL schema for zashd.
-- Alembic (python -m zashd.migrate / alembic upgrade head) is the preferred
-- migration mechanism; this file documents the production schema and can be
-- applied manually with psql for bootstrap.
-- psql "$ZASHD_DATABASE_URL_PSQL" -f migrations/init.sql

BEGIN;

CREATE TABLE IF NOT EXISTS zashd_config (
  id              smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  schema_version  integer NOT NULL DEFAULT 1,
  revision        bigint NOT NULL DEFAULT 0,
  settings        jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(settings) = 'object'),
  backends        jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(backends) = 'array'),
  active_uuid     text NOT NULL DEFAULT '',
  updated_at      timestamptz NOT NULL DEFAULT now(),
  updated_by_sub  text,
  updated_by_name text
);
INSERT INTO zashd_config (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS zashd_sessions (
  token_hash        bytea PRIMARY KEY,
  subject           text NOT NULL,
  username          text,
  display_name      text,
  email             text,
  groups            jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(groups) = 'array'),
  csrf_hash         bytea NOT NULL,
  created_at        timestamptz NOT NULL DEFAULT now(),
  last_seen_at      timestamptz NOT NULL DEFAULT now(),
  expires_at        timestamptz NOT NULL,
  absolute_expires  timestamptz NOT NULL,
  revoked_at        timestamptz
);
CREATE INDEX IF NOT EXISTS zashd_sessions_expiry_idx
  ON zashd_sessions (expires_at) WHERE revoked_at IS NULL;

COMMIT;
