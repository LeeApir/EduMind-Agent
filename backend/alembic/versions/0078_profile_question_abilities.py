"""Persist independently reviewed whole-question profile ability labels."""

from alembic import op

revision = "0078_profile_abilities"
down_revision = "0077_classroom_overlap"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE profile_question_abilities (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            course_id uuid NOT NULL REFERENCES free_courses(id) ON DELETE CASCADE,
            course_version text NOT NULL,
            source text NOT NULL CHECK (source IN ('basic_quiz','variant','personalized','interaction')),
            source_id uuid NOT NULL,
            question_id text NOT NULL,
            question_version integer NOT NULL CHECK (question_version > 0),
            scoring_digest text NOT NULL CHECK (scoring_digest ~ '^[0-9a-f]{64}$'),
            question_digest text NOT NULL CHECK (question_digest ~ '^[0-9a-f]{64}$'),
            ability text NOT NULL CHECK (ability IN (
                'concept_understanding','logical_reasoning','error_diagnosis',
                'process_tracking','integrated_application','knowledge_transfer'
            )),
            PRIMARY KEY (owner_id,course_id,course_version,source,source_id,question_id,question_version)
        )
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE profile_question_abilities IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM profile_question_abilities) THEN
            RAISE EXCEPTION 'Reviewed profile ability labels prevent downgrade';
          END IF;
        END $$;
    """)
    op.drop_table("profile_question_abilities")
