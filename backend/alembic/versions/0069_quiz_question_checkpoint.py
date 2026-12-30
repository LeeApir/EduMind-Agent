"""Allow a preparation to retain checked question positions before review."""

from alembic import op

revision = "0069_quiz_question_checkpoint"
down_revision = "0068_quiz_followup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE basic_quiz_preparations
        DROP CONSTRAINT basic_quiz_preparations_check2,
        ADD CONSTRAINT ck_basic_quiz_candidate_stage CHECK (
            (stage<>'review' OR candidate_id IS NOT NULL)
            AND (stage<>'topics' OR candidate_id IS NULL)
        )
    """)


def downgrade() -> None:
    # The original constraint cannot represent a saved question-stage checkpoint.
    op.execute("""
        ALTER TABLE basic_quiz_preparations
        DROP CONSTRAINT ck_basic_quiz_candidate_stage,
        ADD CONSTRAINT basic_quiz_preparations_check2
            CHECK ((stage='review') = (candidate_id IS NOT NULL))
    """)
