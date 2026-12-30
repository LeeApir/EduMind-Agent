"""Freeze account authorization for new daily practice jobs."""

from alembic import op

revision = "0082_account_practice_bindings"
down_revision = "0081_account_probe_queue"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE account_practice_bindings (
            owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            purpose text NOT NULL CHECK (purpose IN ('explanation','variant','personalized','evaluation')),
            job_id uuid NOT NULL,
            permission_id uuid NOT NULL,
            permission_version integer NOT NULL CHECK (permission_version > 0),
            PRIMARY KEY (purpose,job_id)
        )
    """)

    op.execute("""
        ALTER TABLE profile_evaluation_dispatches
          DROP CONSTRAINT profile_evaluation_dispatches_cost_micros_check,
          ADD CONSTRAINT profile_evaluation_dispatches_cost_micros_check CHECK (cost_micros >= 0)
    """)
    op.execute("ALTER TABLE profile_evaluation_consents ADD COLUMN account_dispatch boolean NOT NULL DEFAULT false")
    op.execute("DROP INDEX uq_profile_evaluation_consent")
    op.execute("""
        CREATE UNIQUE INDEX uq_profile_evaluation_consent ON profile_evaluation_consents(owner_id)
        WHERE revoked_at IS NULL AND NOT account_dispatch
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION profile_evaluation_on_submit() RETURNS trigger LANGUAGE plpgsql AS $$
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
            LEFT JOIN account_model_settings permission ON permission.owner_id=g.owner_id
                AND permission.kind='permission' AND permission.id=g.id
            LEFT JOIN account_model_settings settings ON settings.owner_id=g.owner_id
                AND settings.kind='budget' AND settings.id='00000000-0000-0000-0000-000000000000'
            WHERE g.owner_id=NEW.owner_id AND g.revoked_at IS NULL
                AND (NOT g.account_dispatch OR (
                    current_setting('edumind.account_evaluation', true)='on'
                    AND permission.version=1 AND permission.data->>'revoked'='false'
                    AND coalesce(settings.data->>'paused','false')='false'
                ))
                AND g.granted_at<=v_time AND g.expires_at>clock_timestamp()
                AND c.om_classroom IS NOT NULL AND v_version ~ '^[0-9a-f]{64}$'
                AND NOT EXISTS (SELECT 1 FROM catalog_releases r WHERE r.id=c.id)
            ORDER BY g.account_dispatch DESC,g.granted_at DESC,g.id
            LIMIT 1 ON CONFLICT (source,source_id) DO NOTHING;
            RETURN NEW;
        END $$
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            LOCK TABLE account_practice_bindings IN ACCESS EXCLUSIVE MODE;
            IF EXISTS (SELECT 1 FROM account_practice_bindings)
                OR EXISTS (SELECT 1 FROM profile_evaluation_consents WHERE account_dispatch) THEN
                RAISE EXCEPTION 'daily practice bindings must be empty before downgrade';
            END IF;
        END $$
    """)
    op.drop_table("account_practice_bindings")
    op.execute("DROP INDEX uq_profile_evaluation_consent")
    op.execute("""
        CREATE UNIQUE INDEX uq_profile_evaluation_consent ON profile_evaluation_consents(owner_id)
        WHERE revoked_at IS NULL
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION profile_evaluation_on_submit() RETURNS trigger LANGUAGE plpgsql AS $$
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
    op.drop_column("profile_evaluation_consents", "account_dispatch")
    op.execute("""
        ALTER TABLE profile_evaluation_dispatches
          DROP CONSTRAINT profile_evaluation_dispatches_cost_micros_check,
          ADD CONSTRAINT profile_evaluation_dispatches_cost_micros_check CHECK (cost_micros > 0)
    """)
