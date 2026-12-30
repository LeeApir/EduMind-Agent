"""Persist owner-scoped course display names separately from course sources."""

import sqlalchemy as sa

from alembic import op

revision = "0074_course_library_settings"
down_revision = "0073_profile_evaluation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "course_library_settings",
        sa.Column(
            "owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True,
        ),
        sa.Column("course_id", sa.Uuid(), primary_key=True),
        sa.Column("display_title", sa.Text()),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "display_title IS NULL OR char_length(display_title) BETWEEN 1 AND 120",
            name="ck_course_library_display_title",
        ),
        sa.CheckConstraint("revision > 0", name="ck_course_library_revision"),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE course_library_settings IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM course_library_settings) THEN
                RAISE EXCEPTION 'Course library settings prevent downgrade';
            END IF;
        END
        $$;
    """)
    op.drop_table("course_library_settings")
