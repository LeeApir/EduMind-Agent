"""Mark publications eligible for product auto-prepare without backfilling old courses."""

from alembic import op

revision = "0067_basic_quiz_product_prepare"
down_revision = "0066_basic_quiz_submissions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE basic_quiz_topic_manifests
        ADD COLUMN product_auto_prepare boolean NOT NULL DEFAULT false
    """)
    op.execute("""
        CREATE INDEX ix_basic_quiz_product_auto_prepare
        ON basic_quiz_topic_manifests(course_id,course_version) WHERE product_auto_prepare
    """)


def downgrade() -> None:
    op.execute("DROP INDEX ix_basic_quiz_product_auto_prepare")
    op.execute("ALTER TABLE basic_quiz_topic_manifests DROP COLUMN product_auto_prepare")
