from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from app.deps.auth import get_current_user
from app.main import app
from app.models.evidence import Evidence
from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask, TaskPrerequisite
from app.models.replan import ReplanProposal
from app.models.user import User
from app.schemas.plan_lifecycle import GeneratedPlan
from app.services import plan_lifecycle_service as service


def generated(title="New task"):
    return GeneratedPlan(adjustment_direction="More examples", content={"source_materials": []}, tasks=[
        dict(position=1, scheduled_date="2026-12-04", title=title, objective="Learn one concept",
             instructions="Read and practice", steps=["Try an example"], estimated_minutes=15,
             deliverable="Explanation", acceptance_criteria=["Include an example"]),
        dict(position=2, scheduled_date="2026-12-05", title="Apply", objective="Apply it",
             instructions="Practice", steps=["Write"], estimated_minutes=20, deliverable="Example",
             acceptance_criteria=["Explain"], prerequisite_positions=[1]),
    ])


@pytest.fixture
def context(db_session):
    user = User(username="lifecycle-owner", password_hash="test-only")
    db_session.add(user)
    db_session.flush()
    project = LearningProject(user_id=user.id, name="Lifecycle")
    db_session.add(project)
    db_session.commit()
    initial = service.create_generated_plan(db_session, project_id=project.id,
        user_id=user.id, generated=generated("Original"))
    return dict(user_id=user.id, project_id=project.id, plan_id=initial.plan.id)


def test_replace_then_start_is_fixed_and_idempotent(db_session, context):
    before = service.get_preview(db_session, **context)
    after = service.replace_generated_plan(db_session, **context, generated=generated())
    assert after.plan.id == before.plan.id and after.plan.created_at == before.plan.created_at
    assert after.tasks[1].prerequisite_task_ids == [after.tasks[0].id]
    assert after.adjustment_direction == "More examples" and after.can_start
    assert len(db_session.scalars(select(LearningPlan)).all()) == 1
    first = service.start_learning(db_session, **context)
    second = service.start_learning(db_session, **context)
    assert first.plan.locked_at is not None and first.plan.locked_at == second.plan.locked_at
    assert not second.can_start and all(task.status == "DRAFT" for task in second.tasks)
    with pytest.raises(HTTPException) as error:
        service.replace_generated_plan(db_session, **context, generated=generated("Forbidden"))
    assert error.value.detail["code"] == "PLAN_STARTED"


@pytest.mark.parametrize("operation", ["start", "replace", "partial_insert"])
def test_failure_rolls_back(db_session, context, monkeypatch, operation):
    before = service.get_preview(db_session, **context)
    original = service.add_task

    def fail(*args, **kwargs):
        if operation == "partial_insert":
            original(*args, **kwargs)
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        if operation == "partial_insert":
            patch.setattr(service, "add_task", fail)
        else:
            patch.setattr(db_session, "commit", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            if operation == "start":
                service.start_learning(db_session, **context)
            else:
                service.replace_generated_plan(db_session, **context, generated=generated())
    assert service.get_preview(db_session, **context) == before


@pytest.mark.parametrize("kind", ["task_state", "evidence", "proposal"])
def test_used_plan_cannot_be_replaced(db_session, context, kind):
    task_id = service.get_preview(db_session, **context).tasks[0].id
    if kind == "task_state":
        db_session.get(LearningTask, task_id).status = "READY"
    elif kind == "evidence":
        db_session.add(Evidence(plan_id=context["plan_id"], task_id=task_id, attempt_number=1,
            text_content="Keep me", submitted_by_user_id=context["user_id"]))
    else:
        db_session.add(ReplanProposal(project_id=context["project_id"], base_plan_id=context["plan_id"],
            trigger_code="FIXTURE", reason="Preserve", diff={"changes": []}))
    db_session.commit()
    before = service.get_preview(db_session, **context)
    with pytest.raises(HTTPException) as error:
        service.replace_generated_plan(db_session, **context, generated=generated())
    assert error.value.detail["code"] == "PLAN_HAS_HISTORY"
    assert service.get_preview(db_session, **context) == before


@pytest.mark.parametrize("boundary", ["outsider", "wrong_project", "deleted"])
def test_ownership_guards(db_session, context, boundary):
    changed = dict(context)
    if boundary == "outsider":
        other = User(username="outsider", password_hash="test-only")
        db_session.add(other)
        db_session.commit()
        changed["user_id"] = other.id
    elif boundary == "wrong_project":
        changed["project_id"] = 999999
    else:
        db_session.get(LearningProject, context["project_id"]).deleted_at = datetime.now(timezone.utc)
        db_session.commit()
    for operation in (
        lambda: service.get_preview(db_session, **changed),
        lambda: service.start_learning(db_session, **changed),
        lambda: service.replace_generated_plan(db_session, **changed, generated=generated()),
    ):
        with pytest.raises(HTTPException) as error:
            operation()
        assert error.value.status_code == 404
        db_session.rollback()


def test_removing_old_edges_and_empty_plan_guard(db_session, context):
    value = generated().model_dump()
    value["tasks"] = value["tasks"][:1]
    service.replace_generated_plan(db_session, **context, generated=GeneratedPlan.model_validate(value))
    assert db_session.scalars(select(TaskPrerequisite)).all() == []
    for task in db_session.scalars(select(LearningTask)):
        db_session.delete(task)
    db_session.commit()
    assert not service.get_preview(db_session, **context).can_start
    with pytest.raises(HTTPException) as error:
        service.start_learning(db_session, **context)
    assert error.value.detail["code"] == "PLAN_EMPTY"


@pytest.mark.parametrize("kind", ["empty", "duplicate", "cycle", "unknown", "date", "extra"])
def test_invalid_generated_graph(kind):
    value = generated().model_dump()
    if kind == "empty":
        value["tasks"] = []
    elif kind == "duplicate":
        value["tasks"][1]["position"] = 1
    elif kind == "cycle":
        value["tasks"][0]["prerequisite_positions"] = [2]
    elif kind == "unknown":
        value["tasks"][1]["prerequisite_positions"] = [99]
    elif kind == "date":
        value["tasks"][1]["scheduled_date"] = "2026-12-03"
    else:
        value["tasks"][0]["status"] = "PASSED"
    with pytest.raises(ValidationError):
        GeneratedPlan.model_validate(value)


def test_http_preview_and_start(client, db_session, context):
    root = f"/projects/{context['project_id']}/plans/{context['plan_id']}"
    assert client.get(root + "/preview").status_code == 401
    assert client.post(root + "/start", json={}).status_code == 401
    owner = db_session.get(User, context["user_id"])
    app.dependency_overrides[get_current_user] = lambda: owner
    try:
        assert client.get(root + "/preview").status_code == 200
        assert client.post(root + "/start", json={"plan_version_id": 1}).status_code == 422
        assert client.get(f"/projects/999999/plans/{context['plan_id']}/preview").status_code == 404
        first = client.post(root + "/start", json={})
        assert first.status_code == 200 and first.json()["plan"]["locked_at"]
        assert client.post(root + "/start", json={}).json() == first.json()
        db_session.get(LearningProject, context["project_id"]).deleted_at = datetime.now(timezone.utc)
        db_session.commit()
        assert client.get(root + "/preview").status_code == 404
        assert client.post(root + "/start", json={}).status_code == 404
    finally:
        app.dependency_overrides.pop(get_current_user, None)
