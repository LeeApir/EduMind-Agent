"""Freeze a reviewed submission and its objective evidence in one transaction."""

from alembic import op

revision = "0066_basic_quiz_submissions"
down_revision = "0065_basic_quiz_drafts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE basic_quiz_submissions (
            id uuid PRIMARY KEY,
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            paper_id uuid NOT NULL REFERENCES basic_quiz_papers(id) ON DELETE CASCADE,
            revision bigint NOT NULL CHECK (revision >= 0),
            key_digest varchar(64) NOT NULL,
            request_digest varchar(64) NOT NULL,
            review jsonb NOT NULL CHECK (jsonb_typeof(review)='object'),
            review_digest varchar(64) NOT NULL,
            submitted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (owner_id,paper_id),
            UNIQUE (owner_id,id)
        )
    """)
    op.execute("""
        CREATE TABLE basic_quiz_evidence (
            owner_id uuid NOT NULL,
            submission_id uuid NOT NULL,
            question_id varchar(80) NOT NULL,
            version integer NOT NULL CHECK (version > 0),
            course_version varchar(64) NOT NULL,
            rule_version varchar(64) NOT NULL,
            topic_ids jsonb NOT NULL CHECK (jsonb_typeof(topic_ids)='array'),
            correct boolean NOT NULL,
            source text NOT NULL CHECK (source='after_class'),
            first_independent boolean NOT NULL,
            PRIMARY KEY(owner_id,submission_id,question_id,version),
            FOREIGN KEY(owner_id,submission_id)
                REFERENCES basic_quiz_submissions(owner_id,id) ON DELETE CASCADE
        )
    """)


def downgrade() -> None:
    op.drop_table("basic_quiz_evidence")
    op.drop_table("basic_quiz_submissions")
