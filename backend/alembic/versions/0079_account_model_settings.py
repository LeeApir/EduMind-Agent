"""Store account provider envelopes separately from session credentials."""

from alembic import op

revision = "0079_account_model_settings"
down_revision = "0078_profile_abilities"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE account_model_settings (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('provider','model','routing','general','budget','scope','permission')),
            id uuid NOT NULL,
            version integer NOT NULL DEFAULT 1 CHECK (version > 0),
            data jsonb NOT NULL CHECK (jsonb_typeof(data) = 'object'),
            credential_version integer NOT NULL DEFAULT 0 CHECK (credential_version >= 0),
            envelope bytea,
            CHECK (envelope IS NULL OR (kind = 'provider' AND credential_version > 0)),
            PRIMARY KEY (owner_id, kind, id)
        )
    """)
    op.execute("""
        CREATE TABLE account_provider_probes (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            operation_id uuid NOT NULL,
            provider_id uuid NOT NULL,
            model_id text NOT NULL,
            digest text NOT NULL,
            state text NOT NULL CHECK (state IN ('unknown','succeeded','failed')),
            attempted boolean,
            prompt_tokens bigint CHECK (prompt_tokens >= 0),
            completion_tokens bigint CHECK (completion_tokens >= 0),
            estimate_currency text CHECK (estimate_currency ~ '^[A-Z]{3}$'),
            estimated_cost_micros bigint CHECK (estimated_cost_micros >= 0),
            CHECK ((estimate_currency IS NULL) = (estimated_cost_micros IS NULL)),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (owner_id, operation_id)
        )
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE account_model_settings, account_provider_probes IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM account_model_settings) OR EXISTS (SELECT FROM account_provider_probes) THEN
                RAISE EXCEPTION 'account model settings must be empty before downgrade';
            END IF;
        END $$
    """)
    op.drop_table("account_provider_probes")
    op.drop_table("account_model_settings")
