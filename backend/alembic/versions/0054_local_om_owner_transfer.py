"""Audit explicit ownership transfers for completed, unversioned OM courses."""

from alembic import op

revision = "0054_local_om_owner_transfer"
down_revision = "0053_om_course_progress"
branch_labels = None
depends_on = None

_TRANSFER_EXCEPTION = """
 IF NEW.user_id IS DISTINCT FROM OLD.user_id
 AND OLD.head_version_id IS NULL AND NEW.head_version_id IS NULL
 AND OLD.om_classroom IS NOT NULL
 AND (to_jsonb(NEW)-'user_id') = (to_jsonb(OLD)-'user_id')
 AND EXISTS (
   SELECT 1 FROM om_course_owner_transfers t JOIN om_course_jobs j ON j.id=t.job_id
   WHERE t.course_id=OLD.id AND t.transaction_id=pg_current_xact_id()
     AND t.previous_owner_id=OLD.user_id AND t.new_owner_id=NEW.user_id
     AND j.user_id=OLD.user_id AND j.course_id=OLD.id
     AND j.published_course_id=OLD.id AND j.state='succeeded'
 ) THEN RETURN NEW; END IF;
"""

_COURSE_GUARD = """
CREATE OR REPLACE FUNCTION fc_course_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN
   IF NOT EXISTS(SELECT 1 FROM users WHERE id=OLD.user_id) THEN RETURN OLD; END IF;
   RAISE EXCEPTION 'free course identity is immutable' USING ERRCODE='23514';
 END IF;
 {transfer}
 IF (to_jsonb(NEW)-'head_version_id') IS DISTINCT FROM (to_jsonb(OLD)-'head_version_id') THEN
   RAISE EXCEPTION 'free course origin is immutable' USING ERRCODE='23514';
 END IF;
 IF NEW.head_version_id IS DISTINCT FROM OLD.head_version_id AND OLD.head_version_id IS NOT NULL
 AND (NEW.head_version_id IS NULL OR NOT EXISTS(
   SELECT 1 FROM free_course_versions n JOIN free_course_versions o ON o.id=OLD.head_version_id
   WHERE n.id=NEW.head_version_id AND n.user_id=OLD.user_id AND n.course_id=OLD.id
   AND n.version>o.version)) THEN
   RAISE EXCEPTION 'free course head cannot move backwards' USING ERRCODE='23514';
 END IF;
 RETURN NEW;
END; $$
"""


def upgrade() -> None:
    op.execute("""
        CREATE TABLE om_course_owner_transfers (
            course_id uuid NOT NULL,
            job_id uuid NOT NULL,
            previous_owner_id uuid NOT NULL,
            new_owner_id uuid NOT NULL,
            transaction_id xid8 NOT NULL DEFAULT pg_current_xact_id(),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (course_id, transaction_id),
            CHECK (previous_owner_id <> new_owner_id)
        )
    """)
    op.execute("""
        CREATE FUNCTION om_owner_transfer_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'OM owner transfer history is append only' USING ERRCODE='23514';
        END; $$
    """)
    op.execute("""
        CREATE TRIGGER om_owner_transfer_protect
        BEFORE UPDATE OR DELETE ON om_course_owner_transfers
        FOR EACH ROW EXECUTE FUNCTION om_owner_transfer_append_only()
    """)
    op.execute(_COURSE_GUARD.format(transfer=_TRANSFER_EXCEPTION))


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN IF EXISTS (SELECT 1 FROM om_course_owner_transfers)
        THEN RAISE EXCEPTION 'OM ownership transfer history exists'; END IF; END $$
    """)
    op.execute(_COURSE_GUARD.format(transfer=""))
    op.drop_table("om_course_owner_transfers")
    op.execute("DROP FUNCTION om_owner_transfer_append_only()")
