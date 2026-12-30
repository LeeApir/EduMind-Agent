"""Track verified learning sources and accepted resume positions."""

from alembic import op

revision = "0072_learning_activity"
down_revision = "0071_personalized_practice"
branch_labels = None
depends_on = None

SOURCES = {
    "basic_quiz_submissions": "basic_quiz",
    "followup_attempts": "followup",
    "personalized_attempts": "personalized",
}
TABLES = (
    "learning_position_receipts", "learning_position_leases", "learning_positions",
    "learning_activity_index", "learning_activity_watermarks",
)
SCOPE = """
    owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    course_id uuid NOT NULL,
    private_course_id uuid REFERENCES free_courses(id) ON DELETE CASCADE,
    shared_release_id uuid REFERENCES catalog_releases(id) ON DELETE CASCADE,
    course_version text NOT NULL CHECK (length(course_version) BETWEEN 1 AND 80),
    CHECK (
        (private_course_id IS NOT NULL AND private_course_id=course_id
         AND shared_release_id IS NULL)
        OR (shared_release_id IS NOT NULL AND shared_release_id=course_id
            AND private_course_id IS NULL)
    )
"""


def upgrade() -> None:
    op.execute("""
        CREATE TABLE learning_activity_watermarks (
            owner_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            last_seq bigint NOT NULL CHECK (last_seq > 0)
        )
    """)
    op.execute(f"""
        CREATE TABLE learning_activity_index (
            {SCOPE},
            source text NOT NULL,
            source_id uuid NOT NULL,
            kind text NOT NULL,
            occurred_at timestamptz NOT NULL,
            ingest_seq bigint NOT NULL,
            locator jsonb,
            basic_quiz_id uuid REFERENCES basic_quiz_submissions(id) ON DELETE CASCADE,
            followup_id uuid REFERENCES followup_attempts(id) ON DELETE CASCADE,
            personalized_id uuid REFERENCES personalized_attempts(id) ON DELETE CASCADE,
            PRIMARY KEY (owner_id,source,source_id),
            UNIQUE (owner_id,ingest_seq),
            CHECK (
                (source='position' AND kind IN ('classroom','handout')
                 AND num_nonnulls(basic_quiz_id,followup_id,personalized_id)=0
                 AND (jsonb_typeof(locator)='object') IS TRUE)
                OR (num_nonnulls(basic_quiz_id,followup_id,personalized_id)=1
                    AND locator IS NULL AND private_course_id IS NOT NULL AND (
                      (source='basic_quiz' AND kind='quiz' AND (basic_quiz_id=source_id) IS TRUE)
                      OR (source='followup' AND kind='review' AND (followup_id=source_id) IS TRUE)
                      OR (source='personalized' AND kind IN ('practice','review')
                          AND (personalized_id=source_id) IS TRUE)
                ))
            )
        )
    """)
    op.execute("""
        CREATE INDEX ix_learning_activity_order
          ON learning_activity_index (owner_id,occurred_at DESC,ingest_seq DESC)
    """)
    op.execute("""
        CREATE INDEX ix_learning_activity_course
          ON learning_activity_index (owner_id,course_id,occurred_at DESC,ingest_seq DESC)
    """)
    op.execute("""
        CREATE INDEX ix_learning_activity_retention
          ON learning_activity_index (occurred_at) WHERE source='position'
    """)
    op.execute(f"""
        CREATE TABLE learning_positions (
            {SCOPE},
            kind text NOT NULL CHECK (kind IN ('classroom','handout')),
            revision bigint NOT NULL CHECK (revision > 0),
            locator jsonb NOT NULL CHECK (jsonb_typeof(locator)='object'),
            accepted_at timestamptz NOT NULL,
            PRIMARY KEY (owner_id,course_id,kind)
        )
    """)
    op.execute(f"""
        CREATE TABLE learning_position_leases (
            {SCOPE},
            lease_id uuid PRIMARY KEY,
            session_key varchar(64) NOT NULL REFERENCES auth_sessions(token_hash) ON DELETE CASCADE,
            kind text NOT NULL CHECK (kind IN ('classroom','handout')),
            expires_at timestamptz NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE learning_position_receipts (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            course_id uuid NOT NULL,
            kind text NOT NULL CHECK (kind IN ('classroom','handout')),
            lease_id uuid NOT NULL REFERENCES learning_position_leases(lease_id) ON DELETE CASCADE,
            key_digest varchar(64) NOT NULL,
            request_digest varchar(64) NOT NULL,
            activity_id uuid NOT NULL,
            position_revision bigint NOT NULL,
            accepted_at timestamptz NOT NULL,
            expires_at timestamptz NOT NULL,
            PRIMARY KEY (owner_id,course_id,kind,key_digest)
        )
    """)
    op.execute("""
        CREATE INDEX ix_learning_position_receipts_lease ON learning_position_receipts (lease_id)
    """)
    for table in ("learning_position_leases", "learning_position_receipts"):
        op.execute(f"CREATE INDEX ix_{table}_expiry ON {table} (expires_at)")
    for column in ("basic_quiz_id", "followup_id", "personalized_id"):
        op.execute(f"""
            CREATE INDEX ix_learning_activity_{column}
            ON learning_activity_index ({column}) WHERE {column} IS NOT NULL
        """)
    op.execute("""
        CREATE INDEX ix_learning_position_leases_session
          ON learning_position_leases (session_key)
    """)
    op.execute("""
        CREATE INDEX ix_learning_position_leases_owner
          ON learning_position_leases (owner_id)
    """)
    for table in ("learning_activity_index", "learning_positions", "learning_position_leases"):
        op.execute(f"CREATE INDEX ix_{table}_private ON {table} (private_course_id)")
        op.execute(f"CREATE INDEX ix_{table}_shared ON {table} (shared_release_id)")

    op.execute("""
        CREATE FUNCTION learning_activity_next_seq(p_owner uuid) RETURNS bigint LANGUAGE sql AS $$
          INSERT INTO learning_activity_watermarks(owner_id,last_seq) VALUES (p_owner,1)
          ON CONFLICT (owner_id) DO UPDATE SET last_seq=learning_activity_watermarks.last_seq+1
          RETURNING last_seq
        $$
    """)
    op.execute("""
        CREATE FUNCTION learning_activity_submission() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
          v_course uuid;
          v_version text;
          v_occurred timestamptz;
          v_kind text;
          v_source text := TG_ARGV[0];
        BEGIN
          IF v_source='basic_quiz' THEN
            SELECT course_id,course_version INTO v_course,v_version
              FROM basic_quiz_papers WHERE id=NEW.paper_id;
            v_kind := 'quiz';
            v_occurred := NEW.submitted_at;
          ELSE
            v_course := NEW.course_id;
            v_version := NEW.course_version;
            IF v_source='followup' THEN
              v_kind := 'review';
              v_occurred := NEW.at;
            ELSE
              v_kind := CASE WHEN NEW.ordinal=1 THEN 'practice' ELSE 'review' END;
              v_occurred := NEW.submitted_at;
            END IF;
          END IF;
          IF NOT EXISTS (
            SELECT 1 FROM free_courses c JOIN users u ON u.id=c.user_id
            WHERE c.id=v_course AND c.user_id=NEW.owner_id AND u.kind='account'
              AND c.om_classroom IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=c.id)
          ) THEN
            RETURN NEW;
          END IF;
          INSERT INTO learning_activity_index (
            owner_id,course_id,private_course_id,course_version,source,source_id,
            kind,occurred_at,ingest_seq,basic_quiz_id,followup_id,personalized_id
          ) VALUES (
            NEW.owner_id,v_course,v_course,v_version,v_source,NEW.id,
            v_kind,v_occurred,learning_activity_next_seq(NEW.owner_id),
            CASE WHEN v_source='basic_quiz' THEN NEW.id END,
            CASE WHEN v_source='followup' THEN NEW.id END,
            CASE WHEN v_source='personalized' THEN NEW.id END
          );
          RETURN NEW;
        END
        $$
    """)
    for table, source in SOURCES.items():
        op.execute(f"""
            CREATE TRIGGER learning_activity_on_submit AFTER INSERT ON {table}
            FOR EACH ROW EXECUTE FUNCTION learning_activity_submission('{source}')
        """)
    op.execute("""
        CREATE FUNCTION learning_activity_revoke_scope() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_TABLE_NAME='catalog_releases' THEN
            DELETE FROM learning_activity_index
              WHERE private_course_id=NEW.id OR shared_release_id=NEW.id;
            DELETE FROM learning_positions
              WHERE private_course_id=NEW.id OR shared_release_id=NEW.id;
            DELETE FROM learning_position_leases
              WHERE private_course_id=NEW.id OR shared_release_id=NEW.id;
          ELSE
            DELETE FROM learning_activity_index WHERE private_course_id=NEW.id;
            DELETE FROM learning_positions WHERE private_course_id=NEW.id;
            DELETE FROM learning_position_leases WHERE private_course_id=NEW.id;
          END IF;
          RETURN NEW;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER learning_activity_catalog_insert AFTER INSERT ON catalog_releases
        FOR EACH ROW EXECUTE FUNCTION learning_activity_revoke_scope()
    """)
    op.execute("""
        CREATE TRIGGER learning_activity_catalog_revoke AFTER UPDATE OF status ON catalog_releases
        FOR EACH ROW WHEN (NEW.status='revoked' AND OLD.status IS DISTINCT FROM NEW.status)
        EXECUTE FUNCTION learning_activity_revoke_scope()
    """)
    op.execute("""
        CREATE TRIGGER learning_activity_private_owner AFTER UPDATE OF user_id ON free_courses
        FOR EACH ROW WHEN (OLD.user_id IS DISTINCT FROM NEW.user_id)
        EXECUTE FUNCTION learning_activity_revoke_scope()
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE " + ", ".join(TABLES) + " IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM learning_positions)
               OR EXISTS (SELECT 1 FROM learning_activity_index WHERE source='position')
            THEN RAISE EXCEPTION 'Learning positions or activity prevent downgrade';
            END IF;
        END $$
    """)
    for table in SOURCES:
        op.execute(f"DROP TRIGGER learning_activity_on_submit ON {table}")
    op.execute("DROP TRIGGER learning_activity_catalog_insert ON catalog_releases")
    op.execute("DROP TRIGGER learning_activity_catalog_revoke ON catalog_releases")
    op.execute("DROP TRIGGER learning_activity_private_owner ON free_courses")
    op.execute("DROP FUNCTION learning_activity_revoke_scope()")
    op.execute("DROP FUNCTION learning_activity_submission()")
    op.execute("DROP FUNCTION learning_activity_next_seq(uuid)")
    for table in TABLES:
        op.drop_table(table)
