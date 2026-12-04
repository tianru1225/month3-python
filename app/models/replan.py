from datetime import datetime, timezone
from enum import Enum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ReplanProposalStatus(str, Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ReplanProposal(Base):
    __tablename__ = "replan_proposals"
    __table_args__ = (
        CheckConstraint("status IN ('PENDING','ACCEPTED','REJECTED')", name="ck_replan_proposals_status"),
        CheckConstraint("length(trim(trigger_code)) BETWEEN 1 AND 80", name="ck_replan_proposals_trigger_code"),
        CheckConstraint("length(trim(reason)) BETWEEN 1 AND 5000", name="ck_replan_proposals_reason"),
        CheckConstraint(
            "(status = 'PENDING' AND decided_at IS NULL) OR "
            "(status IN ('ACCEPTED','REJECTED') AND decided_at IS NOT NULL)",
            name="ck_replan_proposals_decision_fields",
        ),
        Index("ix_replan_proposals_project_status_created", "project_id", "status", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("learning_projects.id"), nullable=False, index=True)
    base_plan_id: Mapped[int] = mapped_column(ForeignKey("learning_plans.id"), nullable=False, index=True)
    trigger_code: Mapped[str] = mapped_column(String(80), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    diff: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default=ReplanProposalStatus.PENDING.value, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)