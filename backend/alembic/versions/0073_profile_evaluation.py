"""Queue authorized evaluation signals and separate business data from settlement."""

from alembic import op

revision = "0073_profile_evaluation"
down_revision = "0072_learning_activity"
branch_labels = None
depends_on = None

TABLES = (
    "profile_evaluation_dispatches", "profile_evaluation_covered", "profile_evaluation_jobs",
    "profile_evaluation_events", "profile_evaluation_consents",
)
SOURCES = ("basic_quiz_submissions", "followup_attempts", "personalized_attempts")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE profile_evaluation_consents (
            id uuid PRIMARY KEY,
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            policy_digest text NOT NULL CHECK (policy_digest ~ '^[0-9a-f]{64}$'),
            granted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            expires_at timestamptz NOT NULL CHECK (expires_at > granted_at),
            revoked_at timestamptz,
            UNIQUE (id,owner_id)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_profile_evaluation_consent
        ON profile_evaluation_consents(owner_id) WHERE revoked_at IS NULL
    """)
    op.execute("""
        CREATE TABLE profile_evaluation_events (
            seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
            owner_id uuid NOT NULL,
            course_id uuid NOT NULL REFERENCES free_courses(id) ON DELETE CASCADE,
            course_version text NOT NULL CHECK (course_version ~ '^[0-9a-f]{64}$'),
            consent_id uuid NOT NULL,
            source text NOT NULL CHECK (source IN ('basic_quiz','variant','personalized')),
            source_id uuid NOT NULL,
            quiz_id uuid REFERENCES basic_quiz_submissions(id) ON DELETE CASCADE,
            variant_id uuid REFERENCES followup_attempts(id) ON DELETE CASCADE,
            practice_id uuid REFERENCES personalized_attempts(id) ON DELETE CASCADE,
            occurred_at timestamptz NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            processed_at timestamptz,
            PRIMARY KEY (source,source_id),
            FOREIGN KEY (consent_id,owner_id)
                REFERENCES profile_evaluation_consents(id,owner_id) ON DELETE CASCADE,
            CHECK (num_nonnulls(quiz_id,variant_id,practice_id)=1 AND (
                (source='basic_quiz' AND (quiz_id=source_id) IS TRUE) OR
                (source='variant' AND (variant_id=source_id) IS TRUE) OR
                (source='personalized' AND (practice_id=source_id) IS TRUE)
            ))
        )
    """)
    op.execute("""
        CREATE INDEX ix_profile_evaluation_pending ON profile_evaluation_events(seq)
            WHERE processed_at IS NULL
    """)
    op.execute("""
        CREATE TABLE profile_evaluation_jobs (
            id uuid PRIMARY KEY,
            owner_id uuid NOT NULL,
            course_id uuid NOT NULL REFERENCES free_courses(id) ON DELETE CASCADE,
            course_version text NOT NULL CHECK (course_version ~ '^[0-9a-f]{64}$'),
            consent_id uuid NOT NULL,
            trigger_seq bigint NOT NULL CHECK (trigger_seq > 0),
            source_event_seq bigint NOT NULL,
            first_quiz_id uuid NOT NULL,
            body jsonb CHECK (jsonb_typeof(body)='object'),
            format_version text,
            snapshot jsonb CHECK (jsonb_typeof(snapshot)='array'),
            snapshot_digest text NOT NULL CHECK (snapshot_digest ~ '^[0-9a-f]{64}$'),
            state text NOT NULL CHECK (state IN (
                'queued','reserved','dispatching','unknown','awaiting_review',
                'completed','failed','cancelled'
            )),
            stage text NOT NULL DEFAULT 'draft' CHECK (stage IN ('draft','review')),
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            checked_at timestamptz,
            charged boolean NOT NULL DEFAULT false,
            UNIQUE (owner_id,course_id,course_version,trigger_seq),
            FOREIGN KEY (consent_id,owner_id)
                REFERENCES profile_evaluation_consents(id,owner_id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_profile_eval_active ON profile_evaluation_jobs(
            owner_id,course_id,course_version
        ) WHERE state IN ('queued','reserved','dispatching','unknown','awaiting_review')
    """)
    op.execute("""
        CREATE TABLE profile_evaluation_covered (
            job_id uuid NOT NULL REFERENCES profile_evaluation_jobs(id) ON DELETE CASCADE,
            attempt_key text NOT NULL CHECK (attempt_key ~ '^[0-9a-f]{64}$'),
            PRIMARY KEY (job_id,attempt_key)
        )
    """)
    op.execute("""
        CREATE TABLE profile_evaluation_dispatches (
            attempt_id uuid PRIMARY KEY REFERENCES om_run_settlements(attempt_id),
            job_id uuid REFERENCES profile_evaluation_jobs(id) ON DELETE SET NULL,
            stage text NOT NULL CHECK (stage IN ('draft','review')),
            owner_key text NOT NULL CHECK (owner_key ~ '^[0-9a-f]{64}$'),
            cost_micros bigint NOT NULL CHECK (cost_micros > 0),
            lease_until timestamptz NOT NULL,
            active boolean NOT NULL DEFAULT true
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_profile_eval_dispatch ON profile_evaluation_dispatches(job_id,stage)
        WHERE active AND job_id IS NOT NULL
    """)
    op.execute("""
        CREATE INDEX ix_profile_eval_leases ON profile_evaluation_dispatches(lease_until)
        WHERE active
    """)
    op.execute("""
        CREATE FUNCTION profile_evaluation_on_submit() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            v_source text := TG_ARGV[0];
            v_course uuid;
            v_version text;
            v_time timestamptz;
        BEGIN
            IF v_source='basic_quiz' THEN
                SELECT course_id,course_version INTO v_course,v_version
                    FROM basic_quiz_papers WHERE id=NEW.paper_id;
                v_time := NEW.submitted_at;
            ELSE
                v_course := NEW.course_id;
                v_version := NEW.course_version;
                IF v_source='variant' THEN
                    IF NEW.source<>'variant' OR NEW.ordinal<>1 THEN RETURN NEW; END IF;
                    v_time := NEW.at;
                ELSE
                    IF NEW.ordinal<>1 THEN RETURN NEW; END IF;
                    v_time := NEW.submitted_at;
                END IF;
            END IF;
            INSERT INTO profile_evaluation_events (
                owner_id,course_id,course_version,consent_id,source,source_id,occurred_at,
                quiz_id,variant_id,practice_id
            )
            SELECT NEW.owner_id,v_course,v_version,g.id,v_source,NEW.id,v_time,
                CASE WHEN v_source='basic_quiz' THEN NEW.id END,
                CASE WHEN v_source='variant' THEN NEW.id END,
                CASE WHEN v_source='personalized' THEN NEW.id END
            FROM profile_evaluation_consents g
            JOIN free_courses c ON c.id=v_course AND c.user_id=g.owner_id
            JOIN users u ON u.id=g.owner_id AND u.kind='account'
            WHERE g.owner_id=NEW.owner_id AND g.revoked_at IS NULL
                AND g.granted_at<=v_time AND g.expires_at>clock_timestamp()
                AND c.om_classroom IS NOT NULL AND v_version ~ '^[0-9a-f]{64}$'
                AND NOT EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=c.id)
            ON CONFLICT (source,source_id) DO NOTHING;
            RETURN NEW;
        END $$
    """)
    for table, source in zip(SOURCES, ("basic_quiz", "variant", "personalized"), strict=True):
        op.execute(f"""
            CREATE TRIGGER profile_evaluation_signal AFTER INSERT ON {table}
            FOR EACH ROW EXECUTE FUNCTION profile_evaluation_on_submit('{source}')
        """)


def downgrade() -> None:
    op.execute("LOCK TABLE " + ", ".join(TABLES) + " IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM profile_evaluation_dispatches)
                OR EXISTS (SELECT 1 FROM profile_evaluation_jobs)
                OR EXISTS (SELECT 1 FROM profile_evaluation_events)
                OR EXISTS (SELECT 1 FROM profile_evaluation_consents)
            THEN RAISE EXCEPTION 'Profile evaluation data prevents downgrade';
            END IF;
        END $$
    """)
    for table in SOURCES:
        op.execute(f"DROP TRIGGER profile_evaluation_signal ON {table}")
    op.execute("DROP FUNCTION profile_evaluation_on_submit()")
    for table in TABLES:
        op.drop_table(table)
