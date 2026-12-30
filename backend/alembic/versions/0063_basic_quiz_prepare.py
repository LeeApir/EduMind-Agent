"""Queue and authorize basic quiz preparation independently of classroom execution."""

from alembic import op

revision = "0063_basic_quiz_prepare"
down_revision = "0062_basic_quiz_papers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql = """
        ALTER TABLE basic_quiz_topic_manifests
          ADD COLUMN auto_prepare boolean NOT NULL DEFAULT false;
        CREATE INDEX ix_basic_quiz_auto_prepare ON basic_quiz_topic_manifests(course_id)
          WHERE auto_prepare;
        ALTER TABLE basic_quiz_build_failures DROP CONSTRAINT ck_quiz_failure_stage,
          ADD CONSTRAINT ck_quiz_failure_stage CHECK (stage IN ('topics','questions','review'));
        CREATE TABLE basic_quiz_prepare_grants (
            course_id uuid NOT NULL REFERENCES free_courses(id) ON DELETE CASCADE,
            course_version varchar(64) NOT NULL,
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            stage varchar(12) NOT NULL CHECK (stage IN ('topics','questions','review')),
            grant_id uuid UNIQUE NOT NULL REFERENCES om_run_grants(id),
            PRIMARY KEY (course_id, course_version, stage)
        );
        CREATE TABLE basic_quiz_preparations (
            course_id uuid NOT NULL,
            course_version varchar(64) NOT NULL,
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            generation integer NOT NULL CHECK (generation > 0),
            stage varchar(12) NOT NULL CHECK (stage IN ('topics','questions','review')),
            state varchar(12) NOT NULL CHECK (state IN ('preparing','failed','unknown','ready')),
            retryable boolean NOT NULL DEFAULT false CHECK (NOT retryable OR state='failed'),
            attempt_id uuid REFERENCES om_run_settlements(attempt_id),
            deadline_at timestamptz,
            candidate_id uuid,
            course_pool uuid UNIQUE REFERENCES om_run_pools(id),
            updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (course_id, course_version),
            CHECK ((state='preparing' AND attempt_id IS NOT NULL) = (deadline_at IS NOT NULL)),
            CHECK ((stage='review') = (candidate_id IS NOT NULL)),
            FOREIGN KEY (course_id,course_version)
                REFERENCES basic_quiz_topic_manifests(course_id,course_version) ON DELETE CASCADE,
            FOREIGN KEY (course_id,course_version,candidate_id)
                REFERENCES basic_quiz_candidates(course_id,course_version,id) ON DELETE CASCADE
        );
        CREATE INDEX ix_basic_quiz_prepare_due ON basic_quiz_preparations(updated_at)
          WHERE state='preparing';
    """
    for statement in sql.strip().rstrip(";").split(";"):
        op.execute(statement)


def downgrade() -> None:
    sql = """
        DROP TABLE basic_quiz_preparations, basic_quiz_prepare_grants;
        DROP INDEX ix_basic_quiz_auto_prepare;
        ALTER TABLE basic_quiz_topic_manifests DROP COLUMN auto_prepare;
        ALTER TABLE basic_quiz_build_failures DROP CONSTRAINT ck_quiz_failure_stage,
          ADD CONSTRAINT ck_quiz_failure_stage CHECK (stage IN ('topics','questions','review'));
    """
    for statement in sql.strip().rstrip(";").split(";"):
        op.execute(statement)
