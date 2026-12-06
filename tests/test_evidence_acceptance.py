import pytest

from app.deps.auth import get_current_user
from app.main import app
from tests.test_evidence import answer_context as answer_context


def test_http_text_contract_and_repeat_evaluation(client, answer_context):
    owner, other, _, plan, task = answer_context
    root = f"/plans/{plan.id}/tasks/{task.id}"
    assert client.post(root + "/evidence", json={"text_content": "Answer"}).status_code == 401
    app.dependency_overrides[get_current_user] = lambda: other
    assert client.post(root + "/evidence", json={"text_content": "Answer"}).status_code == 404
    app.dependency_overrides[get_current_user] = lambda: owner
    try:
        response = client.post(root + "/evidence", json={"text_content": "Code, explanation, output"})
        assert response.status_code == 201
        assert set(response.json()) == {"id", "plan_id", "task_id", "attempt_number", "text_content", "submitted_by_user_id", "submitted_at"}
        result = client.post(root + "/evaluate")
        assert result.status_code == 200
        value = result.json()
        assert value["evaluation"]["model_result"] is None
        assert value["task_status"] == "PASSED"
        assert client.post(root + "/evaluate").json() == value
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.parametrize("payload", [{"text_content": " "}, {"evidence_type": "TEXT_ANSWER", "text_content": "Answer"}, {"test_report": {"exit_code": 0}}])
def test_http_rejects_retired_payload(client, answer_context, payload):
    owner, _, _, plan, task = answer_context
    app.dependency_overrides[get_current_user] = lambda: owner
    try:
        assert client.post(f"/plans/{plan.id}/tasks/{task.id}/evidence", json=payload).status_code == 422
    finally:
        app.dependency_overrides.pop(get_current_user, None)
