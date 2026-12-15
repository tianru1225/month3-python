import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models.evaluation import Evaluation
from app.models.evidence import Evidence
from app.models.material import Material
from app.models.message import Message
from app.models.project_material import ProjectMaterialBinding
from app.schemas.chat import ChatMessage, ChatResult
from app.schemas.task_conversation import TaskAnswerCreate, TaskMessageCreate
from app.services import answer_grading_service as grading
from app.services import task_conversation_service as service
from app.services import material_service, evaluation_service
from tests.test_evidence import answer_context as answer_context


def attach_source(db, context, root):
    owner, _, project, plan, _ = context
    raw = b"# Variables\nA variable names a value. Example: count = 3.\n"
    material = Material(user_id=owner.id, name="Variables", original_filename="variables.md",
        normalized_format="markdown", mime_type="text/markdown", size_bytes=len(raw),
        content_hash=hashlib.sha256(raw).hexdigest(), storage_object_key="fixture/variables.md",
        parse_status="READY", parser_name="fixture", parser_version="1", processed_at=datetime.now(timezone.utc))
    db.add(material)
    db.flush()
    material.parsed_content_location = f"parsed/{material.id}/content.md"
    db.add(ProjectMaterialBinding(project_id=project.id, material_id=material.id))
    plan.content = {"source_materials": [{"material_id": material.id, "parsed_content_hash": hashlib.sha256(raw).hexdigest()}]}
    db.commit()
    path = root / material.parsed_content_location
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return path


@pytest.fixture
def grade_context(db_session, answer_context, tmp_path, monkeypatch):
    monkeypatch.setattr(material_service, "MATERIAL_STORAGE_DIR", tmp_path)
    path = attach_source(db_session, answer_context, tmp_path)
    owner, _, project, plan, task = answer_context
    scope = dict(user_id=owner.id, project_id=project.id, plan_id=plan.id, task_id=task.id)
    service.start_task_conversation(db_session, **scope)
    return scope, path


def response(outcome="met"):
    return ChatResult(model="qwen-test-double", finish_reason="stop", message=ChatMessage(role="assistant",
        content=json.dumps({"summary": "Checked against the supplied criterion",
            "criteria": [{"index": 1, "outcome": outcome, "reason": "The answer explains the variable"}],
            "suggestions": [] if outcome == "met" else ["Explain what the assigned value means"]})))


@pytest.fixture
def grade_model(monkeypatch, db_session):
    calls = []
    async def complete(messages):
        assert not db_session.in_transaction()
        calls.append(messages)
        return response()
    monkeypatch.setattr(grading, "chat_with_llm", complete)
    return calls


def send_answer(db, scope, content="count = 3 names the value three", request_id=None):
    return asyncio.run(service.send_task_message(db, **scope, answer=True,
        payload=TaskAnswerCreate(request_id=request_id or uuid4(), content=content)))


def test_grade_saves_answer_result_reply_and_status(db_session, grade_context, grade_model):
    scope, _ = grade_context
    request_id = uuid4()
    view = send_answer(db_session, scope, request_id=request_id)
    assert view.task.status.value == "PASSED"
    assert view.messages[0].evidence_id == view.latest_evidence.id
    assert view.latest_evaluation.model_result["schema_version"] == "task-grade-v1"
    assert view.latest_evaluation.model_result["execution_verified"] is False
    assert "Variables" in "\n".join(m.content for m in grade_model[0])
    assert send_answer(db_session, scope, request_id=request_id) == view
    assert asyncio.run(service.retry_task_message(db_session, **scope, message_id=view.messages[-1].id)) == view
    assert len(grade_model) == 1
    with pytest.raises(HTTPException):
        send_answer(db_session, scope, content="different", request_id=request_id)
    with pytest.raises(HTTPException):
        asyncio.run(service.send_task_message(db_session, **scope,
            payload=TaskMessageCreate(request_id=request_id, content="count = 3 names the value three")))


@pytest.mark.parametrize("outcome", ["not_met", "insufficient"])
def test_revision_new_attempt_keeps_old_answer(db_session, grade_context, monkeypatch, outcome):
    scope, _ = grade_context
    async def revise(messages):
        return response(outcome)
    monkeypatch.setattr(grading, "chat_with_llm", revise)
    first = send_answer(db_session, scope, content="random irrelevant text")
    assert first.task.status.value == "REVISION_REQUIRED"
    second = send_answer(db_session, scope, content="A revised explanation")
    assert second.latest_evidence.attempt_number == 2
    assert first.latest_evidence.id != second.latest_evidence.id
    assert db_session.get(Evidence, first.latest_evidence.id).text_content == "random irrelevant text"
    assert len(db_session.scalars(select(Evaluation)).all()) == 2


@pytest.mark.parametrize("failure", ["timeout", "invalid_json", "missing_criterion", "truncated", "injected_decision"])
def test_bad_model_never_passes_and_retry_reuses_answer(db_session, grade_context, grade_model, monkeypatch, failure):
    scope, _ = grade_context
    async def fail(messages):
        if failure == "timeout":
            raise asyncio.TimeoutError()
        result = response()
        if failure == "truncated":
            result.finish_reason = "length"
        elif failure == "invalid_json":
            result.message.content = "PASSED"
        else:
            data = json.loads(result.message.content)
            if failure == "missing_criterion":
                data["criteria"][0]["index"] = 2
            else:
                data["final_decision"] = "PASSED"
            result.message.content = json.dumps(data)
        return result
    with monkeypatch.context() as patch:
        patch.setattr(grading, "chat_with_llm", fail)
        failed = send_answer(db_session, scope)
    assert failed.task.status.value == "SUBMITTED" and failed.latest_evaluation is None
    assert failed.messages[-1].status == "FAILED" and failed.messages[-1].can_retry
    fixed = asyncio.run(service.retry_task_message(db_session, **scope, message_id=failed.messages[-1].id))
    assert fixed.task.status.value == "PASSED"
    assert fixed.latest_evidence.id == failed.latest_evidence.id
    assert len(db_session.scalars(select(Evidence)).all()) == 1
    assert len(db_session.scalars(select(Message)).all()) == 2


@pytest.mark.parametrize("case", ["missing", "changed", "unbound"])
def test_source_failure_saves_answer_without_call(db_session, grade_context, grade_model, case):
    scope, path = grade_context
    if case == "missing":
        path.unlink()
    elif case == "changed":
        path.write_bytes(b"changed")
    else:
        db_session.scalar(select(ProjectMaterialBinding)).unbound_at = datetime.now(timezone.utc)
        db_session.commit()
    failed = send_answer(db_session, scope)
    assert failed.task.status.value == "SUBMITTED" and not grade_model
    assert failed.latest_evidence is not None and failed.latest_evaluation is None
    assert failed.messages[-1].status == "FAILED"


def test_source_changed_while_awaiting_model_cannot_finalize(db_session, grade_context, monkeypatch):
    scope, path = grade_context
    async def change(messages):
        path.write_bytes(b"changed during grading")
        return response()
    monkeypatch.setattr(grading, "chat_with_llm", change)
    result = send_answer(db_session, scope)
    assert result.latest_evaluation is None and result.task.status.value == "SUBMITTED"
    assert result.messages[-1].status == "FAILED"


def test_failed_final_commit_keeps_pending_then_recovers(db_session, grade_context, grade_model, monkeypatch):
    scope, _ = grade_context
    original = db_session.commit
    calls = 0
    def commit():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("database unavailable")
        original()
    with monkeypatch.context() as patch:
        patch.setattr(db_session, "commit", commit)
        with pytest.raises(RuntimeError):
            send_answer(db_session, scope)
    state = service.get_task_conversation(db_session, **scope)
    assert state.latest_evaluation is None and state.task.status.value == "SUBMITTED"
    assert state.messages[-1].status == "PENDING"
    row = db_session.get(Message, state.messages[-1].id)
    row.updated_at = datetime.now(timezone.utc) - timedelta(seconds=130)
    db_session.commit()
    recovered = asyncio.run(service.retry_task_message(db_session, **scope, message_id=row.id))
    assert recovered.task.status.value == "PASSED"


def test_finalization_failure_rolls_back_reply_and_grade(db_session, grade_context, grade_model, monkeypatch):
    scope, _ = grade_context
    def fail(*args, **kwargs):
        raise RuntimeError("state transition failed")
    monkeypatch.setattr(evaluation_service, "transition_task_status", fail)
    with pytest.raises(RuntimeError):
        send_answer(db_session, scope)
    state = service.get_task_conversation(db_session, **scope)
    assert state.latest_evaluation is None and state.messages[-1].status == "PENDING"
    assert state.task.status.value == "SUBMITTED"


def test_answer_save_failure_does_not_call_model(db_session, grade_context, grade_model, monkeypatch):
    scope, _ = grade_context
    def fail(*args, **kwargs):
        raise RuntimeError("message insert failed")
    monkeypatch.setattr(service.repo, "add_exchange", fail)
    with pytest.raises(RuntimeError):
        send_answer(db_session, scope)
    state = service.get_task_conversation(db_session, **scope)
    assert state.task.status.value == "IN_PROGRESS" and state.latest_evidence is None
    assert not grade_model


def test_twenty_thousand_character_answer_not_silently_cut(db_session, grade_context, grade_model):
    scope, _ = grade_context
    content = "x" * 19990 + "ENDMARKER!"
    view = send_answer(db_session, scope, content=content)
    assert view.latest_evidence.text_content == content
    assert "ENDMARKER!" in grade_model[0][-1].content
    assert all(len(message.content) <= 8000 for message in grade_model[0])


def test_cancelled_grade_is_recoverable(db_session, grade_context, monkeypatch):
    scope, _ = grade_context
    async def cancel(messages):
        raise asyncio.CancelledError()
    monkeypatch.setattr(grading, "chat_with_llm", cancel)
    with pytest.raises(asyncio.CancelledError):
        send_answer(db_session, scope)
    state = service.get_task_conversation(db_session, **scope)
    assert state.messages[-1].status == "FAILED" and state.latest_evaluation is None


@pytest.mark.parametrize("case", ["other", "deleted", "wrong_project", "unlocked", "draft", "passed"])
def test_answer_scope_and_state_guards(db_session, answer_context, grade_context, grade_model, case):
    scope, _ = grade_context
    scope = dict(scope)
    owner, other, project, plan, task = answer_context
    if case == "other":
        scope["user_id"] = other.id
    elif case == "wrong_project":
        scope["project_id"] += 1000
    elif case == "deleted":
        project.deleted_at = datetime.now(timezone.utc)
    elif case == "unlocked":
        plan.locked_at = None
    elif case == "draft":
        task.status = "DRAFT"
    else:
        task.status, task.completed_at = "PASSED", datetime.now(timezone.utc)
    db_session.commit()
    with pytest.raises(HTTPException):
        send_answer(db_session, scope)
    assert db_session.scalar(select(Evidence)) is None and not grade_model


def test_failure_to_format_feedback_never_finalizes(db_session, grade_context, grade_model, monkeypatch):
    scope, _ = grade_context
    def fail(result):
        raise ValueError("bad presentation result")
    monkeypatch.setattr(grading, "feedback_text", fail)
    result = send_answer(db_session, scope)
    assert result.latest_evaluation is None and result.task.status.value == "SUBMITTED"


def test_historical_format_result_stays_readonly(db_session, answer_context, grade_context, grade_model):
    from tests.test_evidence import submit
    scope, _ = grade_context
    answer = submit(db_session, answer_context)
    now = datetime.now(timezone.utc)
    saved = Evaluation(evidence_id=answer.id, model_result=None, final_decision="PASSED", finalized_at=now)
    db_session.add(saved)
    task = answer_context[4]
    task.status, task.completed_at = "PASSED", now
    db_session.commit()
    state = service.get_task_conversation(db_session, **scope)
    assert state.latest_evaluation.model_result is None and not grade_model


def test_stale_reply_cannot_finalize_grade(db_session, grade_context, monkeypatch):
    scope, _ = grade_context
    async def late(messages):
        # Simulates recovery after a process delay; this request no longer owns the pending row.
        row = db_session.scalar(select(Message).where(Message.role == "assistant"))
        row.updated_at = datetime.now(timezone.utc) + timedelta(seconds=1)
        db_session.commit()
        return response()
    monkeypatch.setattr(grading, "chat_with_llm", late)
    result = send_answer(db_session, scope)
    assert result.latest_evaluation is None and result.task.status.value == "SUBMITTED"
    assert result.messages[-1].status == "PENDING"
