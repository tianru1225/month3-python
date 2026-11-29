import asyncio
import hashlib
import json
from datetime import date, datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask
from app.models.material import Material
from app.models.project_material import ProjectMaterialBinding
from app.models.user import User
from app.schemas.chat import ChatMessage, ChatResult
from app.services import material_service
from app.services import plan_generation_service as generation
from app.services import plan_lifecycle_service as lifecycle
from app.services.errors import LLMUpstreamError, StructuredOutputValidationError


def model_result(title="认识变量", finish_reason="stop"):
    return ChatResult(
        model="qwen-test-double", finish_reason=finish_reason,
        message=ChatMessage(role="assistant", content=json.dumps({"tasks": [{
            "position": 1, "title": title, "objective": "用自己的话解释变量",
            "instructions": "阅读资料并练习", "steps": ["写一个赋值例子"],
            "estimated_minutes": 15, "deliverable": "解释和例子",
            "acceptance_criteria": ["包含赋值例子"],
            "prerequisite_positions": [], "scheduled_date": None,
        }]}, ensure_ascii=False)),
    )


@pytest.fixture
def context(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "generation.sqlite"))

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    root = tmp_path / "materials"
    monkeypatch.setattr(material_service, "MATERIAL_STORAGE_DIR", root)
    body = "# 变量\n变量用于保存值。例子：name = '小明'。\n"
    with factory() as db:
        user = User(username="generation-owner", password_hash="placeholder")
        db.add(user)
        db.flush()
        project = LearningProject(user_id=user.id, name="真实生成测试替身")
        material = Material(
            user_id=user.id, name="变量", original_filename="variables.md",
            normalized_format="markdown", mime_type="text/markdown",
            size_bytes=len(body.encode()), content_hash=hashlib.sha256(body.encode()).hexdigest(),
            storage_object_key="fixture/source.md", parse_status="READY",
            parser_name="fixture", parser_version="1", processed_at=datetime.now(timezone.utc),
        )
        db.add_all([project, material])
        db.flush()
        material.parsed_content_location = f"parsed/{material.id}/content.md"
        db.add(ProjectMaterialBinding(project_id=project.id, material_id=material.id))
        db.commit()
        ids = dict(user_id=user.id, project_id=project.id, material_id=material.id)
        path = root / material.parsed_content_location
    path.parent.mkdir(parents=True)
    path.write_text(body, encoding="utf-8")
    calls = []

    async def complete(messages):
        calls.append(messages)
        return model_result()

    monkeypatch.setattr(generation, "chat_with_llm", complete)
    try:
        yield factory, ids, path, calls
    finally:
        engine.dispose()


def run(factory, ids, direction="先举例", **kwargs):
    return asyncio.run(generation.generate_project_plan(
        session_factory=factory, **ids, adjustment_direction=direction,
        start_date=date(2026, 11, 23), **kwargs,
    ))


def current(factory, ids):
    with factory() as db:
        plan = db.scalar(select(LearningPlan).where(LearningPlan.project_id == ids["project_id"]))
        if plan is None:
            return None
        return lifecycle.get_preview(
            db, project_id=ids["project_id"], plan_id=plan.id, user_id=ids["user_id"],
        )


def test_real_pipeline_input_identity_replace_and_dates(context, monkeypatch):
    factory, ids, path, calls = context
    first = run(factory, ids)
    assert first.plan.provider_name == "qwen" and first.plan.model_name == "qwen-test-double"
    assert first.plan.locked_at is None
    assert first.tasks[0].scheduled_date == date(2026, 11, 23)
    assert first.plan.content["source_materials"][0]["material_id"] == ids["material_id"]
    assert path.read_text(encoding="utf-8") in calls[0][1].content
    assert "先举例" in calls[0][2].content

    async def adjusted(messages):
        assert "增加练习" in messages[2].content
        assert "认识变量" in messages[2].content
        return model_result("用变量完成小练习")

    monkeypatch.setattr(generation, "chat_with_llm", adjusted)
    second = run(factory, ids, "增加练习")
    assert first.plan.id == second.plan.id and second.tasks[0].title == "用变量完成小练习"
    assert second.adjustment_direction == "增加练习"
    with factory() as db:
        assert len(list(db.scalars(select(LearningPlan)))) == 1
        assert len(list(db.scalars(select(LearningTask)))) == 1


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("failure", ["network", "invalid", "truncated", "timeout"])
def test_failed_model_never_writes_partial_content(context, monkeypatch, existing, failure):
    factory, ids, _, _ = context
    before = run(factory, ids) if existing else None
    calls = []

    async def broken(messages):
        calls.append(messages)
        if failure == "network":
            raise LLMUpstreamError("test upstream failure")
        if failure == "timeout":
            raise TimeoutError("test generation deadline")
        if failure == "truncated":
            return model_result(finish_reason="length")
        return ChatResult(model="test", finish_reason="stop", message=ChatMessage(
            role="assistant", content="not JSON",
        ))

    monkeypatch.setattr(generation, "chat_with_llm", broken)
    expected = TimeoutError if failure == "timeout" else (
        HTTPException if failure == "truncated" else LLMUpstreamError
    )
    with pytest.raises(expected):
        run(factory, ids)
    after = current(factory, ids)
    assert after == before
    assert len(calls) == (2 if failure == "invalid" else 1)


def test_one_repair_uses_original_material_and_succeeds(context, monkeypatch):
    factory, ids, path, _ = context
    seen = []

    async def repairable(messages):
        seen.append(messages)
        if len(seen) == 1:
            return ChatResult(model="test", finish_reason="stop", message=ChatMessage(
                role="assistant", content='{"tasks":[]}',
            ))
        assert path.read_text(encoding="utf-8") in messages[1].content
        return model_result()

    monkeypatch.setattr(generation, "chat_with_llm", repairable)
    after = run(factory, ids)
    assert len(seen) == 2 and after.plan.content["repairs_used"] == 1


@pytest.mark.parametrize("boundary", ["not_ready", "unbound", "long", "outside", "wrong_owner", "locked"])
def test_invalid_input_is_rejected_before_model(context, boundary):
    factory, ids, path, calls = context
    if boundary == "locked":
        first = run(factory, ids)
        with factory() as db:
            lifecycle.start_learning(db, project_id=ids["project_id"], plan_id=first.plan.id,
                                     user_id=ids["user_id"])
        calls.clear()
    elif boundary == "long":
        path.write_text("x" * 6001, encoding="utf-8")
    elif boundary == "wrong_owner":
        ids = {**ids, "user_id": 999999}
    else:
        with factory() as db:
            if boundary == "not_ready":
                db.get(Material, ids["material_id"]).parse_status = "FAILED"
            elif boundary == "outside":
                db.get(Material, ids["material_id"]).parsed_content_location = "../../outside.md"
            else:
                db.scalar(select(ProjectMaterialBinding)).unbound_at = datetime.now(timezone.utc)
            db.commit()
    with pytest.raises(HTTPException):
        run(factory, ids)
    assert calls == []


@pytest.mark.parametrize("change", ["source", "unbind", "rebind", "delete_project"])
def test_changes_during_model_are_rechecked(context, monkeypatch, change):
    factory, ids, path, _ = context
    run(factory, ids)

    async def delayed(messages):
        # Separate transaction can commit while the model is running: no lock held.
        if change == "source":
            path.write_text("# 已变化\n新资料。", encoding="utf-8")
        else:
            with factory() as db:
                if change in {"unbind", "rebind"}:
                    db.scalar(select(ProjectMaterialBinding)).unbound_at = datetime.now(timezone.utc)
                    db.flush()
                    if change == "rebind":
                        db.add(ProjectMaterialBinding(
                            project_id=ids["project_id"], material_id=ids["material_id"],
                        ))
                    db.commit()
                elif change == "delete_project":
                    db.get(LearningProject, ids["project_id"]).deleted_at = datetime.now(timezone.utc)
                    db.commit()
        return model_result("迟到结果")

    monkeypatch.setattr(generation, "chat_with_llm", delayed)
    with pytest.raises(HTTPException):
        run(factory, ids)
    with factory() as db:
        tasks = list(db.scalars(select(LearningTask)))
        assert tasks and all(task.title != "迟到结果" for task in tasks)


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("failure", ["insert", "commit"])
def test_database_failure_rolls_back_initial_or_replacement(context, monkeypatch, existing, failure):
    factory, ids, _, _ = context
    before = run(factory, ids) if existing else None
    original = lifecycle.add_task

    def fail_after_insert(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("save interrupted")

    def fail_commit(self):
        raise RuntimeError("save interrupted")

    with monkeypatch.context() as patch:
        if failure == "insert":
            patch.setattr(lifecycle, "add_task", fail_after_insert)
        else:
            patch.setattr(factory.class_, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="save interrupted"):
            run(factory, ids)
    after = current(factory, ids)
    assert after == before


def test_model_cannot_invent_metadata_or_accept_cyclic_tasks():
    value = json.loads(model_result().message.content)
    for bad in ({**value, "provider_name": "invented"}, {"tasks": []}):
        with pytest.raises(ValueError):
            generation.ModelPlan.model_validate(bad)
    value["tasks"][0]["prerequisite_positions"] = [1]
    with pytest.raises(ValueError):
        generation.ModelPlan.model_validate(value)
    assert issubclass(StructuredOutputValidationError, LLMUpstreamError)