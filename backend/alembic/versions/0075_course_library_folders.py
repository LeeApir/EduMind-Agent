"""Owner-scoped folders and durable creation receipts."""

from alembic import op

revision = "0075_course_library_folders"
down_revision = "0074_course_library_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE course_library_folders (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            id uuid NOT NULL,
            name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
            name_key text COLLATE "C" NOT NULL,
            color text NOT NULL CHECK (color ~ '^#[0-9a-f]{6}$'),
            icon text CHECK (icon IN ('tree','cap','folder','book','code','formula',
                                     'globe','music','flask','star','target','bulb')),
            revision bigint NOT NULL CHECK (revision > 0),
            PRIMARY KEY (owner_id,id),
            UNIQUE (owner_id,name_key)
        )
    """)
    # A receipt outlives its folder so a delayed retry cannot recreate a deleted folder.
    op.execute("""
        CREATE TABLE course_library_folder_receipts (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            key_digest varchar(64) NOT NULL,
            request_digest varchar(64) NOT NULL,
            folder_id uuid NOT NULL,
            PRIMARY KEY (owner_id,key_digest)
        )
    """)


def downgrade() -> None:
    op.execute("""
        LOCK TABLE course_library_folders, course_library_folder_receipts IN ACCESS EXCLUSIVE MODE
    """)
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM course_library_folders)
                OR EXISTS (SELECT 1 FROM course_library_folder_receipts) THEN
                RAISE EXCEPTION 'Course library folders or receipts prevent downgrade';
            END IF;
        END
        $$;
    """)
    op.drop_table("course_library_folder_receipts")
    op.drop_table("course_library_folders")
