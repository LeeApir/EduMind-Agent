"""Persist publication notices and course-versioned quiz topic manifests."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0061_basic_quiz_topics"
down_revision = "0060_history_binding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "basic_quiz_topic_manifests",
        sa.Column(
            "course_id",
            sa.Uuid(),
            sa.ForeignKey("free_courses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("course_version", sa.String(64), primary_key=True),
        sa.Column("manifest", JSONB(none_as_null=True)),
        sa.CheckConstraint(
            "course_version ~ '^[0-9a-f]{64}$'", name="ck_basic_quiz_topics_course_version"
        ),
        sa.CheckConstraint(
            "manifest IS NULL OR jsonb_typeof(manifest) = 'object'",
            name="ck_basic_quiz_topics_manifest",
        ),
    )


def downgrade() -> None:
    op.drop_table("basic_quiz_topic_manifests")
