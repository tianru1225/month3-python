from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask
from app.models.replan import ReplanProposal


def get_owned_project(db: Session, *, project_id: int, user_id: int) -> LearningProject | None:
    return db.scalar(select(LearningProject).where(
        LearningProject.id == project_id, LearningProject.user_id == user_id, LearningProject.deleted_at.is_(None),
    ))


def get_owned_started_plan(db: Session, *, project_id: int, user_id: int) -> LearningPlan | None:
    return db.scalar(select(LearningPlan)
        .join(LearningProject, LearningProject.id == LearningPlan.project_id)
        .where(LearningProject.id == project_id, LearningProject.user_id == user_id,
               LearningProject.deleted_at.is_(None), LearningPlan.locked_at.is_not(None)))


def get_plan_tasks(db: Session, *, plan_id: int, task_ids: list[int]) -> list[LearningTask]:
    return list(db.scalars(select(LearningTask).where(
        LearningTask.plan_id == plan_id, LearningTask.id.in_(task_ids),
    )).all())


def get_owned_proposal(db: Session, *, proposal_id: int, user_id: int) -> ReplanProposal | None:
    return db.scalar(select(ReplanProposal)
        .join(LearningProject, LearningProject.id == ReplanProposal.project_id)
        .where(ReplanProposal.id == proposal_id, LearningProject.user_id == user_id, LearningProject.deleted_at.is_(None)))


def list_owned_proposals(db: Session, *, project_id: int, user_id: int) -> list[ReplanProposal]:
    return list(db.scalars(select(ReplanProposal)
        .join(LearningProject, LearningProject.id == ReplanProposal.project_id)
        .where(ReplanProposal.project_id == project_id, LearningProject.user_id == user_id, LearningProject.deleted_at.is_(None))
        .order_by(ReplanProposal.created_at.asc(), ReplanProposal.id.asc())).all())


def add_proposal(
    db: Session, *, project_id: int, base_plan_id: int,
    trigger_code: str, reason: str, diff: dict[str, object],
) -> ReplanProposal:
    proposal = ReplanProposal(
        project_id=project_id, base_plan_id=base_plan_id,
        trigger_code=trigger_code, reason=reason, diff=diff,
    )
    db.add(proposal)
    db.flush()
    return proposal


def set_decision(
    db: Session, proposal: ReplanProposal, *, status: str, decided_at: datetime,
) -> ReplanProposal:
    proposal.status = status
    proposal.decided_at = decided_at
    db.flush()
    return proposal