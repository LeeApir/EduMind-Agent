"""Add private course checkpoints and independent dispatch settlement."""

from alembic import op

revision = "0055_om_course_steps"
down_revision = "0054_local_om_owner_transfer"
branch_labels = None
depends_on = None

_JOB_SCOPE = """
    FOREIGN KEY (owner_id, job_id) REFERENCES om_course_jobs(user_id, id) ON DELETE CASCADE
"""
_COLUMNS = (
    "scheduler_version",
    "handout_scheduler_version",
    "class_policy",
    "handout_policy",
    "plan_revision",
    "prefix_count",
    "class_rev",
    "handout_rev",
)
_BUSINESS = (
    "om_run_branches",
    "om_run_steps",
    "om_run_attempts",
    "om_run_artifacts",
    "om_run_commands",
    "om_run_transitions",
)


def upgrade() -> None:
    op.execute("""
        ALTER TABLE om_course_jobs
        ADD CONSTRAINT uq_om_job_owner_id UNIQUE (user_id, id),
        ADD scheduler_version smallint NOT NULL DEFAULT 1,
        ADD handout_scheduler_version smallint NOT NULL DEFAULT 1,
        ADD class_policy text,
        ADD handout_policy text,
        ADD plan_revision integer NOT NULL DEFAULT 0,
        ADD prefix_count integer NOT NULL DEFAULT 0,
        ADD class_rev bigint NOT NULL DEFAULT 0,
        ADD handout_rev bigint NOT NULL DEFAULT 0,
        ADD CONSTRAINT ck_om_job_scheduling CHECK (
            scheduler_version IN (1, 2) AND handout_scheduler_version IN (1, 2)
            AND (scheduler_version = 1) = (class_policy IS NULL)
            AND (handout_scheduler_version = 1) = (handout_policy IS NULL)
            AND class_policy IN ('limited', 'step') IS NOT FALSE
            AND handout_policy IN ('limited', 'step') IS NOT FALSE
            AND least(plan_revision, prefix_count, class_rev, handout_rev) >= 0
        )
    """)
    op.execute("""
        CREATE TABLE om_run_grants (
            id uuid PRIMARY KEY,
            expires_at timestamptz NOT NULL,
            revoked boolean NOT NULL DEFAULT false,
            call_limit integer NOT NULL CHECK (call_limit > 0),
            byte_limit bigint NOT NULL CHECK (byte_limit > 0),
            token_limit bigint NOT NULL CHECK (token_limit > 0),
            used_calls integer NOT NULL DEFAULT 0,
            used_bytes bigint NOT NULL DEFAULT 0,
            used_tokens bigint NOT NULL DEFAULT 0,
            reserved_calls integer NOT NULL DEFAULT 0,
            reserved_bytes bigint NOT NULL DEFAULT 0,
            reserved_tokens bigint NOT NULL DEFAULT 0,
            CHECK (least(used_calls, used_bytes, used_tokens,
                         reserved_calls, reserved_bytes, reserved_tokens) >= 0)
        )
    """)
    op.execute("""
        CREATE TABLE om_run_pools (
            id uuid PRIMARY KEY,
            scope text NOT NULL CHECK (scope IN ('deployment','provider','owner','course')),
            capacity integer NOT NULL CHECK (capacity > 0),
            paused boolean NOT NULL DEFAULT false
        )
    """)
    op.execute("""
        CREATE TABLE om_run_settlements (
            attempt_id uuid PRIMARY KEY,
            grant_id uuid NOT NULL REFERENCES om_run_grants(id),
            reserved_bytes bigint NOT NULL CHECK (reserved_bytes > 0),
            reserved_tokens bigint NOT NULL CHECK (reserved_tokens > 0),
            dispatch_state text NOT NULL CHECK (
                dispatch_state IN ('reserved','dispatching','unknown','returned','unsent')
            ),
            dispatched_at timestamptz,
            detached_at timestamptz,
            released_at timestamptz,
            settled_at timestamptz,
            end_evidence text,
            receipt_digest varchar(64) CHECK (receipt_digest ~ '^[0-9a-f]{64}$'),
            calls integer CHECK (calls IN (0,1)),
            input_bytes bigint CHECK (input_bytes >= 0),
            tokens bigint CHECK (tokens >= 0),
            created_at timestamptz NOT NULL DEFAULT now(),
            CHECK ((released_at IS NULL) = (end_evidence IS NULL)),
            CHECK ((settled_at IS NULL) = (calls IS NULL)),
            CHECK ((settled_at IS NULL) = (receipt_digest IS NULL))
        )
    """)
    op.execute("""
        CREATE TABLE om_run_slots (
            pool_id uuid NOT NULL REFERENCES om_run_pools(id),
            attempt_id uuid NOT NULL REFERENCES om_run_settlements(attempt_id) ON DELETE CASCADE,
            lease_until timestamptz NOT NULL,
            PRIMARY KEY (pool_id, attempt_id)
        )
    """)
    op.execute("CREATE INDEX ix_om_run_slots_attempt ON om_run_slots(attempt_id)")
    op.execute(f"""
        CREATE TABLE om_run_branches (
            owner_id uuid NOT NULL, job_id uuid NOT NULL,
            branch text NOT NULL CHECK (branch IN ('classroom','handout')),
            state text NOT NULL CHECK (
                state IN ('queued','running','succeeded','paused','unknown','stopped')
            ),
            epoch bigint NOT NULL DEFAULT 0 CHECK (epoch >= 0),
            holder uuid,
            lease_until timestamptz,
            takeovers integer NOT NULL DEFAULT 0 CHECK (takeovers >= 0),
            pause_reason varchar(64),
            grant_id uuid REFERENCES om_run_grants(id),
            PRIMARY KEY (owner_id, job_id, branch),
            CHECK ((state = 'running') = (holder IS NOT NULL)),
            CHECK ((holder IS NULL) = (lease_until IS NULL)),
            {_JOB_SCOPE}
        )
    """)
    op.execute(f"""
        CREATE TABLE om_run_steps (
            id uuid PRIMARY KEY,
            owner_id uuid NOT NULL, job_id uuid NOT NULL,
            plan_revision integer NOT NULL CHECK (plan_revision > 0),
            kind text NOT NULL CHECK (
                kind IN ('outline','content','actions','assemble','publish','handout')
            ),
            scene_order integer NOT NULL CHECK (scene_order >= 0),
            outline_id text,
            revision integer NOT NULL CHECK (revision > 0),
            dependency_digest varchar(64) NOT NULL CHECK (dependency_digest ~ '^[0-9a-f]{{64}}$'),
            state text NOT NULL CHECK (
                state IN ('waiting','ready','running','accepted','retry_wait',
                          'paused','unknown','invalidated')
            ),
            accepted_artifact uuid,
            retry_count integer NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
            next_at timestamptz,
            failure_fingerprint varchar(64),
            UNIQUE (owner_id, job_id, id),
            UNIQUE (owner_id, job_id, plan_revision, kind, scene_order, revision),
            CHECK ((kind IN ('content','actions','assemble')) = (scene_order > 0)),
            CHECK ((scene_order > 0) = (outline_id IS NOT NULL)),
            CHECK (state <> 'accepted' OR accepted_artifact IS NOT NULL),
            {_JOB_SCOPE}
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_om_run_valid_step
        ON om_run_steps(owner_id, job_id, plan_revision, kind, scene_order)
        WHERE state <> 'invalidated'
    """)
    op.execute(f"""
        CREATE TABLE om_run_attempts (
            id uuid PRIMARY KEY,
            owner_id uuid NOT NULL, job_id uuid NOT NULL, step_id uuid NOT NULL,
            attempt_no integer NOT NULL CHECK (attempt_no > 0),
            epoch bigint NOT NULL CHECK (epoch >= 0),
            input_digest varchar(64) NOT NULL CHECK (input_digest ~ '^[0-9a-f]{{64}}$'),
            state text NOT NULL CHECK (
                state IN ('local','reserved','dispatching','unknown','returned','validated',
                          'committed','failed','unsent')
            ),
            settlement_ref uuid REFERENCES om_run_settlements(attempt_id),
            deadline_at timestamptz NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            finished_at timestamptz,
            result_code varchar(64),
            UNIQUE (owner_id, job_id, step_id, id),
            UNIQUE (step_id, attempt_no),
            CHECK (settlement_ref IS NULL OR settlement_ref = id),
            CHECK (state NOT IN ('reserved','dispatching','unknown') OR settlement_ref IS NOT NULL),
            FOREIGN KEY (owner_id, job_id, step_id)
              REFERENCES om_run_steps(owner_id, job_id, id) ON DELETE CASCADE,
            {_JOB_SCOPE}
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_om_run_unresolved_attempt ON om_run_attempts(step_id)
        WHERE state IN ('local','reserved','dispatching','unknown','returned','validated')
    """)
    op.execute(f"""
        CREATE TABLE om_run_artifacts (
            id uuid PRIMARY KEY,
            owner_id uuid NOT NULL, job_id uuid NOT NULL,
            step_id uuid NOT NULL, attempt_id uuid NOT NULL,
            role text NOT NULL CHECK (role IN ('candidate','rejected','historical')),
            schema_version integer NOT NULL CHECK (schema_version > 0),
            digest varchar(64) NOT NULL CHECK (digest ~ '^[0-9a-f]{{64}}$'),
            dependency_digest varchar(64) NOT NULL CHECK (dependency_digest ~ '^[0-9a-f]{{64}}$'),
            body jsonb CHECK (body IS NULL OR jsonb_typeof(body) = 'object'),
            created_at timestamptz NOT NULL DEFAULT now(),
            purged_at timestamptz,
            UNIQUE (owner_id, job_id, step_id, id),
            UNIQUE (step_id, attempt_id, role),
            CHECK ((body IS NULL) = (purged_at IS NOT NULL)),
            FOREIGN KEY (owner_id, job_id, step_id, attempt_id)
              REFERENCES om_run_attempts(owner_id, job_id, step_id, id) ON DELETE CASCADE,
            {_JOB_SCOPE}
        )
    """)
    op.execute("""
        ALTER TABLE om_run_steps ADD CONSTRAINT fk_om_run_accepted_artifact
          FOREIGN KEY (owner_id, job_id, id, accepted_artifact)
          REFERENCES om_run_artifacts(owner_id, job_id, step_id, id) DEFERRABLE INITIALLY DEFERRED
    """)
    op.execute(f"""
        CREATE TABLE om_run_commands (
            owner_id uuid NOT NULL, job_id uuid NOT NULL,
            operation text NOT NULL,
            key_digest varchar(64) NOT NULL CHECK (key_digest ~ '^[0-9a-f]{{64}}$'),
            params_digest varchar(64) NOT NULL CHECK (params_digest ~ '^[0-9a-f]{{64}}$'),
            request_revision bigint CHECK (request_revision >= 0),
            receipt jsonb NOT NULL CHECK (jsonb_typeof(receipt) = 'object'),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (owner_id, job_id, operation, key_digest),
            {_JOB_SCOPE}
        )
    """)
    op.execute(f"""
        CREATE TABLE om_run_transitions (
            id uuid PRIMARY KEY,
            owner_id uuid NOT NULL, job_id uuid NOT NULL,
            branch text NOT NULL CHECK (branch IN ('classroom','handout')),
            from_version smallint NOT NULL CHECK (from_version IN (1,2)),
            to_version smallint NOT NULL CHECK (to_version IN (1,2)),
            source_digest varchar(64) NOT NULL CHECK (source_digest ~ '^[0-9a-f]{{64}}$'),
            approval_version text NOT NULL,
            previous_counters jsonb NOT NULL CHECK (jsonb_typeof(previous_counters) = 'object'),
            created_at timestamptz NOT NULL DEFAULT now(),
            {_JOB_SCOPE}
        )
    """)
    op.execute("""
        CREATE FUNCTION om_run_detach() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE item record; receipt uuid;
        BEGIN
            FOR item IN
                SELECT id, state, settlement_ref FROM om_run_attempts
                WHERE owner_id = OLD.user_id AND job_id = OLD.id
                ORDER BY id
            LOOP
                IF item.settlement_ref IS NULL THEN
                    IF item.state IN ('reserved','dispatching','unknown') THEN
                        RAISE EXCEPTION 'unresolved OM attempt has no settlement'
                            USING ERRCODE='23514';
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
    """)
    op.execute("""
        CREATE TRIGGER om_run_detach_job BEFORE DELETE ON om_course_jobs
        FOR EACH ROW EXECUTE FUNCTION om_run_detach()
    """)
    op.execute("""
        CREATE FUNCTION om_run_guard_transfer() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (OLD.scheduler_version = 2 OR OLD.handout_scheduler_version = 2 OR EXISTS (
                SELECT 1 FROM om_run_transitions WHERE owner_id = OLD.user_id AND job_id = OLD.id
            )) AND NEW.user_id IS DISTINCT FROM OLD.user_id THEN
                RAISE EXCEPTION 'OM v2 ownership transfer is unsupported' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END; $$
    """)
    op.execute("""
        CREATE TRIGGER om_run_guard_job_transfer BEFORE UPDATE OF user_id ON om_course_jobs
        FOR EACH ROW EXECUTE FUNCTION om_run_guard_transfer()
    """)
    op.execute("""
        CREATE FUNCTION om_run_guard_artifact() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.body IS NOT NULL AND NEW.body IS NULL AND NEW.purged_at IS NOT NULL
               AND (to_jsonb(OLD) - 'body' - 'purged_at') =
                   (to_jsonb(NEW) - 'body' - 'purged_at') THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'OM artifact is immutable' USING ERRCODE='23514';
        END; $$
    """)
    op.execute("""
        CREATE TRIGGER om_run_guard_artifact_update BEFORE UPDATE ON om_run_artifacts
        FOR EACH ROW EXECUTE FUNCTION om_run_guard_artifact()
    """)


def downgrade() -> None:
    business = " OR ".join(f"EXISTS (SELECT 1 FROM {name})" for name in _BUSINESS)
    op.execute(f"""
        LOCK TABLE om_course_jobs, {", ".join(_BUSINESS)}, om_run_slots,
                   om_run_settlements, om_run_grants, om_run_pools IN ACCESS EXCLUSIVE MODE
    """)
    op.execute(f"""
        DO $$ BEGIN IF
            EXISTS (SELECT 1 FROM om_course_jobs
                    WHERE scheduler_version = 2 OR handout_scheduler_version = 2)
            OR {business}
            OR EXISTS (SELECT 1 FROM om_run_settlements)
            OR EXISTS (SELECT 1 FROM om_run_grants)
            THEN RAISE EXCEPTION 'OM scheduling history prevents downgrade'; END IF;
        END; $$
    """)
    op.execute("DROP TRIGGER om_run_guard_job_transfer ON om_course_jobs")
    op.execute("DROP TRIGGER om_run_detach_job ON om_course_jobs")
    op.execute("DROP FUNCTION om_run_guard_transfer()")
    op.execute("DROP FUNCTION om_run_detach()")
    op.drop_constraint("fk_om_run_accepted_artifact", "om_run_steps", type_="foreignkey")
    for name in reversed(_BUSINESS):
        op.drop_table(name)
    op.execute("DROP FUNCTION om_run_guard_artifact()")
    for name in ("slots", "settlements", "pools", "grants"):
        op.drop_table(f"om_run_{name}")
    op.drop_constraint("ck_om_job_scheduling", "om_course_jobs", type_="check")
    op.drop_constraint("uq_om_job_owner_id", "om_course_jobs", type_="unique")
    for name in reversed(_COLUMNS):
        op.drop_column("om_course_jobs", name)
