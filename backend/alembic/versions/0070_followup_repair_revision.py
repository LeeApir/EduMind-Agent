"""Distinguish bounded variant repairs inside one student generation."""

from alembic import op

revision = "0070_followup_repair_revision"
down_revision = "0069_quiz_question_checkpoint"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE followup_jobs ADD COLUMN repair_revision integer NOT NULL DEFAULT 1
          CHECK (repair_revision BETWEEN 1 AND 3)
    """)
    op.execute("""
        ALTER TABLE followup_dispatches ADD COLUMN repair_revision integer NOT NULL DEFAULT 1
          CHECK (repair_revision BETWEEN 1 AND 3),
          DROP CONSTRAINT followup_dispatches_pkey,
          ADD PRIMARY KEY (job_id,generation,step,repair_revision);
    """)


def downgrade() -> None:
    # The old key cannot safely represent a job that has started automatic repairs.
    op.execute("""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM followup_jobs WHERE repair_revision>1)
             OR EXISTS (SELECT 1 FROM followup_dispatches WHERE repair_revision>1)
          THEN RAISE EXCEPTION 'Cannot downgrade follow-up repairs with recorded revisions';
          END IF;
        END $$
    """)
    op.execute("""
        ALTER TABLE followup_dispatches DROP CONSTRAINT followup_dispatches_pkey,
          DROP COLUMN repair_revision, ADD PRIMARY KEY (job_id,generation,step)
    """)
    op.execute("ALTER TABLE followup_jobs DROP COLUMN repair_revision")
