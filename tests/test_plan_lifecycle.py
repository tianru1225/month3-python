from datetime import date, datetime, timezone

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


def generated(title="New task", direction="More examples"):
    return GeneratedPlan(
        adjustment_direction=direction, content={"source_materials": []},
        tasks=[{
            "position": 1, "scheduled_date": "2026-11-22", "title": title,
            "objective": "Learn one concept", "instructions": "Read and practice",
            "steps": ["Try one example"], "estimated_minutes": 15,
            "deliverable": "A short explanation", "acceptance_criteria": ["Include one example"],
        }, {
            "position": 2, "scheduled_date": "2026-11-23", "title": "Apply the concept",
            "objective": "Apply it", "instructions": "Practice", "steps": ["Write an example"],
            "estimated_minutes": 20, "deliverable": "An example",
            "acceptance_criteria": ["Explain the result"], "prerequisite_positions": [1],
        }],
    )


@pytest.fixture
def context(db_session):
    user = User(username="lifecycle-owner", password_hash="test-placeholder")
    db_session.add(user)
    db_session.flush()
    project = LearningProject(user_id=user.id, name="Lifecycle check")
    db_session.add(project)
    db_session.commit()
    initial = service.create_generated_plan(
        db_session, project_id=project.id, user_id=user.id, generated=generated("Original"),
    )
    return dict(user_id=user.id, project_id=project.id, plan_id=initial.plan.id)


def test_preview_and_sequential_replacement(db_session, context):
    before = service.get_preview(db_session, **context)
    assert before.plan.locked_at is None and before.can_start
    after = service.replace_generated_plan(db_session, **context, generated=generated())
    assert after.plan.id == before.plan.id
    assert after.plan.created_at == before.plan.created_at
    assert after.plan.locked_at is None
    assert [item.title for item in after.tasks] == ["New task", "Apply the concept"]
    assert after.tasks[1].prerequisite_task_ids == [after.tasks[0].id]
    assert after.adjustment_direction == "More examples"
    assert after.plan.provider_name is None and after.plan.model_name is None
    assert service.get_preview(db_session, **context) == after
    assert len(list(db_session.scalars(select(LearningPlan)))) == 1


def test_start_is_idempotent_and_blocks_replace(db_session, context):
    first = service.start_learning(db_session, **context)
    second = service.start_learning(db_session, **context)
    assert first.plan.locked_at is not None
    assert first.plan.locked_at == second.plan.locked_at
    assert second.can_start is False
    assert all(task.status == "DRAFT" for task in second.tasks)
    with pytest.raises(HTTPException) as error:
        service.replace_generated_plan(db_session, **context, generated=generated())
    assert error.value.detail["code"] == "PLAN_STARTED"
    assert service.get_preview(db_session, **context).tasks[0].title == "Original"


@pytest.mark.parametrize("operation", ["start", "replace"])
def test_commit_failure_keeps_old_content(db_session, context, monkeypatch, operation):
    before = service.get_preview(db_session, **context)

    def fail_commit():
        raise RuntimeError("simulated commit failure")

    with monkeypatch.context() as patch:
        patch.setattr(db_session, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="simulated commit failure"):
            if operation == "start":
                service.start_learning(db_session, **context)
            else:
                service.replace_generated_plan(db_session, **context, generated=generated())
    db_session.expire_all()
    assert service.get_preview(db_session, **context) == before


def test_failure_after_deleting_old_tasks_rolls_back(db_session, context, monkeypatch):
    before = service.get_preview(db_session, **context)
    original_add = service.add_task

    def fail_after_insert(*args, **kwargs):
        original_add(*args, **kwargs)
        raise RuntimeError("interrupted result save")

    with monkeypatch.context() as patch:
        patch.setattr(service, "add_task", fail_after_insert)
        with pytest.raises(RuntimeError, match="interrupted result save"):
            service.replace_generated_plan(db_session, **context, generated=generated())
    assert service.get_preview(db_session, **context) == before


@pytest.mark.parametrize("kind", ["task_state", "evidence", "proposal"])
def test_unlocked_but_used_plan_is_not_overwritten(db_session, context, kind):
    task_id = service.get_preview(db_session, **context).tasks[0].id
    if kind == "task_state":
        db_session.get(LearningTask, task_id).status = "READY"
    elif kind == "evidence":
        db_session.add(Evidence(
            plan_id=context["plan_id"], task_id=task_id, attempt_number=1,
            evidence_type="TEXT_ANSWER", source_kind="USER", text_content="Keep me",
            submitted_by_user_id=context["user_id"],
        ))
    else:
        db_session.add(ReplanProposal(
            project_id=context["project_id"], base_plan_id=context["plan_id"],
            created_by_user_id=context["user_id"], trigger_code="FIXTURE",
            reason="Preserve this record", proposed_content={}, diff={},
        ))
    db_session.commit()
    before = service.get_preview(db_session, **context)
    with pytest.raises(HTTPException) as error:
        service.replace_generated_plan(db_session, **context, generated=generated())
    assert error.value.detail["code"] == "PLAN_HAS_HISTORY"
    assert service.get_preview(db_session, **context) == before


@pytest.mark.parametrize("boundary", ["outsider", "wrong_project", "deleted"])
def test_service_ownership_guards_every_operation(db_session, context, boundary):
    changed = dict(context)
    if boundary == "outsider":
        other = User(username="service-outsider", password_hash="placeholder")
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
    assert db_session.get(LearningPlan, context["plan_id"]).locked_at is None


def test_empty_plan_cannot_start(db_session, context):
    for edge in list(db_session.scalars(select(TaskPrerequisite))):
        db_session.delete(edge)
    db_session.flush()
    for task in list(db_session.scalars(select(LearningTask))):
        db_session.delete(task)
    db_session.commit()
    assert service.get_preview(db_session, **context).can_start is False
    with pytest.raises(HTTPException) as error:
        service.start_learning(db_session, **context)
    assert error.value.detail["code"] == "PLAN_EMPTY"


@pytest.mark.parametrize("kind", ["empty", "duplicate", "cycle", "unknown", "date", "extra"])
def test_generated_result_rejects_incomplete_or_invalid_graph(kind):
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
        value["tasks"][1]["scheduled_date"] = date(2026, 11, 21)
    else:
        value["tasks"][0]["status"] = "PASSED"
    with pytest.raises(ValidationError):
        GeneratedPlan.model_validate(value)


def test_http_contract_owner_deleted_and_anonymous(client, db_session, context):
    owner = db_session.get(User, context["user_id"])
    root = f"/projects/{context['project_id']}/plans/{context['plan_id']}"
    assert client.get(root + "/preview").status_code == 401
    assert client.post(root + "/start", json={}).status_code == 401
    app.dependency_overrides[get_current_user] = lambda: owner
    try:
        assert client.get(root + "/preview").status_code == 200
        assert client.post(root + "/start", json={"plan_version_id": 1}).status_code == 422
        assert client.get(f"/projects/999999/plans/{context['plan_id']}/preview").status_code == 404
        outsider = User(username="outsider-lifecycle", password_hash="placeholder")
        db_session.add(outsider)
        db_session.commit()
        app.dependency_overrides[get_current_user] = lambda: outsider
        assert client.get(root + "/preview").status_code == 404
        assert client.post(root + "/start", json={}).status_code == 404
        app.dependency_overrides[get_current_user] = lambda: owner
        started = client.post(root + "/start", json={})
        assert started.status_code == 200 and started.json()["plan"]["locked_at"]
        repeated = client.post(root + "/start", json={})
        assert repeated.json()["plan"]["locked_at"] == started.json()["plan"]["locked_at"]
        db_session.get(LearningProject, context["project_id"]).deleted_at = datetime.now(timezone.utc)
        db_session.commit()
        assert client.get(root + "/preview").status_code == 404
        assert client.post(root + "/start", json={}).status_code == 404
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def test_replacement_removes_old_edges(db_session, context):
    single = generated().model_dump()
    single["tasks"] = single["tasks"][:1]
    second = service.replace_generated_plan(
        db_session, **context, generated=GeneratedPlan.model_validate(single),
    )
    assert len(second.tasks) == 1
    assert list(db_session.scalars(select(TaskPrerequisite))) == []