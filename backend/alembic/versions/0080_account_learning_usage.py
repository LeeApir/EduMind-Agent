"""Attribute existing managed settlement attempts to an account model and course."""

from alembic import op

revision = "0080_account_learning_usage"
down_revision = "0079_account_model_settings"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE account_learning_usage (
            attempt_id uuid PRIMARY KEY REFERENCES om_run_settlements(attempt_id) ON DELETE CASCADE,
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            course_id uuid NOT NULL,
            provider_id uuid NOT NULL,
            model_id text NOT NULL,
            purpose text NOT NULL CHECK (purpose IN ('classroom','handout','basic_quiz','explanation',
                                                    'variant','personalized','evaluation')),
            prompt_tokens bigint CHECK (prompt_tokens >= 0),
            completion_tokens bigint CHECK (completion_tokens >= 0),
            estimate_currency text CHECK (estimate_currency ~ '^[A-Z]{3}$'),
            estimated_cost_micros bigint CHECK (estimated_cost_micros >= 0),
            CHECK ((estimate_currency IS NULL) = (estimated_cost_micros IS NULL))
        )
    """)
    op.execute("CREATE INDEX ix_account_learning_usage_owner ON account_learning_usage(owner_id)")


def downgrade():
    op.execute("LOCK TABLE account_learning_usage IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM account_learning_usage) THEN
                RAISE EXCEPTION 'account learning usage must be empty before downgrade';
            END IF;
        END $$
    """)
    op.drop_table("account_learning_usage")
