"""Store a completed private OpenMAIC classroom on its course record."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0051_om_classroom"
down_revision = "0050_head_goal_generation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("free_courses", sa.Column("om_classroom", JSONB(none_as_null=True)))
    op.create_check_constraint(
        "ck_free_course_om_classroom",
        "free_courses",
        "om_classroom IS NULL OR "
        "(head_version_id IS NULL AND jsonb_typeof(om_classroom) = 'object')",
    )


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM free_courses WHERE om_classroom IS NOT NULL) "
        "THEN RAISE EXCEPTION 'Private OM classrooms exist; retain course content'; END IF; END $$"
    )
    op.drop_constraint("ck_free_course_om_classroom", "free_courses", type_="check")
    op.drop_column("free_courses", "om_classroom")
