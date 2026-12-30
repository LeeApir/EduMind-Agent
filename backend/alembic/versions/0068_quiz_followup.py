"""Add quiz follow-up records without rewriting frozen basic quiz submissions."""

from alembic import op

revision = "0068_quiz_followup"
down_revision = "0067_basic_quiz_product_prepare"
branch_labels = None
depends_on = None

KEY = "owner_id, submission_id, question_id, version"
COLUMNS = """
    owner_id uuid NOT NULL,
    submission_id uuid NOT NULL,
    question_id varchar(80) NOT NULL,
    version integer NOT NULL CHECK (version > 0)
"""
SOURCE_FK = f"""
  FOREIGN KEY ({KEY}) REFERENCES followup_sources ({KEY}) ON DELETE CASCADE
"""


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_followup_submission_paper", "basic_quiz_submissions", ["owner_id", "id", "paper_id"]
    )
    op.create_unique_constraint(
        "uq_followup_paper_course_version",
        "basic_quiz_papers",
        ["id", "course_id", "course_version"],
    )
    op.execute(f"""
        CREATE TABLE followup_sources (
            {COLUMNS},
            course_id uuid NOT NULL REFERENCES free_courses(id) ON DELETE CASCADE,
            course_version varchar(64) NOT NULL,
            paper_id uuid NOT NULL,
            review_digest varchar(64) NOT NULL CHECK (review_digest ~ '^[0-9a-f]{{64}}$'),
            rule_version varchar(64) NOT NULL,
            feedback jsonb NOT NULL CHECK (jsonb_typeof(feedback)='object'),
            submitted_at timestamptz NOT NULL,
            PRIMARY KEY ({KEY}),
            UNIQUE ({KEY},course_id,course_version),
            UNIQUE ({KEY},course_id,course_version,rule_version),
            FOREIGN KEY (owner_id,submission_id,paper_id)
                REFERENCES basic_quiz_submissions(owner_id,id,paper_id) ON DELETE CASCADE,
            FOREIGN KEY (paper_id,course_id,course_version)
                REFERENCES basic_quiz_papers(id,course_id,course_version) ON DELETE CASCADE,
            CHECK ((feedback#>>'{{question,question_id}}'=question_id
                AND feedback#>'{{question,version}}'=to_jsonb(version)) IS TRUE)
        )
    """)
    op.execute(f"""
        CREATE TABLE followup_jobs (
            id uuid PRIMARY KEY,
            {COLUMNS},
            kind text NOT NULL CHECK (kind IN ('explanation','variant')),
            generation integer NOT NULL CHECK (generation > 0),
            state text NOT NULL CHECK (state IN ('running','failed','unknown','ready','submitted')),
            step text NOT NULL,
            retryable boolean NOT NULL DEFAULT false CHECK (NOT retryable OR state='failed'),
            checkpoint_digest varchar(64) CHECK (checkpoint_digest ~ '^[0-9a-f]{{64}}$'),
            candidate jsonb,
            published_generation integer CHECK (published_generation BETWEEN 1 AND generation),
            published_question_id varchar(80),
            published_question_version integer CHECK (published_question_version > 0),
            public_content jsonb,
            scoring_key jsonb,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE ({KEY},kind),
            UNIQUE ({KEY},id,published_question_id,published_question_version),
            {SOURCE_FK},
            CHECK (step='review' OR (kind='explanation' AND step='explain')
                                 OR (kind='variant' AND step='variant')),
            CHECK ((public_content IS NOT NULL) = (state IN ('ready','submitted'))),
            CHECK ((published_generation IS NOT NULL) = (public_content IS NOT NULL)),
            CHECK (state<>'submitted' OR kind='variant'),
            CHECK (
              (kind='variant' AND public_content IS NOT NULL
                  AND published_question_id IS NOT NULL AND published_question_id<>question_id
                  AND published_question_version IS NOT NULL AND scoring_key IS NOT NULL
                  AND (public_content->>'question_id'=published_question_id) IS TRUE
                  AND (public_content->'version'=to_jsonb(published_question_version)) IS TRUE)
              OR ((kind='explanation' OR public_content IS NULL)
                  AND published_question_id IS NULL AND published_question_version IS NULL
                  AND scoring_key IS NULL)
            )
        )
    """)
    op.execute("""
        CREATE INDEX ix_followup_job_queue ON followup_jobs(updated_at,id) WHERE state='running'
    """)
    op.execute("""
        CREATE TABLE followup_dispatches (
            job_id uuid NOT NULL REFERENCES followup_jobs(id) ON DELETE CASCADE,
            generation integer NOT NULL CHECK (generation > 0),
            step text NOT NULL CHECK (step IN ('explain','variant','review')),
            attempt_id uuid UNIQUE NOT NULL REFERENCES om_run_settlements(attempt_id),
            lease_until timestamptz NOT NULL,
            reason_code varchar(64) CHECK (reason_code ~ '^[A-Z][A-Z0-9_]{0,63}$'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (job_id,generation,step)
        )
    """)
    op.execute(f"""
        CREATE TABLE followup_attempts (
            id uuid PRIMARY KEY,
            {COLUMNS},
            origin text NOT NULL CHECK (origin IN ('original','variant')),
            ordinal integer NOT NULL CHECK (ordinal > 0),
            course_id uuid NOT NULL,
            course_version varchar(64) NOT NULL,
            actual_question_id varchar(80) NOT NULL,
            actual_version integer NOT NULL CHECK (actual_version > 0),
            job_id uuid,
            source text NOT NULL CHECK (source IN ('variant','redo')),
            response jsonb NOT NULL CHECK (jsonb_typeof(response) IN ('string','array')),
            feedback jsonb NOT NULL CHECK (jsonb_typeof(feedback)='object'),
            result text NOT NULL CHECK (result IN ('correct','incorrect','self')),
            rule_version varchar(64) NOT NULL,
            reviewed_family varchar(160),
            novelty_check text NOT NULL DEFAULT 'unknown'
                CHECK (novelty_check IN ('distinct','equivalent','unknown')),
            hint_seen boolean,
            topic_id varchar(80),
            target varchar(500),
            review_version varchar(80),
            first_independent boolean NOT NULL DEFAULT false,
            at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE ({KEY},origin,ordinal),
            UNIQUE ({KEY},id,source,result),
            FOREIGN KEY ({KEY},course_id,course_version,rule_version)
              REFERENCES followup_sources ({KEY},course_id,course_version,rule_version)
              ON DELETE CASCADE,
            FOREIGN KEY ({KEY},job_id,actual_question_id,actual_version)
              REFERENCES followup_jobs ({KEY},id,published_question_id,published_question_version)
              ON DELETE CASCADE,
            CHECK ((origin='original' AND job_id IS NULL AND source='redo'
                    AND actual_question_id=question_id AND actual_version=version)
              OR (origin='variant' AND job_id IS NOT NULL
                    AND ((source='variant' AND ordinal=1) OR (source='redo' AND ordinal>1)))),
            CHECK ((feedback#>>'{{question,question_id}}'=actual_question_id
                AND feedback#>'{{question,version}}'=to_jsonb(actual_version)
                AND feedback->>'result'=result AND feedback->'response'=response) IS TRUE),
            CHECK (NOT first_independent OR (
                source='variant' AND result IN ('correct','incorrect')
                AND novelty_check='distinct' AND hint_seen IS FALSE
                AND nullif(btrim(reviewed_family),'') IS NOT NULL
                AND nullif(btrim(topic_id),'') IS NOT NULL AND nullif(btrim(target),'') IS NOT NULL
                AND nullif(btrim(review_version),'') IS NOT NULL))
        )
    """)
    op.execute(f"""
        CREATE UNIQUE INDEX uq_followup_variant_submit
        ON followup_attempts({KEY}) WHERE source='variant'
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_followup_independent_family
        ON followup_attempts(owner_id,course_id,topic_id,md5(target),
                             md5(reviewed_family))
        WHERE first_independent
    """)
    op.execute(f"""
        CREATE TABLE mistake_entries (
            {COLUMNS},
            origin text NOT NULL CHECK (origin IN ('original','variant')),
            course_id uuid NOT NULL,
            course_version varchar(64) NOT NULL,
            collection text NOT NULL CHECK (collection IN ('automatic','bookmark')),
            variant_attempt_id uuid,
            variant_attempt_source text GENERATED ALWAYS AS ('variant') STORED,
            variant_attempt_result text GENERATED ALWAYS AS ('incorrect') STORED,
            revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
            consolidated boolean NOT NULL DEFAULT false,
            incorrect_count integer NOT NULL CHECK (incorrect_count >= 0),
            last_activity_at timestamptz NOT NULL,
            PRIMARY KEY ({KEY},origin),
            FOREIGN KEY ({KEY},course_id,course_version)
                REFERENCES followup_sources ({KEY},course_id,course_version) ON DELETE CASCADE,
            FOREIGN KEY ({KEY},variant_attempt_id,variant_attempt_source,variant_attempt_result)
                REFERENCES followup_attempts ({KEY},id,source,result) ON DELETE CASCADE,
            CHECK ((origin='variant') = (variant_attempt_id IS NOT NULL)),
            CHECK ((collection='automatic' AND incorrect_count>0)
              OR (collection='bookmark' AND origin='original' AND incorrect_count=0))
        )
    """)
    op.execute("""
        CREATE INDEX ix_mistakes_activity
        ON mistake_entries(owner_id,consolidated,course_id,last_activity_at DESC)
    """)
    op.execute(f"""
        CREATE TABLE followup_receipts (
            {COLUMNS},
            method text NOT NULL CHECK (method='POST'),
            path varchar(512) NOT NULL,
            key_digest varchar(64) NOT NULL CHECK (key_digest ~ '^[0-9a-f]{{64}}$'),
            request_digest varchar(64) NOT NULL CHECK (request_digest ~ '^[0-9a-f]{{64}}$'),
            status integer NOT NULL CHECK (status IN (200,202)),
            response jsonb NOT NULL CHECK (jsonb_typeof(response)='object'),
            PRIMARY KEY (owner_id,method,path,key_digest),
            {SOURCE_FK}
        )
    """)
    op.execute("""
        CREATE FUNCTION followup_reject_update() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'immutable follow-up record' USING ERRCODE='23514';
        END;
        $$
    """)
    op.execute("""
        CREATE FUNCTION followup_keep_publication() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF OLD.public_content IS NOT NULL AND (
              NEW.generation IS DISTINCT FROM OLD.generation OR
              NEW.public_content IS DISTINCT FROM OLD.public_content OR
              NEW.scoring_key IS DISTINCT FROM OLD.scoring_key OR
              NEW.published_generation IS DISTINCT FROM OLD.published_generation OR
              NEW.published_question_id IS DISTINCT FROM OLD.published_question_id OR
              NEW.published_question_version IS DISTINCT FROM OLD.published_question_version
          ) THEN
            RAISE EXCEPTION 'immutable follow-up publication' USING ERRCODE='23514';
          END IF;
          RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER followup_keep_publication BEFORE UPDATE ON followup_jobs
        FOR EACH ROW EXECUTE FUNCTION followup_keep_publication()
    """)
    for table in ("followup_sources", "followup_attempts", "followup_receipts"):
        op.execute(f"""
            CREATE TRIGGER {table}_immutable BEFORE UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION followup_reject_update()
        """)


def downgrade() -> None:
    tables = (
        "followup_receipts",
        "mistake_entries",
        "followup_attempts",
        "followup_dispatches",
        "followup_jobs",
        "followup_sources",
    )
    op.execute("LOCK TABLE " + ", ".join(tables) + " IN ACCESS EXCLUSIVE MODE")
    predicate = " OR ".join(f"EXISTS (SELECT 1 FROM {table})" for table in tables)
    op.execute(f"""
        DO $$ BEGIN
            IF {predicate} THEN
                RAISE EXCEPTION 'Follow-up data prevents downgrade';
            END IF;
        END $$
    """)
    for table in tables:
        op.drop_table(table)
    op.execute("DROP FUNCTION followup_reject_update()")
    op.execute("DROP FUNCTION followup_keep_publication()")
    op.drop_constraint("uq_followup_paper_course_version", "basic_quiz_papers", type_="unique")
    op.drop_constraint("uq_followup_submission_paper", "basic_quiz_submissions", type_="unique")
