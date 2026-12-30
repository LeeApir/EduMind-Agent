"""Private single-question practice and shared reviewed attribution anchors."""

from alembic import op

revision = "0071_personalized_practice"
down_revision = "0070_followup_repair_revision"
branch_labels = None
depends_on = None

TABLES = (
    "personalized_jobs", "personalized_dispatches", "personalized_attempts",
    "personalized_mistakes", "personalized_receipts", "mastery_question_annotations",
)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE personalized_jobs (
            id uuid PRIMARY KEY,
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            course_id uuid NOT NULL REFERENCES free_courses(id) ON DELETE CASCADE,
            course_version text NOT NULL CHECK (length(course_version) BETWEEN 1 AND 80),
            scope jsonb NOT NULL CHECK (jsonb_typeof(scope) = 'object'),
            generation integer NOT NULL DEFAULT 1 CHECK (generation > 0),
            round integer NOT NULL DEFAULT 1 CHECK (round > 0),
            revision integer NOT NULL DEFAULT 1 CHECK (revision BETWEEN 1 AND 3),
            state text NOT NULL DEFAULT 'running' CHECK (state IN (
                'running','unknown','failed','ready','submitted','abandoned'
            )),
            step text NOT NULL DEFAULT 'generate' CHECK (step IN ('generate','review')),
            candidate jsonb CHECK (jsonb_typeof(candidate) = 'object'),
            retryable boolean NOT NULL DEFAULT false CHECK (NOT retryable OR state='failed'),
            failure_code text,
            question jsonb CHECK (jsonb_typeof(question) = 'object'),
            scoring_key jsonb CHECK (jsonb_typeof(scoring_key) = 'object'),
            question_id text,
            question_version integer CHECK (question_version > 0),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (id,owner_id,course_id,course_version,question_id,question_version),
            CHECK ((question IS NULL AND scoring_key IS NULL AND question_id IS NULL
                    AND question_version IS NULL) OR
                   (question IS NOT NULL AND scoring_key IS NOT NULL AND question_id IS NOT NULL
                    AND question_version IS NOT NULL
                    AND (question->>'question_id' = question_id) IS TRUE
                    AND (question->'version' = to_jsonb(question_version)) IS TRUE)),
            CHECK (state NOT IN ('ready','submitted') OR question IS NOT NULL)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_personalized_active ON personalized_jobs
          (owner_id,course_id,course_version) WHERE state IN ('running','unknown','failed','ready')
    """)
    op.execute("""
        CREATE INDEX ix_personalized_due ON personalized_jobs (updated_at,id)
        WHERE state IN ('running','unknown')
    """)
    op.execute("""
        CREATE TABLE personalized_dispatches (
            job_id uuid NOT NULL REFERENCES personalized_jobs(id) ON DELETE CASCADE,
            generation integer NOT NULL CHECK (generation > 0),
            round integer NOT NULL CHECK (round > 0),
            revision integer NOT NULL CHECK (revision BETWEEN 1 AND 3),
            step text NOT NULL CHECK (step IN ('generate','review')),
            attempt_id uuid NOT NULL UNIQUE REFERENCES om_run_settlements(attempt_id),
            lease_until timestamptz NOT NULL,
            PRIMARY KEY (job_id,generation,round,revision,step)
        )
    """)
    op.execute("""
        CREATE TABLE personalized_attempts (
            id uuid PRIMARY KEY,
            job_id uuid NOT NULL,
            owner_id uuid NOT NULL,
            course_id uuid NOT NULL,
            course_version text NOT NULL,
            question_id text NOT NULL,
            question_version integer NOT NULL,
            ordinal integer NOT NULL CHECK (ordinal > 0),
            feedback jsonb NOT NULL CHECK (jsonb_typeof(feedback) = 'object'),
            digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
            rule_version text NOT NULL,
            hint_seen boolean,
            submitted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (job_id,ordinal),
            UNIQUE (id,owner_id,ordinal),
            FOREIGN KEY (job_id,owner_id,course_id,course_version,question_id,question_version)
              REFERENCES personalized_jobs
                (id,owner_id,course_id,course_version,question_id,question_version)
              ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE INDEX ix_personalized_recent ON personalized_attempts (owner_id,submitted_at DESC,id)
        WHERE ordinal=1
    """)
    op.execute("""
        CREATE TABLE personalized_mistakes (
            attempt_id uuid PRIMARY KEY,
            owner_id uuid NOT NULL,
            ordinal integer NOT NULL DEFAULT 1 CHECK (ordinal=1),
            revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
            incorrect_count integer NOT NULL CHECK (incorrect_count >= 0),
            consolidated boolean NOT NULL DEFAULT false,
            last_activity_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY (attempt_id,owner_id,ordinal)
              REFERENCES personalized_attempts (id,owner_id,ordinal) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE personalized_receipts (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            course_id uuid NOT NULL REFERENCES free_courses(id) ON DELETE CASCADE,
            path text NOT NULL,
            key_digest text NOT NULL CHECK (key_digest ~ '^[0-9a-f]{64}$'),
            request_digest text NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
            status integer NOT NULL CHECK (status IN (200,202)),
            response jsonb NOT NULL CHECK (jsonb_typeof(response) = 'object'),
            PRIMARY KEY (owner_id,course_id,path,key_digest)
        )
    """)
    op.execute("""
        CREATE TABLE mastery_question_annotations (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            course_id uuid NOT NULL REFERENCES free_courses(id) ON DELETE CASCADE,
            course_version text NOT NULL,
            source text NOT NULL
              CHECK (source IN ('basic_quiz','variant','personalized','interaction')),
            source_id uuid NOT NULL,
            question_id text NOT NULL,
            question_version integer NOT NULL CHECK (question_version > 0),
            scoring_digest text NOT NULL CHECK (scoring_digest ~ '^[0-9a-f]{64}$'),
            attributions jsonb NOT NULL CHECK (jsonb_typeof(attributions) = 'array'),
            PRIMARY KEY (owner_id,course_id,course_version,source,source_id,
                         question_id,question_version)
        )
    """)


def downgrade() -> None:
    # Retain facts even when a deployment needs to roll back application code.
    op.execute("LOCK TABLE " + ", ".join(TABLES) + " IN ACCESS EXCLUSIVE MODE")
    conditions = " OR ".join(f"EXISTS (SELECT 1 FROM {name})" for name in TABLES)
    op.execute(f"""
        DO $$
        BEGIN
            IF {conditions} THEN
                RAISE EXCEPTION 'Personalized practice or mastery data prevents downgrade';
            END IF;
        END $$
    """)
    for table in reversed(TABLES):
        op.drop_table(table)
