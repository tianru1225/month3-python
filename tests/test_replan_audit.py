from datetime import date, datetime, timezone

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask
from app.models.replan import ReplanProposal
from app.models.user import User
from app.schemas.replan import PlanDiff, ReplanProposalResponse
from app.services import replan_service as service


NOW = datetime(2026, 12, 3, 8, tzinfo=timezone.utc)


@pytest.fixture
def context(db_session):
    db = db_session
    owner = User(username="proposal-owner", password_hash="test-only")
    outsider = User(username="proposal-outsider", password_hash="test-only")
    db.add_all([owner, outsider])
    db.flush()
    project = LearningProject(user_id=owner.id, name="Replan")
    other = LearningProject(user_id=outsider.id, name="Other project")
    db.add_all([project, other])
    db.flush()
    plan = LearningPlan(project_id=project.id, content={}, locked_at=NOW)
    other_plan = LearningPlan(project_id=other.id, content={}, locked_at=NOW)
    db.add_all([plan, other_plan])
    db.flush()
    tasks = [LearningTask(
        plan_id=p.id, position=1, scheduled_date=date(2026, 12, 3), title="Task",
        objective="Learn", instructions="Read", steps=["Read"], estimated_minutes=15,
        deliverable="Answer", acceptance_criteria=["Explain"], status="READY",
    ) for p in (plan, other_plan)]
    db.add_all(tasks)
    db.commit()
    return owner, outsider, project, plan, tasks[0], tasks[1]


def changes(task):
    return {"changes": [{"task_id": task.id, "old_date": "2026-12-03", "new_date": "2026-12-04"}]}


def create(db, context, **overrides):
    owner, _, project, plan, task, _ = context
    args = dict(project_id=project.id, user_id=owner.id, base_plan_id=plan.id,
                trigger_code="USER_REQUEST", reason="Move one day", diff=changes(task))
    args.update(overrides)
    return service.create_replan_proposal(db, **args)


@pytest.mark.parametrize("diff", [
    {"changes": []}, {"added": [{"title": "new task"}]},
    {"changes": [{"task_id": 1, "old_date": "2026-12-03", "new_date": "2026-12-03"}]},
    {"changes": [{"task_id": 1, "old_date": None, "new_date": "2026-02-30"}]},
    {"changes": [{"task_id": 1, "old_date": None, "new_date": "2026-12-04", "title": "Changed"}]},
    {"changes": [{"task_id": 1, "old_date": None, "new_date": "2026-12-04"}] * 2},
])
def test_invalid_diff(diff):
    with pytest.raises(ValidationError):
        PlanDiff.model_validate(diff)


@pytest.mark.parametrize("accept", [True, False])
def test_decision_is_readable_and_does_not_apply_schedule(db_session, context, accept):
    proposal = create(db_session, context)
    assert proposal.status == "PENDING" and proposal.decided_at is None
    before = context[4].scheduled_date
    decide = service.accept_replan_proposal if accept else service.reject_replan_proposal
    result = decide(db_session, proposal_id=proposal.id, user_id=context[0].id)
    assert result.status == ("ACCEPTED" if accept else "REJECTED") and result.decided_at is not None
    assert ReplanProposalResponse.model_validate(result).diff.changes[0].task_id == context[4].id
    db_session.refresh(context[4])
    assert context[4].scheduled_date == before
    assert service.list_replan_proposals(db_session, project_id=context[2].id, user_id=context[0].id) == [result]
    with pytest.raises(HTTPException) as error:
        decide(db_session, proposal_id=proposal.id, user_id=context[0].id)
    assert error.value.status_code == 409


@pytest.mark.parametrize("case,code", [
    ("outsider", "PROJECT_NOT_FOUND"), ("deleted", "PROJECT_NOT_FOUND"),
    ("unstarted", "PLAN_NOT_STARTED"), ("wrong_plan", "PLAN_NOT_STARTED"),
    ("foreign_task", "REPLAN_TASK_NOT_FOUND"), ("stale_date", "REPLAN_DATE_CHANGED"),
    ("finished", "REPLAN_TASK_FINISHED"), ("invalid", "REPLAN_INVALID_INPUT"),
])
def test_create_guards(db_session, context, case, code):
    _, outsider, project, plan, task, other_task = context
    args = {}
    if case == "outsider":
        args["user_id"] = outsider.id
    elif case == "deleted":
        project.deleted_at = NOW
    elif case == "unstarted":
        plan.locked_at = None
    elif case == "wrong_plan":
        args["base_plan_id"] = other_task.plan_id
    elif case == "foreign_task":
        args["diff"] = changes(other_task)
    elif case == "stale_date":
        task.scheduled_date = date(2026, 12, 2)
    elif case == "finished":
        task.status, task.completed_at = "PASSED", NOW
    else:
        args["reason"] = " "
    db_session.commit()
    with pytest.raises(HTTPException) as error:
        create(db_session, context, **args)
    assert error.value.detail["code"] == code
    assert db_session.scalar(select(ReplanProposal)) is None


def test_read_decide_ownership_and_accept_rechecks_date(db_session, context):
    proposal = create(db_session, context)
    owner, outsider, project, _, task, _ = context
    for operation in (service.get_replan_proposal, service.accept_replan_proposal, service.reject_replan_proposal):
        with pytest.raises(HTTPException) as error:
            operation(db_session, proposal_id=proposal.id, user_id=outsider.id)
        assert error.value.status_code == 404
    with pytest.raises(HTTPException) as error:
        service.list_replan_proposals(db_session, project_id=project.id, user_id=outsider.id)
    assert error.value.status_code == 404
    task.scheduled_date = date(2026, 12, 5)
    db_session.commit()
    with pytest.raises(HTTPException) as error:
        service.accept_replan_proposal(db_session, proposal_id=proposal.id, user_id=owner.id)
    assert error.value.detail["code"] == "REPLAN_DATE_CHANGED"
    assert proposal.status == "PENDING"
    assert service.reject_replan_proposal(db_session, proposal_id=proposal.id, user_id=owner.id).status == "REJECTED"


def test_creation_and_decision_rollback(db_session, context, monkeypatch):
    def fail():
        raise RuntimeError("commit failed")

    with monkeypatch.context() as patch:
        patch.setattr(db_session, "commit", fail)
        with pytest.raises(RuntimeError, match="commit failed"):
            create(db_session, context)
    assert db_session.scalar(select(ReplanProposal)) is None
    proposal = create(db_session, context)
    with monkeypatch.context() as patch:
        patch.setattr(db_session, "commit", fail)
        with pytest.raises(RuntimeError, match="commit failed"):
            service.accept_replan_proposal(db_session, proposal_id=proposal.id, user_id=context[0].id)
    db_session.refresh(proposal)
    assert proposal.status == "PENDING" and proposal.decided_at is None


def test_decision_database_constraint(db_session, context):
    proposal = create(db_session, context)
    proposal.status = "ACCEPTED"
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
    proposal.decided_at = NOW
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()