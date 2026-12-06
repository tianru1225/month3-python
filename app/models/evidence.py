from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint
from sqlalchemy import Index, Integer, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Evidence(Base):
    __tablename__ = "evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["task_id", "plan_id"], ["learning_tasks.id", "learning_tasks.plan_id"],
            name="fk_evidence_task_plan",
        ),
        UniqueConstraint("task_id", "attempt_number", name="uq_evidence_task_attempt"),
        CheckConstraint("attempt_number >= 1", name="ck_evidence_attempt_number"),
        CheckConstraint("length(trim(text_content)) BETWEEN 1 AND 20000", name="ck_evidence_text_content"),
        Index("ix_evidence_task_submitted", "task_id", "submitted_at", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    task_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    text_content: Mapped[str] = mapped_column(Text, nullable=False)
    submitted_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
