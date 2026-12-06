from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.evaluation import Evaluation, EvaluationDecision
from app.models.learning_task import TaskStatus
from app.repositories import evaluation_repository as repo
from app.services.learning_task_service import transition_task_status


def _error(code: str, message: str, status_code: int) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def evaluate_text_format(db: Session, *, evidence_id: int, user_id: int) -> Evaluation:
    """Transitional non-empty-text check only. No model call or knowledge assessment."""
    context = repo.get_owned_evidence_context(db, evidence_id=evidence_id, user_id=user_id)
    if context is None:
        raise _error("EVIDENCE_NOT_FOUND", "evidence not found", 404)
    evidence, task, plan = context
    existing = repo.get_by_evidence_id(db, evidence_id=evidence.id)
    # Saved success is read-only, including after later attempts.
    if existing is not None and existing.final_decision is not None:
        return existing
    if plan.locked_at is None:
        raise _error("PLAN_NOT_STARTED", "evaluation requires the started plan", 409)
    if task.status != TaskStatus.SUBMITTED.value:
        raise _error("EVIDENCE_NOT_SUBMITTED", "task must be submitted before evaluation", 409)
    latest = repo.get_latest_evidence_for_task(db, task_id=task.id)
    if latest is None or latest.id != evidence.id:
        raise _error("EVIDENCE_NOT_LATEST", "only the latest attempt can be evaluated", 409)
    if existing is not None:
        raise _error("EVALUATION_PENDING", "unfinished evaluation requires its own recovery process", 409)
    if not evidence.text_content.strip():
        raise _error("EVIDENCE_TEXT_EMPTY", "answer text must not be empty", 422)
    try:
        evaluation = repo.add_final_evaluation(
            db, evidence_id=evidence.id, decision=EvaluationDecision.PASSED.value,
            finalized_at=datetime.now(timezone.utc),
        )
        transition_task_status(
            db, plan_id=task.plan_id, task_id=task.id, user_id=user_id,
            target_status=TaskStatus.PASSED, commit=False,
        )
        db.commit()
        db.refresh(evaluation)
        return evaluation
    except Exception:
        db.rollback()
        raise


def get_evaluation(db: Session, *, evaluation_id: int, user_id: int) -> Evaluation:
    evaluation = repo.get_by_id(db, evaluation_id=evaluation_id)
    if evaluation is None or repo.get_owned_evidence_context(
        db, evidence_id=evaluation.evidence_id, user_id=user_id,
    ) is None:
        raise _error("EVALUATION_NOT_FOUND", "evaluation not found", 404)
    return evaluation
