"""Persist the unsent account probe binding separately from unknown receipts."""

from alembic import op

revision = "0081_account_probe_queue"
down_revision = "0080_account_learning_usage"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE account_provider_probes
          ADD COLUMN queued_version integer CHECK (queued_version > 0),
          ADD CONSTRAINT ck_account_probe_queue
            CHECK (queued_version IS NULL OR (state='unknown' AND attempted IS NULL))
    """)
    op.execute("""
        CREATE INDEX ix_account_probe_queue ON account_provider_probes(created_at,operation_id)
        WHERE queued_version IS NOT NULL
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            LOCK TABLE account_provider_probes IN ACCESS EXCLUSIVE MODE;
            IF EXISTS (SELECT 1 FROM account_provider_probes WHERE queued_version IS NOT NULL) THEN
                RAISE EXCEPTION 'account probe queue must be empty before downgrade';
            END IF;
        END $$
    """)
    op.drop_index("ix_account_probe_queue")
    op.drop_constraint("ck_account_probe_queue", "account_provider_probes")
    op.drop_column("account_provider_probes", "queued_version")
