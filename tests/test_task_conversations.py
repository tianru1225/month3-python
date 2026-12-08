import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.deps.auth import get_current_user
from app.main import app
from app.models.conversation import Conversation
from app.models.evidence import Evidence
from app.models.evaluation import Evaluation
from app.models.learning_task import LearningTask, TaskPrerequisite
from app.models.message import Message
from app.repositories import task_conversation_repository as repo
from app.schemas.chat import ChatMessage, ChatResult
from app.schemas.task_conversation import TaskMessageCreate
from app.services import task_conversation_service as service
from app.services.errors import LLMRequestTimeoutError
from tests.test_evidence import answer_context as answer_context


@pytest.fixture
def scope(answer_context):
    owner, _, project, plan, task = answer_context
    return dict(user_id=owner.id, project_id=project.id, plan_id=plan.id, task_id=task.id)


@pytest.fixture
def model(monkeypatch, db_session):
    calls = []

    async def reply(messages):
        assert not db_session.in_transaction(), "do not hold DB transaction over model I/O"
        calls.append(messages)
        return ChatResult(model="test-double", message=ChatMessage(role="assistant", content="Try a small example."), finish_reason="stop")

    monkeypatch.setattr(service, "chat_with_llm", reply)
    return calls


def ask(db, scope, content="Help me learn", request_id=None):
    return asyncio.run(service.send_task_message(db, **scope,
        payload=TaskMessageCreate(request_id=request_id or uuid4(), content=content)))


def test_get_does_not_create_or_start_and_start_is_idempotent(db_session, answer_context, scope):
    task = answer_context[4]
    task.status = "DRAFT"
    db_session.commit()
    view = service.get_task_conversation(db_session, **scope)
    assert view.conversation_id is None and view.task.status.value == "DRAFT"
    assert db_session.scalar(select(Conversation)) is None
    first = service.start_task_conversation(db_session, **scope)
    second = service.start_task_conversation(db_session, **scope)
    assert first.conversation_id == second.conversation_id and second.task.status.value == "IN_PROGRESS"
    assert first.messages == [] and db_session.scalar(select(func.count()).select_from(Conversation)) == 1


@pytest.mark.parametrize("status", ["DRAFT", "READY", "REVISION_REQUIRED"])
def test_prerequisites_block_start_atomically(db_session, answer_context, scope, status):
    task = answer_context[4]
    prerequisite = LearningTask(plan_id=task.plan_id, position=2, title="First", objective="First",
        instructions="Read", steps=["Read"], estimated_minutes=5, deliverable="Text", acceptance_criteria=["Explain"], status="IN_PROGRESS")
    db_session.add(prerequisite)
    db_session.flush()
    db_session.add(TaskPrerequisite(plan_id=task.plan_id, task_id=task.id, prerequisite_task_id=prerequisite.id))
    task.status = status
    db_session.commit()
    with pytest.raises(HTTPException) as error:
        service.start_task_conversation(db_session, **scope)
    assert error.value.detail["code"] == "TASK_PREREQUISITES_INCOMPLETE"
    assert task.status == status and db_session.scalar(select(Conversation)) is None
    prerequisite.status, prerequisite.completed_at = "PASSED", datetime.now(timezone.utc)
    db_session.commit()
    assert service.start_task_conversation(db_session, **scope).task.status.value == "IN_PROGRESS"


def test_start_rollback_includes_state_and_conversation(db_session, answer_context, scope, monkeypatch):
    answer_context[4].status = "DRAFT"
    db_session.commit()
    def fail(*args, **kwargs):
        raise RuntimeError("save failed")
    monkeypatch.setattr(repo, "add_conversation", fail)
    with pytest.raises(RuntimeError):
        service.start_task_conversation(db_session, **scope)
    assert answer_context[4].status == "DRAFT" and db_session.scalar(select(Conversation)) is None


@pytest.mark.parametrize("status", ["IN_PROGRESS", "SUBMITTED", "PASSED"])
def test_chat_preserves_task_result_and_has_no_evidence(db_session, answer_context, scope, model, status):
    task = answer_context[4]
    task.status = status
    task.completed_at = datetime.now(timezone.utc) if status == "PASSED" else None
    db_session.commit()
    service.start_task_conversation(db_session, **scope)
    request_id = uuid4()
    result = ask(db_session, scope, request_id=request_id)
    assert result.task.status.value == status and len(result.messages) == 2
    assert result.messages[-1].status == "COMPLETE" and not result.messages[-1].can_retry
    assert ask(db_session, scope, request_id=request_id) == result
    assert len(model) == 1 and model[0][0].role == "system"
    assert task.objective in model[0][0].content and model[0][-1].content == "Help me learn"
    assert db_session.scalar(select(Evidence)) is None and db_session.scalar(select(Evaluation)) is None


def test_failed_reply_and_retry_keep_same_question(db_session, scope, model, monkeypatch):
    service.start_task_conversation(db_session, **scope)
    async def fail(messages):
        raise LLMRequestTimeoutError("test secret must not be exposed")
    with monkeypatch.context() as patch:
        patch.setattr(service, "chat_with_llm", fail)
        failed = ask(db_session, scope)
    reply = failed.messages[-1]
    assert reply.status == "FAILED" and reply.can_retry and "secret" not in reply.error_message
    with pytest.raises(HTTPException):
        ask(db_session, scope, "No new exchange while failure is unresolved")
    retried = asyncio.run(service.retry_task_message(db_session, **scope, message_id=reply.id))
    assert [m.id for m in retried.messages] == [m.id for m in failed.messages]
    assert retried.messages[-1].status == "COMPLETE" and len(model) == 1
    asyncio.run(service.retry_task_message(db_session, **scope, message_id=reply.id))
    assert len(model) == 1


def test_pending_recovery_and_late_result_guard(db_session, scope, model):
    view = service.start_task_conversation(db_session, **scope)
    old = datetime.now(timezone.utc) - timedelta(seconds=130)
    row = repo.add_exchange(db_session, conversation_id=view.conversation_id,
        request_id=str(uuid4()), content="Saved before process restart", now=old)
    row_id = row.id
    db_session.commit()
    assert service.get_task_conversation(db_session, **scope).messages[-1].can_retry
    result = asyncio.run(service.retry_task_message(db_session, **scope, message_id=row_id))
    assert result.messages[-1].status == "COMPLETE"
    assert not repo.finish_reply(db_session, message_id=row_id, started_at=old, content="Late old answer", error=None)
    db_session.commit()
    assert service.get_task_conversation(db_session, **scope).messages[-1].content == "Try a small example."


def test_pending_duplicate_no_extra_call_and_not_immediately_retryable(db_session, scope, model):
    view = service.start_task_conversation(db_session, **scope)
    request_id = uuid4()
    row = repo.add_exchange(db_session, conversation_id=view.conversation_id, request_id=str(request_id),
                            content="Pending", now=datetime.now(timezone.utc))
    db_session.commit()
    result = ask(db_session, scope, "Pending", request_id)
    assert result.messages[-1].status == "PENDING" and not result.messages[-1].can_retry and not model
    with pytest.raises(HTTPException):
        asyncio.run(service.retry_task_message(db_session, **scope, message_id=row.id))
    with pytest.raises(HTTPException):
        ask(db_session, scope, "Changed text", request_id)


def test_question_save_failure_does_not_call_model(db_session, scope, model, monkeypatch):
    service.start_task_conversation(db_session, **scope)
    def fail():
        raise RuntimeError("database commit failed")
    with monkeypatch.context() as patch:
        patch.setattr(db_session, "commit", fail)
        with pytest.raises(RuntimeError):
            ask(db_session, scope)
    assert db_session.scalar(select(Message)) is None and not model


def test_final_save_failure_recovers_without_duplicate_question(db_session, scope, monkeypatch):
    service.start_task_conversation(db_session, **scope)
    original_commit = db_session.commit
    def fail():
        raise RuntimeError("final write failed")
    async def reply(messages):
        monkeypatch.setattr(db_session, "commit", fail)
        return ChatResult(model="test", message=ChatMessage(role="assistant", content="Uncommitted answer"))
    monkeypatch.setattr(service, "chat_with_llm", reply)
    with pytest.raises(RuntimeError):
        ask(db_session, scope)
    monkeypatch.setattr(db_session, "commit", original_commit)
    rows = db_session.scalars(select(Message).order_by(Message.id)).all()
    assert len(rows) == 2 and rows[0].content == "Help me learn" and rows[1].status == "PENDING"
    assert rows[1].content == ""


def test_cancelled_model_leaves_recoverable_failure(db_session, scope, monkeypatch):
    service.start_task_conversation(db_session, **scope)
    async def cancel(messages):
        raise asyncio.CancelledError
    monkeypatch.setattr(service, "chat_with_llm", cancel)
    with pytest.raises(asyncio.CancelledError):
        ask(db_session, scope)
    assert service.get_task_conversation(db_session, **scope).messages[-1].status == "FAILED"


@pytest.mark.parametrize("kind", ["outsider", "project", "plan", "task", "deleted", "unlocked"])
def test_ownership_boundaries(db_session, answer_context, scope, model, kind):
    service.start_task_conversation(db_session, **scope)
    altered = dict(scope)
    if kind == "outsider":
        altered["user_id"] = answer_context[1].id
    elif kind in ("project", "plan", "task"):
        altered[kind + "_id"] = 999999
    elif kind == "deleted":
        answer_context[2].deleted_at = datetime.now(timezone.utc)
    else:
        answer_context[3].locked_at = None
    db_session.commit()
    for operation in (lambda: service.get_task_conversation(db_session, **altered),
                      lambda: service.start_task_conversation(db_session, **altered),
                      lambda: ask(db_session, altered)):
        with pytest.raises(HTTPException) as error:
            operation()
        assert error.value.status_code == (409 if kind == "unlocked" else 404)
        db_session.rollback()
    assert not model


def test_task_isolation_and_message_pagination(db_session, answer_context, scope, model):
    first = service.start_task_conversation(db_session, **scope)
    task = LearningTask(plan_id=scope["plan_id"], position=2, title="Other task", objective="A different topic",
        instructions="Try", steps=["Try"], estimated_minutes=5, deliverable="Text", acceptance_criteria=["Explain"], status="DRAFT")
    db_session.add(task)
    db_session.commit()
    other = dict(scope, task_id=task.id)
    second = service.start_task_conversation(db_session, **other)
    assert first.conversation_id != second.conversation_id
    ask(db_session, scope, "Private first task question")
    ask(db_session, other, "Second task question")
    assert all("Private first task" not in msg.content for msg in model[-1])
    for i in range(60):
        db_session.add(Message(conversation_id=first.conversation_id, role="user", content=f"Earlier fixture {i}"))
    db_session.commit()
    latest = service.get_task_conversation(db_session, **scope)
    earlier = service.get_task_conversation(db_session, **scope, before_id=latest.next_before_id)
    assert len(latest.messages) == 50 and len(earlier.messages) == 12
    assert {m.id for m in latest.messages}.isdisjoint({m.id for m in earlier.messages})
    listing = service.list_task_conversations(db_session, **{k: v for k, v in scope.items() if k != "task_id"})
    assert {item.task_id for item in listing.items} == {scope["task_id"], task.id}


def test_http_contract_and_no_client_system_context(client, db_session, answer_context, scope, model):
    root = f"/projects/{scope['project_id']}/plans/{scope['plan_id']}/tasks/{scope['task_id']}"
    assert client.get(root + "/conversation").status_code == 401
    owner = answer_context[0]
    app.dependency_overrides[get_current_user] = lambda: owner
    try:
        assert client.get(root + "/conversation").json()["conversation_id"] is None
        assert client.post(root + "/start", json={"status": "PASSED"}).status_code == 422
        assert client.post(root + "/start", json={}).status_code == 200
        for content in (" ", "x" * 8001):
            assert client.post(root + "/messages", json={"request_id": str(uuid4()), "content": content}).status_code == 422
        assert client.post(root + "/messages", json={"request_id": str(uuid4()), "content": "Question", "role": "system"}).status_code == 422
        sent = client.post(root + "/messages", json={"request_id": str(uuid4()), "content": "Question"})
        assert sent.status_code == 200 and sent.json()["messages"][-1]["status"] == "COMPLETE"
        assert client.get(root + "/conversation").json() == sent.json()
        reply_id = sent.json()["messages"][-1]["id"]
        app.dependency_overrides[get_current_user] = lambda: answer_context[1]
        assert client.get(root + "/conversation").status_code == 404
        assert client.post(root + f"/messages/{reply_id}/retry", json={}).status_code == 404
    finally:
        app.dependency_overrides.pop(get_current_user, None)
