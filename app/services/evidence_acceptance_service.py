from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.learning_task import TaskStatus
from app.repositories.evaluation_repository import get_latest_evidence_for_task
from app.schemas.evaluation import EvaluationResponse
from app.schemas.evidence import EvidenceResponse
from app.schemas.evidence_acceptance import EvidenceAcceptanceResponse
from app.services.evaluation_service import evaluate_text_format
from app.services.evidence_service import _get_owned_task_or_raise


def evaluate_latest_evidence(
    db: Session, *, plan_id: int, task_id: int, user_id: int,
) -> EvidenceAcceptanceResponse:
    _, task = _get_owned_task_or_raise(db, plan_id=plan_id, task_id=task_id, user_id=user_id)
    evidence = get_latest_evidence_for_task(db, task_id=task.id)
    if evidence is None:
        raise HTTPException(status_code=409, detail={"code": "EVIDENCE_NOT_FOUND", "message": "task has no evidence"})
    evaluation = evaluate_text_format(db, evidence_id=evidence.id, user_id=user_id)
    return EvidenceAcceptanceResponse(
        evidence=EvidenceResponse.model_validate(evidence),
        evaluation=EvaluationResponse.model_validate(evaluation), task_status=TaskStatus(task.status),
    )
