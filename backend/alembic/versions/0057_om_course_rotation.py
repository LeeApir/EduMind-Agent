"""Persist the last managed turn for fair queue selection across workers."""

from alembic import op

revision = "0057_om_course_rotation"
down_revision = "0056_om_course_runtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE om_run_branches ADD last_turn_at timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE om_run_branches DROP COLUMN last_turn_at")
