from datetime import datetime, timezone
from enum import Enum

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class EvaluationDecision(str, Enum):
    PASSED = "PASSED"
    REVISION_REQUIRED = "REVISION_REQUIRED"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Evaluation(Base):
    __tablename__ = "evaluations"
    __table_args__ = (
        UniqueConstraint("evidence_id", name="uq_evaluations_evidence_id"),
        CheckConstraint(
            "final_decision IS NULL OR final_decision IN ('PASSED','REVISION_REQUIRED')",
            name="ck_evaluations_final_decision",
        ),
        CheckConstraint(
            "(final_decision IS NULL AND finalized_at IS NULL) OR "
            "(final_decision IS NOT NULL AND finalized_at IS NOT NULL)",
            name="ck_evaluations_final_fields",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    evidence_id: Mapped[int] = mapped_column(ForeignKey("evidence.id"), nullable=False, index=True)
    # NULL means no model result; a format check is never a model grade.
    model_result: Mapped[dict[str, object] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    final_decision: Mapped[str | None] = mapped_column(String(30), nullable=True)
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
