from uuid import uuid4

import pytest

from app.deps.auth import get_current_user
from app.main import app
from tests.test_evaluation import grade_context as grade_context, grade_model as grade_model
from tests.test_evidence import answer_context as answer_context


def test_http_answer_grade_is_saved_once(client, answer_context, grade_context, grade_model):
    owner, other, project, plan, task = answer_context
    root = f"/projects/{project.id}/plans/{plan.id}/tasks/{task.id}"
    payload = {"content": "count = 3 names a value", "request_id": str(uuid4())}
    assert client.post(root + "/answers", json=payload).status_code == 401
    app.dependency_overrides[get_current_user] = lambda: other
    assert client.post(root + "/answers", json=payload).status_code == 404
    app.dependency_overrides[get_current_user] = lambda: owner
    try:
        response = client.post(root + "/answers", json=payload)
        assert response.status_code == 200, response.text
        value = response.json()
        assert value["latest_evaluation"]["model_result"]["schema_version"] == "task-grade-v1"
        assert value["task"]["status"] == "PASSED"
        assert client.post(root + "/answers", json=payload).json() == value
        retry = client.post(root + f"/messages/{value['messages'][-1]['id']}/retry", json={})
        assert retry.json() == value and len(grade_model) == 1
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def test_failed_answer_retry_keeps_evidence(client, answer_context, grade_context, grade_model, monkeypatch):
    from app.services import answer_grading_service

    owner, _, project, plan, task = answer_context
    app.dependency_overrides[get_current_user] = lambda: owner
    try:
        path = f"/projects/{project.id}/plans/{plan.id}/tasks/{task.id}"
        async def fail(messages):
            raise TimeoutError()
        with monkeypatch.context() as patch:
            patch.setattr(answer_grading_service, "chat_with_llm", fail)
            failed = client.post(path + "/answers", json={"content": "A saved answer", "request_id": str(uuid4())})
        assert failed.status_code == 200
        value = failed.json()
        assert value["task"]["status"] == "SUBMITTED" and value["latest_evaluation"] is None
        result = client.post(path + f"/messages/{value['messages'][-1]['id']}/retry", json={})
        assert result.status_code == 200
        assert result.json()["task"]["status"] == "PASSED"
        assert result.json()["latest_evidence"]["id"] == value["latest_evidence"]["id"]
        assert len(result.json()["messages"]) == 2
        assert len(grade_model) == 1
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.parametrize("payload", [{"content": " ", "request_id": str(uuid4())},
    {"content": "text", "request_id": str(uuid4()), "final_decision": "PASSED"},
    {"content": "x" * 20001, "request_id": str(uuid4())}, {"content": "text"}])
def test_http_invalid_answers(client, answer_context, grade_context, payload):
    owner, _, project, plan, task = answer_context
    app.dependency_overrides[get_current_user] = lambda: owner
    try:
        path = f"/projects/{project.id}/plans/{plan.id}/tasks/{task.id}/answers"
        assert client.post(path, json=payload).status_code == 422
    finally:
        app.dependency_overrides.pop(get_current_user, None)


def test_retired_submission_routes_are_removed(client, answer_context):
    owner, _, project, plan, task = answer_context
    app.dependency_overrides[get_current_user] = lambda: owner
    try:
        paths = [f"/plans/{plan.id}/tasks/{task.id}/{action}" for action in ("evidence", "evaluate")]
        paths.append(f"/projects/{project.id}/plans/{plan.id}/tasks/{task.id}/answers/evaluate")
        registered = app.openapi()["paths"]
        assert "/plans/{plan_id}/tasks/{task_id}/evidence" not in registered
        assert "/plans/{plan_id}/tasks/{task_id}/evaluate" not in registered
        assert "/projects/{project_id}/plans/{plan_id}/tasks/{task_id}/answers/evaluate" not in registered
        for path in paths:
            assert client.post(path, json={}).status_code == 404
    finally:
        app.dependency_overrides.pop(get_current_user, None)
