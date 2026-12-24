"""Keep sanitized failure history independently of mutable classroom progress."""

from alembic import op

revision = "0058_om_failure_events"
down_revision = "0057_om_course_rotation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE om_run_failures (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            job_id uuid NOT NULL REFERENCES om_course_jobs(id) ON DELETE CASCADE,
            occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            branch text NOT NULL CHECK (branch IN ('classroom','handout')),
            stage text,
            attempt_id uuid,
            outcome text NOT NULL,
            error_code text NOT NULL,
            reason text NOT NULL,
            stop_reason text,
            retry_count integer,
            next_at timestamptz,
            diagnostic jsonb
        )
    """)
    op.execute("CREATE INDEX ix_om_failures_job ON om_run_failures(job_id,id)")


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM om_run_failures) THEN
            RAISE EXCEPTION 'Cannot discard course failure history';
          END IF;
        END $$
    """)
    op.drop_table("om_run_failures")
