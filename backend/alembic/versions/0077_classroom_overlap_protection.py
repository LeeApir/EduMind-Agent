"""Persist classroom overlap protection and the shared provider trial request."""

from alembic import op

revision = "0077_classroom_overlap"
down_revision = "0076_course_library_membership"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE om_run_settlements ADD COLUMN classroom_protect_until timestamptz
    """)
    op.execute("""
        ALTER TABLE om_run_pools
            ADD COLUMN classroom_probe uuid REFERENCES om_run_settlements(attempt_id)
                ON DELETE SET NULL,
            ADD COLUMN classroom_probe_confirmed_at timestamptz,
            ADD COLUMN classroom_probe_cooling_until timestamptz
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE om_run_pools, om_run_settlements IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM om_run_settlements WHERE classroom_protect_until IS NOT NULL)
                OR EXISTS (
                    SELECT 1 FROM om_run_pools WHERE classroom_probe IS NOT NULL
                        OR classroom_probe_confirmed_at IS NOT NULL
                        OR classroom_probe_cooling_until IS NOT NULL
                )
            THEN RAISE EXCEPTION 'Classroom continuation history prevents downgrade';
            END IF;
        END $$;
    """)
    op.execute("""
        ALTER TABLE om_run_pools DROP COLUMN classroom_probe,
            DROP COLUMN classroom_probe_confirmed_at, DROP COLUMN classroom_probe_cooling_until
    """)
    op.execute("""
        ALTER TABLE om_run_settlements DROP COLUMN classroom_protect_until
    """)
