from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.evidence import Evidence
from app.models.learning_plan import LearningPlan
from app.models.learning_task import LearningTask, TaskStatus
from app.repositories import evidence_repository as repo
from app.repositories.learning_plan_repository import get_owned_plan
from app.repositories.learning_task_repository import get_task
from app.schemas.evidence import EvidenceCreate
from app.services.learning_task_service import transition_task_status


def _error(code: str, message: str, status_code: int) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _get_owned_task_or_raise(
    db: Session, *, plan_id: int, task_id: int, user_id: int,
) -> tuple[LearningPlan, LearningTask]:
    plan = get_owned_plan(db, plan_id=plan_id, user_id=user_id)
    if plan is None:
        raise _error("PLAN_NOT_FOUND", "plan not found", 404)
    task = get_task(db, plan_id=plan_id, task_id=task_id)
    if task is None:
        raise _error("LEARNING_TASK_NOT_FOUND", "learning task not found in this plan", 404)
    return plan, task


def submit_evidence(
    db: Session, *, plan_id: int, task_id: int, user_id: int, payload: EvidenceCreate,
    commit: bool = True,
) -> Evidence:
    plan, task = _get_owned_task_or_raise(db, plan_id=plan_id, task_id=task_id, user_id=user_id)
    if plan.locked_at is None:
        raise _error("PLAN_NOT_STARTED", "evidence requires the started plan", 409)
    if task.status != TaskStatus.IN_PROGRESS.value:
        raise _error("TASK_NOT_ACCEPTING_EVIDENCE", "task must be in progress", 409)
    data = EvidenceCreate.model_validate(payload.model_dump())
    try:
        evidence = repo.add_evidence(
            db, plan_id=plan_id, task_id=task.id,
            attempt_number=repo.next_attempt_number(db, task_id=task.id),
            text_content=data.text_content, submitted_by_user_id=user_id,
        )
        transition_task_status(
            db, plan_id=plan_id, task_id=task.id, user_id=user_id,
            target_status=TaskStatus.SUBMITTED, commit=False,
        )
        if commit:
            db.commit()
            db.refresh(evidence)
        return evidence
    except IntegrityError as exc:
        db.rollback()
        raise _error("EVIDENCE_ATTEMPT_CONFLICT", "evidence attempt could not be saved", 409) from exc
    except Exception:
        db.rollback()
        raise


def list_task_evidence(db: Session, *, plan_id: int, task_id: int, user_id: int) -> list[Evidence]:
    _, task = _get_owned_task_or_raise(db, plan_id=plan_id, task_id=task_id, user_id=user_id)
    return repo.list_task_evidence(db, task_id=task.id)
