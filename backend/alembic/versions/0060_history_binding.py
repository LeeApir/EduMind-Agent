"""Permit only audited, owner-only changes during an offline account binding."""

from alembic import op

revision = "0060_history_binding"
down_revision = "0059_accounts"
branch_labels = None
depends_on = None

GUARDS = (
    "fc_course_guard",
    "fc_immutable",
    "fc_operation_protect",
    "fc_step_guard",
    "om_run_guard_transfer",
    "om_run_guard_artifact",
)
CHECK = """
 IF TG_OP='UPDATE' AND current_user='edumind_history_maintenance' THEN
   IF history_owner_change(TG_TABLE_NAME, to_jsonb(OLD), to_jsonb(NEW)) THEN
     RETURN NEW;
   END IF;
 END IF;
"""


def change_guards(*, install: bool) -> None:
    for name in GUARDS:
        connection = op.get_bind()
        body = connection.exec_driver_sql(
            f"SELECT pg_get_functiondef('public.{name}()'::regprocedure)"
        ).scalar_one()
        if install:
            if "BEGIN" not in body or CHECK in body:
                raise RuntimeError("Unexpected guard definition")
            body = body.replace("BEGIN", "BEGIN" + CHECK, 1)
        else:
            if CHECK not in body:
                raise RuntimeError("Missing binding guard")
            body = body.replace(CHECK, "", 1)
        connection.exec_driver_sql(body)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE history_bindings (
            operation_id uuid PRIMARY KEY, target_id uuid NOT NULL,
            manifest_digest text NOT NULL UNIQUE, manifest jsonb NOT NULL,
            transaction_id xid8 NOT NULL DEFAULT pg_current_xact_id(),
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE history_binding_rows (
            operation_id uuid NOT NULL REFERENCES history_bindings(operation_id),
            table_name text NOT NULL, row_key jsonb NOT NULL,
            source_id uuid NOT NULL, content_digest text NOT NULL,
            PRIMARY KEY(table_name,row_key,source_id)
        )
    """)
    op.execute("""
        CREATE FUNCTION history_owner_change(relation text, before_row jsonb, after_row jsonb)
        RETURNS boolean LANGUAGE sql STABLE SET search_path=pg_catalog, public AS $$
          SELECT current_user='edumind_history_maintenance'
            AND (before_row - 'user_id' - 'owner_id') = (after_row - 'user_id' - 'owner_id')
            AND EXISTS (
              SELECT 1 FROM history_binding_rows r JOIN history_bindings b USING(operation_id)
              JOIN users u ON u.id=b.target_id AND u.kind='account'
              WHERE r.table_name=relation AND b.transaction_id=pg_current_xact_id()
              AND r.source_id=coalesce(before_row->>'user_id', before_row->>'owner_id')::uuid
              AND b.target_id=coalesce(after_row->>'user_id', after_row->>'owner_id')::uuid
              AND before_row @> r.row_key
              AND r.content_digest=encode(sha256(convert_to(
                  (before_row - 'user_id' - 'owner_id')::text,'UTF8')), 'hex')
            )
        $$
    """)
    op.execute("""
        CREATE FUNCTION history_binding_insert() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF current_user <> 'edumind_history_maintenance' THEN
            RAISE EXCEPTION 'History maintenance role required' USING ERRCODE='42501';
          END IF;
          RETURN NEW;
        END; $$
    """)
    for table in ("history_bindings", "history_binding_rows"):
        op.execute(f"""
            CREATE TRIGGER {table}_insert BEFORE INSERT ON {table}
            FOR EACH ROW EXECUTE FUNCTION history_binding_insert()
        """)
        op.execute(f"""
            CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION om_owner_transfer_append_only()
        """)
    change_guards(install=True)
    op.execute("""
        CREATE TABLE history_binding_constraints (
          table_name text NOT NULL, constraint_name text NOT NULL,
          PRIMARY KEY(table_name,constraint_name)
        )
    """)
    op.execute("""
        DO $$ DECLARE constraint_row record;
        BEGIN
          FOR constraint_row IN SELECT conrelid::regclass AS relation, conname
            FROM pg_constraint WHERE contype='f' AND NOT condeferrable
            AND conrelid::regclass::text ~ '^(free_course|om_course|om_run|om_runtime|om_legacy)'
            AND pg_get_constraintdef(oid) ~ 'FOREIGN KEY [(](user_id|owner_id),'
          LOOP
            INSERT INTO history_binding_constraints
              VALUES (constraint_row.relation::text, constraint_row.conname);
            EXECUTE format('ALTER TABLE %s ALTER CONSTRAINT %I DEFERRABLE INITIALLY IMMEDIATE',
                           constraint_row.relation, constraint_row.conname);
          END LOOP;
        END $$
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN IF EXISTS (SELECT FROM history_bindings)
        THEN RAISE EXCEPTION 'History binding audit exists'; END IF; END $$
    """)
    change_guards(install=False)
    op.execute("""
        DO $$ DECLARE constraint_row record;
        BEGIN
          FOR constraint_row IN SELECT table_name, constraint_name
                                 FROM history_binding_constraints
          LOOP
            EXECUTE format('ALTER TABLE %I ALTER CONSTRAINT %I NOT DEFERRABLE',
                           constraint_row.table_name, constraint_row.constraint_name);
          END LOOP;
        END $$
    """)
    op.execute("DROP FUNCTION history_owner_change(text,jsonb,jsonb)")
    op.drop_table("history_binding_constraints")
    op.drop_table("history_binding_rows")
    op.drop_table("history_bindings")
    op.execute("DROP FUNCTION history_binding_insert()")
