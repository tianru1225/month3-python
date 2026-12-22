from datetime import date, datetime, timezone

import pytest
from sqlalchemy import select

from app.deps.auth import get_current_user
from app.main import app
from app.models.conversation import Conversation
from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask, TaskPrerequisite
from tests.test_evidence import answer_context as answer_context


@pytest.fixture
def catalog(db_session, answer_context, monkeypatch):
    owner, _, project, plan, first = answer_context
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: owner)

    def add(position, title, status, scheduled=None, plan_id=plan.id):
        row = LearningTask(
            plan_id=plan_id, position=position, title=title, status=status,
            scheduled_date=scheduled, objective="Goal", instructions="Read", steps=["Try"],
            estimated_minutes=10, deliverable="Code", acceptance_criteria=["Explain"],
            completed_at=datetime.now(timezone.utc) if status == "PASSED" else None,
        )
        db_session.add(row)
        db_session.flush()
        return row

    finished = add(9, "Python 函数", "PASSED", date(2025, 1, 1))
    blocked = add(4, "Python 函数", "DRAFT", date(2099, 1, 1))
    add(6, "比例 100%_a", "REVISION_REQUIRED")
    add(7, "比例 100xxa", "SUBMITTED")
    add(8, "函数调用", "READY")
    db_session.add(TaskPrerequisite(
        plan_id=plan.id, task_id=blocked.id, prerequisite_task_id=first.id,
    ))
    other_project = LearningProject(user_id=owner.id, name="Separate")
    db_session.add(other_project)
    db_session.flush()
    other_plan = LearningPlan(
        project_id=other_project.id, content={}, locked_at=datetime.now(timezone.utc),
    )
    db_session.add(other_plan)
    db_session.flush()
    outside = add(1, "Python 函数", "PASSED", plan_id=other_plan.id)
    db_session.commit()
    return f"/projects/{project.id}/plans/{plan.id}/tasks", blocked, finished, outside


def test_plan_wide_counts_and_stable_cursor(client, catalog):
    cursor = 0
    positions = []
    for expected in (4, 7, None):
        response = client.get(catalog[0], params={"limit": 2, "after_position": cursor})
        assert response.status_code == 200
        page = response.json()
        assert (page["passed"], page["total"]) == (1, 6)
        assert page["next_after_position"] == expected
        assert len(page["items"]) == 2
        positions.extend(row["position"] for row in page["items"])
        cursor = page["next_after_position"]
    assert positions == [1, 4, 6, 7, 8, 9]


def test_name_id_status_and_literal_search(client, catalog):
    path, blocked, finished, outside = catalog

    def ids(**params):
        page = client.get(path, params=params).json()
        assert (page["passed"], page["total"]) == (1, 6)
        return [item["id"] for item in page["items"]]

    assert ids(title="  pYthoN 函数 ") == [blocked.id, finished.id]
    assert ids(title="函数", status="PASSED") == [finished.id]
    assert ids(task_id=blocked.id) == [blocked.id]
    assert ids(task_id=blocked.id, status="PASSED") == []
    assert ids(task_id=outside.id) == []
    assert ids(title="%_") == ids(status="REVISION_REQUIRED")
    assert len(ids(title="%_")) == 1
    assert len(ids(title="  ")) == 6
    assert ids(title="missing") == []


def test_viewing_future_task_does_not_start_or_unlock_it(client, db_session, catalog):
    path, blocked, _, _ = catalog
    item = client.get(path, params={"task_id": blocked.id}).json()["items"][0]
    assert item["prerequisites_complete"] is False
    assert set(item) == {"id", "title", "status", "position", "prerequisites_complete"}
    detail = client.get(f"{path}/{blocked.id}/conversation").json()
    assert detail["conversation_id"] is None and detail["task"]["status"] == "DRAFT"
    assert detail["task"]["steps"] == ["Try"]
    assert client.post(f"{path}/{blocked.id}/start", json={}).status_code == 409
    assert db_session.scalar(select(Conversation)) is None
    assert blocked.status == "DRAFT"


def test_only_current_owners_fixed_plan(client, db_session, catalog, answer_context, monkeypatch):
    path, _, _, outside = catalog
    owner, other, project, plan, _ = answer_context
    assert client.get(f"/projects/{project.id}/plans/{outside.plan_id}/tasks").status_code == 404
    monkeypatch.delitem(app.dependency_overrides, get_current_user)
    assert client.get(path).status_code == 401
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: other)
    assert client.get(path).status_code == 404
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: owner)
    plan.locked_at = None
    db_session.commit()
    assert client.get(path).status_code == 404
    plan.locked_at = project.deleted_at = datetime.now(timezone.utc)
    db_session.commit()
    assert client.get(path).status_code == 404


def test_invalid_queries(client, catalog):
    for params in ({"limit": 0}, {"limit": 51}, {"after_position": -1}, {"status": "DONE"},
                   {"task_id": 0}, {"task_id": 2**40}, {"title": "x" * 161}, {"title": "\0"}):
        assert client.get(catalog[0], params=params).status_code == 422


def test_empty_plan(client, answer_context, db_session, monkeypatch):
    owner, _, project, plan, task = answer_context
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: owner)
    db_session.delete(task)
    db_session.commit()
    result = client.get(f"/projects/{project.id}/plans/{plan.id}/tasks")
    assert result.json() == {
        "project_id": project.id, "plan_id": plan.id, "total": 0,
        "passed": 0, "items": [], "next_after_position": None,
    }
