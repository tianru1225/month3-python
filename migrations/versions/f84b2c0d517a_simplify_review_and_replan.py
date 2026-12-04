"""Simplify review facts and replan proposals.

Revision ID: f84b2c0d517a
Revises: e73a1b9c406f
"""
from alembic import op
import sqlalchemy as sa

revision = "f84b2c0d517a"
down_revision = "e73a1b9c406f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("This migration must run on PostgreSQL")
    # 新diff不兼容旧测试提案。只清理明确列出的范围。
    op.drop_table("audit_events")
    op.execute(sa.text("DELETE FROM replan_proposals"))
    op.drop_constraint("ck_replan_proposals_decision_fields", "replan_proposals", type_="check")
    inspector = sa.inspect(bind)
    removed_users = {"created_by_user_id", "decided_by_user_id"}
    for fk in inspector.get_foreign_keys("replan_proposals"):
        if removed_users.intersection(fk["constrained_columns"]):
            op.drop_constraint(fk["name"], "replan_proposals", type_="foreignkey")
    for name in ("ix_replan_proposals_created_by_user_id", "ix_replan_proposals_decided_by_user_id"):
        op.drop_index(name, table_name="replan_proposals")
    for name in ("created_by_user_id", "proposed_content", "decided_by_user_id", "decision_note"):
        op.drop_column("replan_proposals", name)
    op.create_check_constraint(
        "ck_replan_proposals_decision_fields", "replan_proposals",
        "(status = 'PENDING' AND decided_at IS NULL) OR "
        "(status IN ('ACCEPTED','REJECTED') AND decided_at IS NOT NULL)",
    )
    for name in ("mastery_score", "mastery_level", "interval_days", "completion_fields"):
        op.drop_constraint("ck_review_items_" + name, "review_items", type_="check")
    for name in ("mastery_score", "mastery_level", "interval_days", "completed_at"):
        op.drop_column("review_items", name)
    op.create_check_constraint(
        "ck_review_items_completion_fields", "review_items",
        "status = 'PENDING' OR (status = 'COMPLETED' AND last_reviewed_at IS NOT NULL)",
    )
    op.drop_constraint("ck_mastery_records_reason", "mastery_records", type_="check")
    op.drop_column("mastery_records", "calculation")
    op.drop_column("mastery_records", "reason")


def downgrade() -> None:
    raise RuntimeError("Deleted test proposals and columns cannot be recovered by downgrade; restore the pre-migration backup with the previous code")