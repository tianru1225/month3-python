"""Unify answer text and remove retired evaluation and metadata fields."""
from alembic import op
import sqlalchemy as sa

revision = "a95c3d1e628b"
down_revision = "f84b2c0d517a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("This migration requires PostgreSQL")
    # The user has explicitly classified existing learning results as disposable test data.
    # Keep tasks and plans; reset only tasks that have answers or terminal/submitted test state.
    op.execute(sa.text("""
        UPDATE learning_tasks SET status = 'IN_PROGRESS', completed_at = NULL
        WHERE id IN (SELECT task_id FROM evidence)
           OR status IN ('SUBMITTED', 'PASSED', 'REVISION_REQUIRED')
    """))
    for table in ("review_items", "mastery_records", "evaluations", "evidence"):
        op.execute(sa.text("DELETE FROM " + table))
    for name in (
        "ck_evidence_type", "ck_evidence_source_kind", "ck_evidence_payload",
        "ck_evidence_source_ref", "ck_evidence_text_content",
    ):
        op.drop_constraint(name, "evidence", type_="check")
    for name in ("evidence_type", "test_report", "source_kind", "source_ref"):
        op.drop_column("evidence", name)
    op.alter_column("evidence", "text_content", existing_type=sa.Text(), nullable=False)
    op.create_check_constraint("ck_evidence_text_content", "evidence", "length(trim(text_content)) BETWEEN 1 AND 20000")
    for name in (
        "ck_evaluations_rule_status", "ck_evaluations_human_decision",
        "ck_evaluations_human_fields", "ck_evaluations_final_fields",
        "ck_evaluations_final_matches_human",
    ):
        op.drop_constraint(name, "evaluations", type_="check")
    user_columns = {"confirmed_by_user_id", "finalized_by_user_id"}
    for fk in sa.inspect(bind).get_foreign_keys("evaluations"):
        if user_columns.intersection(fk["constrained_columns"]):
            op.drop_constraint(fk["name"], "evaluations", type_="foreignkey")
    for name in sorted(user_columns):
        op.drop_index("ix_evaluations_" + name, table_name="evaluations")
    for name in ("human_decision", "human_note", "confirmed_by_user_id", "confirmed_at",
                 "finalized_by_user_id", "rule_status", "rule_result"):
        op.drop_column("evaluations", name)
    op.alter_column("evaluations", "model_suggestion", new_column_name="model_result", existing_type=sa.JSON())
    op.create_check_constraint("ck_evaluations_final_fields", "evaluations",
        "(final_decision IS NULL AND finalized_at IS NULL) OR "
        "(final_decision IS NOT NULL AND finalized_at IS NOT NULL)")
    for table, column in (("learning_projects", "updated_at"), ("materials", "description"),
                          ("knowledge_nodes", "updated_at"), ("conversations", "title")):
        op.drop_column(table, column)


def downgrade() -> None:
    raise RuntimeError("Deleted test results cannot be reconstructed; restore the pre-migration backup and matching code")
