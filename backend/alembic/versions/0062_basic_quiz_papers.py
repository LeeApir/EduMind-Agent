"""Persist private candidates, diagnostic receipts and atomically published quiz papers."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0062_basic_quiz_papers"
down_revision = "0061_basic_quiz_topics"
branch_labels = None
depends_on = None


def topic_scope() -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["course_id", "course_version"],
        ["basic_quiz_topic_manifests.course_id", "basic_quiz_topic_manifests.course_version"],
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.create_table(
        "basic_quiz_candidates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("course_version", sa.String(64), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("questions", JSONB(), nullable=False),
        topic_scope(),
        sa.UniqueConstraint(
            "course_id", "course_version", "digest", name="uq_quiz_candidate_digest"
        ),
        sa.UniqueConstraint("course_id", "course_version", "id", name="uq_quiz_candidate_scope"),
        sa.CheckConstraint("jsonb_typeof(questions) = 'object'", name="ck_quiz_candidate_object"),
    )
    op.create_table(
        "basic_quiz_papers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("course_version", sa.String(64), nullable=False),
        sa.Column("candidate_id", sa.Uuid(), nullable=False),
        sa.Column("review_policy", sa.String(64), nullable=False),
        sa.Column("questions", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["course_id", "course_version", "candidate_id"],
            [
                "basic_quiz_candidates.course_id",
                "basic_quiz_candidates.course_version",
                "basic_quiz_candidates.id",
            ],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("course_id", "course_version", name="uq_quiz_paper_scope"),
        sa.CheckConstraint("jsonb_typeof(questions) = 'array'", name="ck_quiz_paper_array"),
    )
    op.create_table(
        "basic_quiz_scoring_keys",
        sa.Column(
            "paper_id",
            sa.Uuid(),
            sa.ForeignKey("basic_quiz_papers.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("rule_version", sa.String(64), nullable=False),
        sa.Column("items", JSONB(), nullable=False),
        sa.CheckConstraint("jsonb_typeof(items) = 'array'", name="ck_quiz_key_array"),
    )
    op.create_table(
        "basic_quiz_build_failures",
        sa.Column("attempt_id", sa.Uuid(), primary_key=True),
        sa.Column("stage", sa.String(10), primary_key=True),
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("course_version", sa.String(64), nullable=False),
        sa.Column("reason", sa.String(80), nullable=False),
        sa.Column("question_number", sa.Integer()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        topic_scope(),
        sa.CheckConstraint("stage IN ('questions','review')", name="ck_quiz_failure_stage"),
    )
    op.create_index(
        "ix_quiz_failure_scope", "basic_quiz_build_failures", ["course_id", "course_version"]
    )


def downgrade() -> None:
    op.drop_table("basic_quiz_build_failures")
    op.drop_table("basic_quiz_scoring_keys")
    op.drop_table("basic_quiz_papers")
    op.drop_table("basic_quiz_candidates")
