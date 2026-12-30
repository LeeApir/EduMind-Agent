"""Successful prepare commands are replayable within the authorized course version."""

from alembic import op

revision = "0064_basic_quiz_receipts"
down_revision = "0063_basic_quiz_prepare"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE basic_quiz_prepare_receipts (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            course_id uuid NOT NULL,
            course_version varchar(64) NOT NULL,
            key_digest varchar(64) NOT NULL,
            request_digest varchar(64) NOT NULL,
            generation integer NOT NULL CHECK (generation>0),
            stage varchar(12) NOT NULL CHECK (stage IN ('topics','questions','review')),
            PRIMARY KEY (owner_id,course_id,key_digest),
            FOREIGN KEY (course_id,course_version)
                REFERENCES basic_quiz_preparations(course_id,course_version) ON DELETE CASCADE
        )
    """)


def downgrade() -> None:
    op.drop_table("basic_quiz_prepare_receipts")
