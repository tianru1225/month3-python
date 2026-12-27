import asyncio
import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.deps.auth import get_current_user
from app.main import app
from app.models.evaluation import Evaluation
from app.models.evidence import Evidence
from app.models.message import Message
from app.repositories import task_conversation_repository as repo
from app.routers.task_conversations import TaskStream
from app.schemas.llm_stream import DoneEvent, ErrorEvent, TextDeltaEvent
from app.schemas.task_conversation import TaskMessageCreate
from app.services import task_conversation_service as chat
from app.services import task_stream_service as stream
from tests.test_evidence import answer_context as answer_context
from tests.test_task_conversations import scope as scope


@pytest.fixture
def url(db_session, answer_context, scope):
    chat.start_task_conversation(db_session, **scope)
    app.dependency_overrides[get_current_user] = lambda: answer_context[0]
    return "/projects/{project_id}/plans/{plan_id}/tasks/{task_id}".format(**scope)


@pytest.fixture
def calls(db_session, monkeypatch):
    calls = []

    async def fake(messages):
        assert not db_session.in_transaction()
        calls.append([m.content for m in messages])
        yield TextDeltaEvent(text="先看🌱")
        yield TextDeltaEvent(text="\n下一步")
        yield DoneEvent(finish_reason="stop")
    monkeypatch.setattr(stream, "stream_chat_with_llm", fake)
    return calls


def question(text="举例"):
    return {"request_id": str(uuid4()), "content": text}


def read(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert response.headers["x-accel-buffering"] == "no"
    return [json.loads(line) for line in response.text.splitlines()]


def test_stream_and_duplicate(client, db_session, url, calls):
    body = question()
    events = read(client.post(url + "/messages/stream", json=body))
    assert [e["type"] for e in events] == ["started", "text_delta", "text_delta", "done"]
    view = client.get(url + "/conversation").json()
    first, reply = view["messages"]
    assert first["request_id"] == body["request_id"] and reply["id"] == events[0]["reply_id"]
    assert reply["status"] == "COMPLETE" and reply["content"] == events[1]["text"] + events[2]["text"]
    assert view["task"]["status"] == "IN_PROGRESS" and calls[0][-1] == body["content"]
    assert db_session.scalar(select(Evidence)) is None and db_session.scalar(select(Evaluation)) is None
    assert read(client.post(url + "/messages/stream", json=body)) == [{"type": "sync"}]
    assert read(client.post(url + f"/messages/{reply['id']}/retry/stream", json={})) == [{"type": "sync"}]
    assert client.post(url + "/messages/stream", json={**body, "content": "冲突"}).status_code == 409
    assert len(calls) == 1


@pytest.mark.parametrize("failure", ["eof", "length", "empty", "error", "timeout", "exception"])
def test_partial_never_complete_and_retry_same_row(client, url, calls, monkeypatch, failure):
    async def broken(messages):
        if failure != "empty":
            yield TextDeltaEvent(text="片段")
        if failure == "length":
            yield DoneEvent(finish_reason="length")
        if failure == "empty":
            yield DoneEvent(finish_reason="stop")
        if failure == "error":
            yield ErrorEvent(code="TEST", message="hidden-secret")
        if failure == "timeout":
            await asyncio.sleep(1)
        if failure == "exception":
            raise RuntimeError("hidden-secret")

    with monkeypatch.context() as patch:
        patch.setattr(stream, "stream_chat_with_llm", broken)
        if failure == "timeout":
            patch.setattr(chat, "GENERATION_SECONDS", 0.02)
        response = client.post(url + "/messages/stream", json=question())
        assert read(response)[-1]["type"] == "error" and "hidden-secret" not in response.text
    before = client.get(url + "/conversation").json()["messages"]
    reply = before[-1]
    assert reply["status"] == "FAILED" and reply["can_retry"] and not reply["content"]
    assert read(client.post(url + f"/messages/{reply['id']}/retry/stream", json={}))[-1]["type"] == "done"
    after = client.get(url + "/conversation").json()["messages"]
    assert [m["id"] for m in before] == [m["id"] for m in after]
    assert after[-1]["status"] == "COMPLETE" and len(calls) == 1


def test_stop_then_change_question(client, url, calls, scope, db_session):
    pending = chat.begin_message(db_session, payload=TaskMessageCreate(**question("不要继续")), **scope)
    path = url + f"/messages/{pending.reply_id}/stop"
    payload = {"started_at": pending.started_at.isoformat()}
    assert client.post(path, json=payload).status_code == 204
    assert client.post(path, json=payload).status_code == 204
    last = client.get(url + "/conversation").json()["messages"][-1]
    assert last["status"] == "STOPPED" and last["can_retry"]
    assert not repo.finish_reply(db_session, message_id=pending.reply_id, started_at=pending.started_at,
                                 content="迟到回复", error=None)
    db_session.rollback()
    assert read(client.post(url + "/messages/stream", json=question("换个问题")))[-1]["type"] == "done"
    assert calls[0][-1] == "换个问题" and "不要继续" not in calls[0]
    assert client.post(path, json=payload).status_code == 404


def test_stop_during_stream_and_old_stop_cannot_cancel_retry(db_session, url, scope, calls):
    async def run():
        first = chat.begin_message(db_session, payload=TaskMessageCreate(**question()), **scope)
        events = stream.events(db_session, first, **scope)
        start = json.loads(await anext(events))
        assert start["reply_id"] == first.reply_id
        assert json.loads(await anext(events))["text"] == "先看🌱"
        assert not db_session.in_transaction()
        stream.stop_reply(db_session, message_id=first.reply_id, started_at=first.started_at, **scope)
        assert [json.loads(event) async for event in events][-1]["type"] == "error"
        second = chat.begin_retry(db_session, message_id=first.reply_id, ordinary_only=True, **scope)
        stream.stop_reply(db_session, message_id=first.reply_id, started_at=first.started_at, **scope)
        assert [json.loads(e) async for e in stream.events(db_session, second, **scope)][-1]["type"] == "done"
        saved = chat.get_task_conversation(db_session, **scope).messages
        assert len(saved) == 2 and saved[-1].status == "COMPLETE" and saved[-1].id == first.reply_id
    asyncio.run(run())


def test_disconnect_during_send_closes_model(db_session, url, scope, monkeypatch):
    closed = []

    async def model(messages):
        try:
            yield TextDeltaEvent(text="片段")
        finally:
            closed.append(True)

    async def send(message):
        if b"text_delta" in message.get("body", b""):
            raise OSError("gone")

    monkeypatch.setattr(stream, "stream_chat_with_llm", model)
    pending = chat.begin_message(db_session, payload=TaskMessageCreate(**question()), **scope)
    with pytest.raises(OSError):
        asyncio.run(TaskStream(stream.events(db_session, pending, **scope)).stream_response(send))
    assert closed and db_session.get(Message, pending.reply_id).status == "FAILED"


def test_save_error_never_sends_done(db_session, url, scope, calls, monkeypatch):
    async def run():
        pending = chat.begin_message(db_session, payload=TaskMessageCreate(**question()), **scope)

        def fail():
            raise RuntimeError("write failed")

        monkeypatch.setattr(db_session, "commit", fail)
        result = [json.loads(e) async for e in stream.events(db_session, pending, **scope)]
        assert result[-1]["type"] == "error" and not any(e["type"] == "done" for e in result)
        assert db_session.get(Message, pending.reply_id).status == "PENDING"
    asyncio.run(run())


def test_stream_permissions_and_grading_boundary(client, db_session, url, answer_context, calls, scope):
    assert client.post(url + "/messages/stream", json={**question(), "role": "system"}).status_code == 422
    from tests.test_evidence import submit
    evidence = submit(db_session, answer_context)
    conversation = repo.get_conversation(db_session, task_id=scope["task_id"], user_id=scope["user_id"])
    now = datetime.now(timezone.utc)
    reply = repo.add_exchange(db_session, conversation_id=conversation.id, request_id=str(uuid4()),
                              content=evidence.text_content, now=now, evidence_id=evidence.id)
    path = url + f"/messages/{reply.id}"
    db_session.commit()
    assert client.post(path + "/stop", json={"started_at": now.isoformat()}).status_code == 409
    assert client.post(path + "/retry/stream", json={}).status_code == 409
    assert db_session.get(Message, reply.id).status == "PENDING"
    app.dependency_overrides[get_current_user] = lambda: answer_context[1]
    assert client.post(url + "/messages/stream", json=question()).status_code == 404
    assert client.post(path + "/retry/stream", json={}).status_code == 404
    assert client.post(path + "/stop", json={"started_at": now.isoformat()}).status_code == 404
    app.dependency_overrides.pop(get_current_user)
    assert client.post(url + "/messages/stream", json=question()).status_code == 401
    assert not calls
