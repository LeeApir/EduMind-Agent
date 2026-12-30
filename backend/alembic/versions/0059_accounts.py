"""Quarantine existing identities and introduce account sessions."""

from alembic import op

revision = "0059_accounts"
down_revision = "0058_om_failure_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("LOCK TABLE users, auth_sessions IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (
      SELECT FROM users WHERE NOT is_guest OR email IS NOT NULL OR password_hash IS NOT NULL
    ) THEN RAISE EXCEPTION 'Existing credentials require offline verification';
    END IF; END $$""")
    op.execute("""ALTER TABLE users
      ADD kind varchar(10) NOT NULL DEFAULT 'legacy',
      ADD identifier varchar(254),
      ADD identifier_key text UNIQUE,
      ADD CONSTRAINT account_shape CHECK (
        (kind IN ('legacy','guest') AND is_guest AND identifier IS NULL AND
         identifier_key IS NULL AND email IS NULL AND password_hash IS NULL)
        OR (kind='account' AND NOT is_guest AND identifier IS NOT NULL AND
         identifier_key IS NOT NULL AND password_hash IS NOT NULL AND
         ((identifier_key LIKE 'user:%' AND email IS NULL) OR
          (email IS NOT NULL AND identifier_key='email:'||email))))""")
    op.execute("""ALTER TABLE auth_sessions
      ADD version integer NOT NULL DEFAULT 1,
      ADD kind varchar(10) NOT NULL DEFAULT 'legacy',
      ADD remember_me boolean NOT NULL DEFAULT false,
      ADD revoked_at timestamptz""")
    op.execute("UPDATE auth_sessions SET revoked_at=now()")
    op.execute(
        "CREATE TABLE auth_failures (bucket text NOT NULL, failed_at timestamptz DEFAULT now())"
    )
    op.execute("CREATE INDEX auth_bucket ON auth_failures(bucket,failed_at)")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM users WHERE kind <> 'legacy')
      THEN RAISE EXCEPTION 'Refusing to discard new identities'; END IF; END $$""")
    op.execute("DROP TABLE auth_failures")
    op.execute("DELETE FROM auth_sessions")
    op.execute("""ALTER TABLE auth_sessions DROP version, DROP kind,
               DROP remember_me, DROP revoked_at""")
    op.execute("ALTER TABLE users DROP kind, DROP identifier, DROP identifier_key")
