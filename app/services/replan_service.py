from datetime import datetime, timezone

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.replan import ReplanProposal, ReplanProposalStatus
from app.repositories import replan_repository as repo
from app.schemas.replan import PlanDiff, ReplanProposalCreate


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _require_plan(db: Session, *, project_id: int, user_id: int, plan_id: int) -> None:
    if repo.get_owned_project(db, project_id=project_id, user_id=user_id) is None:
        raise _error(404, "PROJECT_NOT_FOUND", "project not found")
    plan = repo.get_owned_started_plan(db, project_id=project_id, user_id=user_id)
    if plan is None or plan.id != plan_id:
        raise _error(409, "PLAN_NOT_STARTED", "base plan is not the locked project plan")


def _validate_dates(db: Session, *, plan_id: int, diff: PlanDiff) -> None:
    tasks = {task.id: task for task in repo.get_plan_tasks(
        db, plan_id=plan_id, task_ids=[change.task_id for change in diff.changes],
    )}
    for change in diff.changes:
        task = tasks.get(change.task_id)
        if task is None:
            raise _error(404, "REPLAN_TASK_NOT_FOUND", "task is not in the base plan")
        if task.scheduled_date != change.old_date:
            raise _error(409, "REPLAN_DATE_CHANGED", "task date no longer matches proposal")
        if task.status == "PASSED":
            raise _error(409, "REPLAN_TASK_FINISHED", "finished task cannot be rescheduled")


def create_replan_proposal(
    db: Session, *, project_id: int, user_id: int, base_plan_id: int,
    trigger_code: str, reason: str, diff: dict[str, object],
) -> ReplanProposal:
    _require_plan(db, project_id=project_id, user_id=user_id, plan_id=base_plan_id)
    try:
        payload = ReplanProposalCreate.model_validate({
            "base_plan_id": base_plan_id, "trigger_code": trigger_code, "reason": reason, "diff": diff,
        })
    except ValidationError as exc:
        raise _error(422, "REPLAN_INVALID_INPUT", "invalid reason, trigger or date changes") from exc
    _validate_dates(db, plan_id=base_plan_id, diff=payload.diff)
    try:
        proposal = repo.add_proposal(
            db, project_id=project_id, base_plan_id=base_plan_id,
            trigger_code=payload.trigger_code, reason=payload.reason, diff=payload.diff.model_dump(mode="json"),
        )
        db.commit()
        db.refresh(proposal)
        return proposal
    except IntegrityError as exc:
        db.rollback()
        raise _error(409, "REPLAN_PROPOSAL_CONFLICT", "proposal could not be created") from exc
    except Exception:
        db.rollback()
        raise


def get_replan_proposal(db: Session, *, proposal_id: int, user_id: int) -> ReplanProposal:
    proposal = repo.get_owned_proposal(db, proposal_id=proposal_id, user_id=user_id)
    if proposal is None:
        raise _error(404, "REPLAN_PROPOSAL_NOT_FOUND", "replan proposal not found")
    return proposal


def list_replan_proposals(db: Session, *, project_id: int, user_id: int) -> list[ReplanProposal]:
    if repo.get_owned_project(db, project_id=project_id, user_id=user_id) is None:
        raise _error(404, "PROJECT_NOT_FOUND", "project not found")
    return repo.list_owned_proposals(db, project_id=project_id, user_id=user_id)


def _decide(
    db: Session, *, proposal_id: int, user_id: int, status: ReplanProposalStatus,
) -> ReplanProposal:
    proposal = get_replan_proposal(db, proposal_id=proposal_id, user_id=user_id)
    if proposal.status != ReplanProposalStatus.PENDING.value:
        raise _error(409, "REPLAN_PROPOSAL_STATE_CONFLICT", "only pending proposal can be decided")
    if status == ReplanProposalStatus.ACCEPTED:
        _require_plan(db, project_id=proposal.project_id, user_id=user_id, plan_id=proposal.base_plan_id)
        _validate_dates(db, plan_id=proposal.base_plan_id, diff=PlanDiff.model_validate(proposal.diff))
    try:
        repo.set_decision(db, proposal, status=status.value, decided_at=utc_now())
        db.commit()
        db.refresh(proposal)
        return proposal
    except IntegrityError as exc:
        db.rollback()
        raise _error(409, "REPLAN_PROPOSAL_CONFLICT", "proposal decision could not be saved") from exc
    except Exception:
        db.rollback()
        raise


def accept_replan_proposal(db: Session, *, proposal_id: int, user_id: int) -> ReplanProposal:
    return _decide(db, proposal_id=proposal_id, user_id=user_id, status=ReplanProposalStatus.ACCEPTED)


def reject_replan_proposal(db: Session, *, proposal_id: int, user_id: int) -> ReplanProposal:
    return _decide(db, proposal_id=proposal_id, user_id=user_id, status=ReplanProposalStatus.REJECTED)