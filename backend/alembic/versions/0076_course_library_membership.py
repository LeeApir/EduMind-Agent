"""Bind each personal course setting to at most one folder owned by the same account."""

from alembic import op

revision = "0076_course_library_membership"
down_revision = "0075_course_library_folders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE course_library_settings
        ADD COLUMN folder_id uuid,
        ADD CONSTRAINT fk_course_library_folder
            FOREIGN KEY (owner_id,folder_id) REFERENCES course_library_folders(owner_id,id)
    """)
    op.execute("""
        CREATE INDEX ix_course_library_membership
        ON course_library_settings(owner_id,folder_id,course_id) WHERE folder_id IS NOT NULL
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE course_library_settings IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM course_library_settings WHERE folder_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Course library memberships prevent downgrade';
            END IF;
        END
        $$;
    """)
    op.execute("ALTER TABLE course_library_settings DROP COLUMN folder_id")
