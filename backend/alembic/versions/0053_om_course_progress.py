"""Store the OM outline, scene checkpoints, and call budget on the job."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0053_om_course_progress"
down_revision = "0052_om_course_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "om_course_jobs",
        sa.Column("progress", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.create_check_constraint(
        "ck_om_course_job_progress", "om_course_jobs", "jsonb_typeof(progress) = 'object'"
    )


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM om_course_jobs WHERE progress <> '{}'::jsonb) "
        "THEN RAISE EXCEPTION 'OM course progress exists'; END IF; END $$"
    )
    op.drop_constraint("ck_om_course_job_progress", "om_course_jobs", type_="check")
    op.drop_column("om_course_jobs", "progress")
