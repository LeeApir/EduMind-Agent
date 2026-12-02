"""Durable owner-scoped OM jobs with atomic private publication."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "0052_om_course_jobs"
down_revision = "0051_om_classroom"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "om_course_jobs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("course_id", UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("stage", sa.String(24)),
        sa.Column("failure_code", sa.String(64)),
        sa.Column("deadline_at", sa.DateTime(timezone=True)),
        sa.Column("published_course_id", UUID(as_uuid=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_om_course_job_request"),
        sa.ForeignKeyConstraint(
            ["user_id", "published_course_id"],
            ["free_courses.user_id", "free_courses.id"],
            ondelete="CASCADE",
            name="fk_om_course_job_publication",
        ),
        sa.CheckConstraint("length(btrim(goal)) BETWEEN 1 AND 4000", name="ck_om_course_job_goal"),
        sa.CheckConstraint(
            "state IN ('queued','running','succeeded','failed')"
            " AND (state = 'running') = (deadline_at IS NOT NULL)"
            " AND (state = 'failed') = (failure_code IS NOT NULL)"
            " AND (state = 'succeeded') = (published_course_id IS NOT NULL)"
            " AND (published_course_id IS NULL OR published_course_id = course_id)",
            name="ck_om_course_job_state",
        ),
    )
    op.create_index("ix_om_course_jobs_queue", "om_course_jobs", ["state", "created_at", "id"])


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM om_course_jobs) "
        "THEN RAISE EXCEPTION 'Private OM job history exists'; END IF; END $$"
    )
    op.drop_table("om_course_jobs")
