from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.deps.auth import get_current_user
from app.deps.db import get_db
from app.models.user import User
from app.schemas.plan_lifecycle import (
    GenerationRequest, GenerationState, PlanPreview, ProjectPlanState, StartPlanRequest,
)
from app.services import plan_lifecycle_service as service
from app.services.plan_generation_jobs import enqueue_generation, get_project_plan_state

router = APIRouter(prefix="/projects", tags=["plan-lifecycle"])


@router.get("/{project_id}/plan", response_model=ProjectPlanState)
def project_plan(
    project_id: int, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProjectPlanState:
    return get_project_plan_state(db, project_id=project_id, user_id=current_user.id)


@router.post("/{project_id}/plan-generation", response_model=GenerationState, status_code=202)
def generate_plan(
    project_id: int, payload: GenerationRequest, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> GenerationState:
    return enqueue_generation(
        db, project_id=project_id, user_id=current_user.id, payload=payload,
    )


@router.get("/{project_id}/plans/{plan_id}/preview", response_model=PlanPreview)
def preview_plan(
    project_id: int, plan_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PlanPreview:
    return service.get_preview(
        db, project_id=project_id, plan_id=plan_id, user_id=current_user.id,
    )


@router.post("/{project_id}/plans/{plan_id}/start", response_model=PlanPreview)
def start_plan(
    project_id: int, plan_id: int, payload: StartPlanRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PlanPreview:
    return service.start_learning(
        db, project_id=project_id, plan_id=plan_id, user_id=current_user.id,
    )