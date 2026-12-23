"""Bind the common dispatch pools to jobs and preserve legacy in-flight receipts."""

from alembic import op

revision = "0056_om_course_runtime"
down_revision = "0055_om_course_steps"
branch_labels = None
depends_on = None

_DETACH = """
CREATE OR REPLACE FUNCTION om_run_detach() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE item record; receipt uuid;
BEGIN
    FOR item IN
        SELECT id, state, settlement_ref FROM om_run_attempts
        WHERE owner_id = OLD.user_id AND job_id = OLD.id
        {legacy}
        ORDER BY id
    LOOP
        IF item.settlement_ref IS NULL THEN
            IF item.state IN ('reserved','dispatching','unknown') THEN
                RAISE EXCEPTION 'unresolved OM attempt has no settlement' USING ERRCODE='23514';
            END IF;
            CONTINUE;
        END IF;
        UPDATE om_run_settlements SET detached_at = now()
        WHERE attempt_id = item.settlement_ref RETURNING attempt_id INTO receipt;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'missing OM settlement' USING ERRCODE='23514';
        END IF;
    END LOOP;
    RETURN OLD;
END; $$
"""


def upgrade() -> None:
    op.execute("""
        ALTER TABLE om_run_grants
          ADD authorization_kind text NOT NULL DEFAULT 'trial',
          ALTER COLUMN call_limit DROP NOT NULL,
          ALTER COLUMN byte_limit DROP NOT NULL,
          ALTER COLUMN token_limit DROP NOT NULL,
          ADD CONSTRAINT ck_om_run_grant_kind CHECK (
            (authorization_kind='trial' AND call_limit IS NOT NULL
                AND byte_limit IS NOT NULL AND token_limit IS NOT NULL)
            OR (authorization_kind='product' AND call_limit IS NULL
                AND byte_limit IS NULL AND token_limit IS NULL)
          )
    """)
    op.execute("""
        CREATE TABLE om_runtime_control (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            deployment_pool uuid UNIQUE NOT NULL REFERENCES om_run_pools(id),
            provider_pool uuid UNIQUE NOT NULL REFERENCES om_run_pools(id),
            activated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE om_runtime_owners (
            owner_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            pool_id uuid UNIQUE NOT NULL REFERENCES om_run_pools(id)
        )
    """)
    op.execute("""
        CREATE TABLE om_runtime_jobs (
            owner_id uuid NOT NULL, job_id uuid NOT NULL,
            grant_id uuid UNIQUE NOT NULL REFERENCES om_run_grants(id),
            course_pool uuid UNIQUE NOT NULL REFERENCES om_run_pools(id),
            PRIMARY KEY (owner_id,job_id),
            FOREIGN KEY (owner_id,job_id) REFERENCES om_course_jobs(user_id,id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE om_legacy_dispatches (
            attempt_id uuid PRIMARY KEY REFERENCES om_run_settlements(attempt_id),
            owner_id uuid NOT NULL, job_id uuid NOT NULL,
            branch text NOT NULL CHECK (branch IN ('classroom','handout')),
            stage text NOT NULL,
            deadline_at timestamptz NOT NULL,
            FOREIGN KEY (owner_id,job_id) REFERENCES om_course_jobs(user_id,id) ON DELETE CASCADE
        )
    """)
    op.execute("CREATE INDEX ix_om_legacy_job ON om_legacy_dispatches(owner_id,job_id)")
    op.execute(
        _DETACH.format(
            legacy="""
        UNION ALL
        SELECT attempt_id AS id, 'dispatching' AS state, attempt_id AS settlement_ref
        FROM om_legacy_dispatches WHERE owner_id=OLD.user_id AND job_id=OLD.id
    """
        )
    )


def downgrade() -> None:
    op.execute("""
        LOCK TABLE om_course_jobs, om_runtime_control, om_runtime_owners, om_runtime_jobs,
                   om_legacy_dispatches, om_run_grants IN ACCESS EXCLUSIVE MODE
    """)
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM om_runtime_control)
            OR EXISTS (SELECT 1 FROM om_runtime_jobs)
            OR EXISTS (SELECT 1 FROM om_runtime_owners)
            OR EXISTS (SELECT 1 FROM om_legacy_dispatches)
            OR EXISTS (SELECT 1 FROM om_run_grants WHERE authorization_kind='product')
            THEN RAISE EXCEPTION 'OM runtime history prevents downgrade'; END IF;
        END; $$
    """)
    op.execute(_DETACH.format(legacy=""))
    for name in (
        "om_legacy_dispatches",
        "om_runtime_jobs",
        "om_runtime_owners",
        "om_runtime_control",
    ):
        op.drop_table(name)
    op.execute("""
        ALTER TABLE om_run_grants
          DROP CONSTRAINT ck_om_run_grant_kind,
          ALTER COLUMN call_limit SET NOT NULL,
          ALTER COLUMN byte_limit SET NOT NULL,
          ALTER COLUMN token_limit SET NOT NULL,
          DROP COLUMN authorization_kind
    """)
