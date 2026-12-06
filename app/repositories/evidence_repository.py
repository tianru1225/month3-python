from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.evidence import Evidence


def next_attempt_number(db: Session, *, task_id: int) -> int:
    current = db.scalar(select(func.max(Evidence.attempt_number)).where(Evidence.task_id == task_id))
    return int(current or 0) + 1


def add_evidence(
    db: Session, *, plan_id: int, task_id: int, attempt_number: int,
    text_content: str, submitted_by_user_id: int,
) -> Evidence:
    evidence = Evidence(
        plan_id=plan_id, task_id=task_id, attempt_number=attempt_number,
        text_content=text_content, submitted_by_user_id=submitted_by_user_id,
    )
    db.add(evidence)
    db.flush()
    return evidence


def list_task_evidence(db: Session, *, task_id: int) -> list[Evidence]:
    return list(db.scalars(select(Evidence).where(Evidence.task_id == task_id)
        .order_by(Evidence.attempt_number, Evidence.id)).all())
