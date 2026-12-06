from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.evidence import Evidence
from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask
from app.models.user import User
from app.schemas.evidence import EvidenceCreate
from app.services import evidence_service as service


@pytest.fixture
def answer_context(db_session):
    owner = User(username="answer-owner", password_hash="test-only")
    other = User(username="answer-other", password_hash="test-only")
    db_session.add_all([owner, other])
    db_session.flush()
    project = LearningProject(user_id=owner.id, name="Answers")
    db_session.add(project)
    db_session.flush()
    plan = LearningPlan(project_id=project.id, content={}, locked_at=datetime.now(timezone.utc))
    db_session.add(plan)
    db_session.flush()
    task = LearningTask(plan_id=plan.id, position=1, title="Explain", objective="Explain a variable",
        instructions="Write", steps=["Write"], estimated_minutes=10, deliverable="Answer",
        acceptance_criteria=["Explain"], status="IN_PROGRESS")
    db_session.add(task)
    db_session.commit()
    return owner, other, project, plan, task


def submit(db, context, **overrides):
    owner, _, _, plan, task = context
    args = dict(plan_id=plan.id, task_id=task.id, user_id=owner.id, payload=EvidenceCreate(text_content=" Code and output "))
    args.update(overrides)
    return service.submit_evidence(db, **args)


@pytest.mark.parametrize("payload", [{}, {"text_content": " "}, {"text_content": "a" * 20001},
    {"text_content": "x", "evidence_type": "TEXT_ANSWER"}, {"text_content": "x", "source_kind": "USER"},
    {"test_report": {"exit_code": 0}}])
def test_invalid_or_retired_input(payload):
    with pytest.raises(ValidationError):
        EvidenceCreate.model_validate(payload)


def test_text_submission_and_new_attempt(db_session, answer_context):
    result = submit(db_session, answer_context)
    assert result.text_content == "Code and output" and result.attempt_number == 1
    task = answer_context[4]
    assert task.status == "SUBMITTED"
    with pytest.raises(HTTPException) as error:
        submit(db_session, answer_context)
    assert error.value.status_code == 409
    # Fixture for the existing revision transition, not a public state bypass.
    task.status = "REVISION_REQUIRED"
    db_session.commit()
    from app.models.learning_task import TaskStatus
    from app.services.learning_task_service import transition_task_status
    transition_task_status(db_session, plan_id=task.plan_id, task_id=task.id,
        user_id=answer_context[0].id, target_status=TaskStatus.IN_PROGRESS)
    revised = submit(db_session, answer_context, payload=EvidenceCreate(text_content="Revised"))
    assert revised.attempt_number == 2 and result.text_content == "Code and output"
    assert len(service.list_task_evidence(db_session, plan_id=task.plan_id, task_id=task.id,
        user_id=answer_context[0].id)) == 2


@pytest.mark.parametrize("case,code", [("other", 404), ("deleted", 404), ("unlocked", 409), ("ready", 409), ("missing", 404)])
def test_submission_guards(db_session, answer_context, case, code):
    _, other, project, plan, task = answer_context
    args = {}
    if case == "other":
        args["user_id"] = other.id
    elif case == "deleted":
        project.deleted_at = datetime.now(timezone.utc)
    elif case == "unlocked":
        plan.locked_at = None
    elif case == "ready":
        task.status = "READY"
    else:
        args["task_id"] = 999999
    db_session.commit()
    with pytest.raises(HTTPException) as error:
        submit(db_session, answer_context, **args)
    assert error.value.status_code == code
    assert db_session.scalar(select(Evidence)) is None


def test_submission_rollback(db_session, answer_context, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("transition failed")
    monkeypatch.setattr(service, "transition_task_status", fail)
    with pytest.raises(RuntimeError):
        submit(db_session, answer_context)
    assert db_session.scalar(select(Evidence)) is None
    assert answer_context[4].status == "IN_PROGRESS"


def test_text_and_attempt_constraints(db_session, answer_context):
    answer = submit(db_session, answer_context)
    for field, value in [("text_content", " "), ("text_content", None), ("attempt_number", 0)]:
        setattr(answer, field, value)
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()
