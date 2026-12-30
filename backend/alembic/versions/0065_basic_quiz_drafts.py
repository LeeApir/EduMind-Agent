"""Persist the latest full draft and successful commands per owner and paper."""

from alembic import op

revision = "0065_basic_quiz_drafts"
down_revision = "0064_basic_quiz_receipts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE basic_quiz_drafts (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            paper_id uuid NOT NULL REFERENCES basic_quiz_papers(id) ON DELETE CASCADE,
            revision bigint NOT NULL CHECK (revision > 0),
            focus varchar(80),
            answers jsonb NOT NULL CHECK (jsonb_typeof(answers)='array'),
            PRIMARY KEY (owner_id,paper_id)
        )
    """)
    op.execute("""
        CREATE TABLE basic_quiz_draft_receipts (
            owner_id uuid NOT NULL,
            paper_id uuid NOT NULL,
            key_digest varchar(64) NOT NULL,
            request_digest varchar(64) NOT NULL,
            receipt jsonb NOT NULL,
            PRIMARY KEY (owner_id,paper_id,key_digest),
            FOREIGN KEY (owner_id,paper_id)
                REFERENCES basic_quiz_drafts(owner_id,paper_id) ON DELETE CASCADE
        )
    """)


def downgrade() -> None:
    op.drop_table("basic_quiz_draft_receipts")
    op.drop_table("basic_quiz_drafts")
