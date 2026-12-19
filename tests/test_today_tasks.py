from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from app.models.learning_plan import LearningPlan
from app.models.learning_task import LearningTask
from app.models.user import User
from app.schemas.learning_plan import PlanCreate
from app.schemas.learning_task import LearningTaskCreate
from app.services import learning_plan_service, learning_task_service


def _login(client, username: str) -> dict[str, str]:
    password = "day143-test-password"
    assert (
        client.post(
            "/users", json={"username": username, "password": password}
        ).status_code
        == 201
    )
    response = client.post(
        "/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _payload(position: int, scheduled_date: date) -> LearningTaskCreate:
    return LearningTaskCreate(
        position=position,
        scheduled_date=scheduled_date,
        title=f"Day143 task {position}",
        objective=f"Objective {position}",
        instructions=f"Instructions {position}",
        steps=[f"Step {position}"],
        estimated_minutes=30,
        deliverable=f"Deliverable {position}",
        acceptance_criteria=[f"Criterion {position}"],
    )


def _context(client, db, username: str):
    headers = _login(client, username)
    project = client.post(
        "/projects",
        headers=headers,
        json={
            "name": f"{username} project",
        },
    ).json()
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    plan = version = learning_plan_service.create_plan(
        db,
        project_id=project["id"],
        user_id=user.id,
        payload=PlanCreate(content={}),
    )
    start = date(2026, 9, 28)
    first = learning_task_service.create_task(
        db,
        plan_id=version.id,
        user_id=user.id,
        payload=_payload(1, start),
    )
    second = learning_task_service.create_task(
        db,
        plan_id=version.id,
        user_id=user.id,
        payload=_payload(2, start),
    )
    third = learning_task_service.create_task(
        db,
        plan_id=version.id,
        user_id=user.id,
        payload=_payload(3, start + timedelta(days=1)),
    )
    learning_task_service.add_task_prerequisite(
        db,
        plan_id=version.id,
        task_id=second.id,
        prerequisite_task_id=first.id,
        user_id=user.id,
    )
    learning_plan_service.start_plan(
        db, plan_id=plan.id, user_id=user.id
    )
    return headers, project["id"], version.id, first.id, second.id, third.id, plan.id


def test_returns_tasks_and_prerequisite_state(client, db_session):
    headers, project_id, version_id, first_id, second_id, third_id, _ = _context(
        client, db_session, "day143-query"
    )
    response = client.get(
        f"/projects/{project_id}/plans/{version_id}/today-tasks",
        params={"target_date": "2026-09-28"},
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert [task["id"] for task in body["tasks"]] == [first_id, second_id]
    assert body["tasks"][0]["prerequisites_complete"] is True
    assert body["tasks"][1]["prerequisites"] == [
        {"task_id": first_id, "status": "DRAFT"}
    ]
    assert body["tasks"][1]["prerequisites_complete"] is False
    assert third_id not in [task["id"] for task in body["tasks"]]


def _query(client, context, target_date):
    headers, project_id, plan_id, *_ = context
    response = client.get(f"/projects/{project_id}/plans/{plan_id}/today-tasks",
                          params={"target_date": target_date}, headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert (body["project_id"], body["plan_id"], body["target_date"]) == (
        project_id, plan_id, target_date
    )
    return body["tasks"]


def test_carryover_preserves_dates_order_and_blocking(client, db_session):
    ctx = _context(client, db_session, "carryover")
    headers, project_id, plan_id, first, second, third, _ = ctx
    assert _query(client, ctx, "2026-09-27") == []
    rows = _query(client, ctx, "2026-10-01")
    assert [(t["id"], t["scheduled_date"], t["status"]) for t in rows] == [
        (first, "2026-09-28", "DRAFT"), (second, "2026-09-28", "DRAFT"),
        (third, "2026-09-29", "DRAFT"),
    ]
    assert _query(client, ctx, "2026-10-01") == rows
    assert rows[1]["prerequisites_complete"] is False
    path = f"/projects/{project_id}/plans/{plan_id}/tasks/{second}"
    blocked = client.post(path + "/start", headers=headers, json={})
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "TASK_PREREQUISITES_INCOMPLETE"
    assert client.get(path + "/conversation", headers=headers).json()["conversation_id"] is None
    db_session.expire_all()
    assert db_session.get(LearningTask, first).scheduled_date == date(2026, 9, 28)
    assert db_session.get(LearningTask, second).status == "DRAFT"


def test_completion_uses_half_open_beijing_day_and_unlocks_dependents(client, db_session):
    ctx = _context(client, db_session, "midnight")
    _, _, _, first, second, third, _ = ctx
    midnight = datetime(2026, 9, 30, 16, tzinfo=timezone.utc)
    task = db_session.get(LearningTask, first)
    task.status = "PASSED"
    task.completed_at = midnight - timedelta(microseconds=1)
    db_session.commit()
    rows = _query(client, ctx, "2026-10-01")
    assert [t["id"] for t in rows] == [second, third]
    assert rows[0]["prerequisites"] == [{"task_id": first, "status": "PASSED"}]
    assert rows[0]["prerequisites_complete"] and rows[0]["status"] == "DRAFT"
    assert _query(client, ctx, "2026-09-30")[0]["id"] == first

    task.completed_at = midnight
    db_session.commit()
    assert [t["id"] for t in _query(client, ctx, "2026-09-30")] == [second, third]
    today = _query(client, ctx, "2026-10-01")
    assert [t["id"] for t in today] == [first, second, third]
    assert today[0]["status"] == "PASSED" and today[0]["scheduled_date"] == "2026-09-28"
    assert [t["id"] for t in _query(client, ctx, "2026-10-02")] == [second, third]


def test_unscheduled_and_future_only_appear_when_actually_completed(client, db_session):
    ctx = _context(client, db_session, "early-finish")
    _, _, _, first, second, third, _ = ctx
    unscheduled = db_session.get(LearningTask, second)
    unscheduled.scheduled_date = None
    db_session.commit()
    assert [t["id"] for t in _query(client, ctx, "2026-09-28")] == [first]
    for key in (first, second, third):
        task = db_session.get(LearningTask, key)
        task.status = "PASSED"
        task.completed_at = datetime(2026, 9, 28, 6, tzinfo=timezone.utc)
    db_session.commit()
    assert [t["id"] for t in _query(client, ctx, "2026-09-28")] == [first, third, second]
    assert _query(client, ctx, "2026-09-29") == []


def test_unfinished_states_are_retained_in_schedule_order(client, db_session):
    ctx = _context(client, db_session, "unfinished")
    _, _, _, first, second, third, _ = ctx
    db_session.get(LearningTask, first).status = "SUBMITTED"
    db_session.get(LearningTask, second).status = "REVISION_REQUIRED"
    earlier = db_session.get(LearningTask, third)
    earlier.status = "IN_PROGRESS"
    earlier.scheduled_date = date(2026, 9, 26)
    db_session.commit()
    rows = _query(client, ctx, "2026-10-01")
    assert [(t["id"], t["status"]) for t in rows] == [
        (third, "IN_PROGRESS"), (first, "SUBMITTED"), (second, "REVISION_REQUIRED"),
    ]
    assert rows[2]["prerequisites_complete"] is False


def test_only_started_plan_and_representable_day_are_queryable(client, db_session):
    headers, project_id, plan_id, *_ = _context(client, db_session, "fixed-plan")
    path = f"/projects/{project_id}/plans/{plan_id}/today-tasks"
    for boundary in ("0001-01-01", "9999-12-31"):
        assert client.get(path, params={"target_date": boundary}, headers=headers).status_code == 422
    db_session.get(LearningPlan, plan_id).locked_at = None
    db_session.commit()
    assert client.get(path, params={"target_date": "2026-10-01"}, headers=headers).status_code == 404


def test_unknown_plan_is_not_queryable(client, db_session):
    headers, project_id, *_ = _context(client, db_session, "unknown-plan")
    response = client.get(
        f"/projects/{project_id}/plans/99999999/today-tasks",
        params={"target_date": "2026-09-28"}, headers=headers,
    )
    assert response.status_code == 404


def test_owner_and_auth_boundaries(client, db_session):
    _, project_id, version_id, *_ = _context(client, db_session, "day143-owner")
    other_headers = _login(client, "day143-other")
    response = client.get(
        f"/projects/{project_id}/plans/{version_id}/today-tasks",
        params={"target_date": "2026-09-28"},
        headers=other_headers,
    )
    assert response.status_code == 404
    anonymous = client.get(
        f"/projects/{project_id}/plans/{version_id}/today-tasks",
        params={"target_date": "2026-09-28"},
    )
    assert anonymous.status_code == 401


def test_invalid_date_returns_422(client):
    headers = _login(client, "day143-invalid-date")
    response = client.get(
        "/projects/1/plans/1/today-tasks",
        params={"target_date": "not-a-date"},
        headers=headers,
    )
    assert response.status_code == 422
