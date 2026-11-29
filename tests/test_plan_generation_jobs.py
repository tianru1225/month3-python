import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from redis.exceptions import RedisError
from rq.exceptions import NoSuchJobError
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.deps.auth import get_current_user
from app.main import app
from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.material import Material
from app.models.project_material import ProjectMaterialBinding
from app.models.user import User
from app.schemas.chat import ChatMessage, ChatResult
from app.schemas.plan_lifecycle import GeneratedPlan, GenerationRequest
from app.services import material_service, project_material_service
from app.services import plan_generation_jobs as jobs
from app.services import plan_generation_service as generation
from app.services import plan_lifecycle_service as lifecycle
from app.tasks import material_jobs, plan_jobs


def task_payload():
    return {"position": 1, "title": "变量", "objective": "解释变量", "instructions": "读资料练习",
            "steps": ["赋值并打印"], "estimated_minutes": 10, "deliverable": "一句解释",
            "acceptance_criteria": ["有例子"], "scheduled_date": None, "prerequisite_positions": []}


@pytest.fixture
def context(db_session, tmp_path, monkeypatch):
    db = db_session
    user = User(username="queue-owner", password_hash="placeholder")
    db.add(user)
    db.flush()
    project = LearningProject(user_id=user.id, name="队列验收")
    material = Material(user_id=user.id, name="变量", original_filename="variables.md",
                        normalized_format="markdown", mime_type="text/markdown", size_bytes=20,
                        content_hash="a" * 64, storage_object_key="fixture.md", parse_status="READY")
    db.add_all([project, material])
    db.flush()
    material.parsed_content_location = f"parsed/{material.id}/content.md"
    db.add(ProjectMaterialBinding(project_id=project.id, material_id=material.id))
    db.commit()
    ids = dict(project_id=project.id, user_id=user.id, material_id=material.id)
    root = tmp_path / "materials"
    path = root / material.parsed_content_location
    path.parent.mkdir(parents=True)
    path.write_text("# 变量\n变量保存值。", encoding="utf-8")
    monkeypatch.setattr(material_service, "MATERIAL_STORAGE_DIR", root)
    monkeypatch.setattr(settings, "dashscope_api_key", type(settings.dashscope_api_key)("test-not-a-real-key"))
    slots, records, calls = {}, {}, []

    class MemoryRedis:
        def get(self, key):
            return slots.get(key)

        def set(self, key, value):
            slots[key] = value

    class MemoryQueue:
        def enqueue_call(self, **values):
            record = SimpleNamespace(id=values["job_id"], kwargs=values["kwargs"],
                                     created_at=datetime.now(timezone.utc), status="queued", result=None)
            record.get_status = lambda refresh=True: record.status
            records[record.id] = record
            return record

    def fetch(job_id, connection):
        if job_id not in records:
            raise NoSuchJobError(job_id)
        return records[job_id]

    async def model(messages):
        calls.append(messages)
        return ChatResult(model="qwen-test-double", finish_reason="stop",
                          message=ChatMessage(role="assistant", content=json.dumps({"tasks": [task_payload()]})))

    factory = sessionmaker(bind=db.get_bind(), autoflush=False)
    monkeypatch.setattr(jobs, "connection", MemoryRedis())
    monkeypatch.setattr(jobs, "queue", MemoryQueue())
    monkeypatch.setattr(jobs.Job, "fetch", fetch)
    monkeypatch.setattr(jobs, "SessionLocal", factory)
    monkeypatch.setattr(plan_jobs, "SessionLocal", factory)
    monkeypatch.setattr(material_jobs, "SessionLocal", factory)
    monkeypatch.setattr(generation, "chat_with_llm", model)
    monkeypatch.setattr(lifecycle, "_check_generation_idle", jobs.require_generation_idle)
    return ids, slots, records, calls


def submit(db, ids, **changes):
    values = dict(request_id=uuid4(), material_id=ids["material_id"])
    values.update(changes)
    return jobs.enqueue_generation(db, project_id=ids["project_id"], user_id=ids["user_id"],
                                   payload=GenerationRequest(**values))


def test_refresh_and_duplicate_request_do_not_generate_again(db_session, context):
    ids, _, records, calls = context
    request_id = uuid4()
    first = submit(db_session, ids, request_id=request_id)
    second = submit(db_session, ids, request_id=request_id)
    assert first.job_id == second.job_id and len(records) == 1
    with pytest.raises(HTTPException) as conflict:
        submit(db_session, ids)
    assert conflict.value.detail["code"] == "GENERATION_BUSY"
    for _ in range(3):
        state = jobs.get_project_plan_state(db_session, project_id=ids["project_id"], user_id=ids["user_id"])
        assert state.preview is None and state.generation.status == "queued"
    assert len(records) == 1 and calls == []
    with pytest.raises(HTTPException) as reused:
        submit(db_session, ids, request_id=request_id, adjustment_direction="different")
    assert reused.value.detail["code"] == "REQUEST_ID_REUSED"


def test_worker_saves_and_fixed_plan_rejects_new_requests(db_session, context):
    ids, _, records, calls = context
    submitted = submit(db_session, ids)
    job = records[submitted.job_id]
    job.status = "started"
    job.result = plan_jobs.generate_plan_job(**job.kwargs)
    job.status = "finished"
    assert job.result["status"] == "succeeded" and len(calls) == 1
    db_session.expire_all()
    state = jobs.get_project_plan_state(db_session, project_id=ids["project_id"], user_id=ids["user_id"])
    assert state.preview is not None and state.generation.status == "succeeded"
    assert state.preview.plan.locked_at is None
    lifecycle.start_learning(db_session, project_id=ids["project_id"], user_id=ids["user_id"],
                             plan_id=state.preview.plan.id)
    with pytest.raises(HTTPException) as locked:
        submit(db_session, ids)
    assert locked.value.detail["code"] == "PLAN_STARTED" and len(records) == 1


@pytest.mark.parametrize("outcome", ["succeeded", "failed"])
def test_generation_blocks_start_until_result_is_known(client, db_session, context, outcome):
    ids, _, records, _ = context
    original = lifecycle.create_generated_plan(
        db_session, project_id=ids["project_id"], user_id=ids["user_id"],
        generated=GeneratedPlan(tasks=[task_payload()]),
    )
    root = f"/projects/{ids['project_id']}/plans/{original.plan.id}"
    owner = db_session.get(User, ids["user_id"])
    app.dependency_overrides[get_current_user] = lambda: owner
    try:
        job = records[submit(db_session, ids).job_id]
        for state in ("queued", "started"):
            job.status = state
            response = client.post(root + "/start", json={})
            assert response.status_code == 409
            assert response.json()["detail"]["code"] == "GENERATION_BUSY"
            assert db_session.get(LearningPlan, original.plan.id).locked_at is None
        job.result = plan_jobs.generate_plan_job(**job.kwargs) if outcome == "succeeded" else {
            "status": "failed", "message": "test model failure",
        }
        job.status = "finished"
        assert job.result["status"] == outcome
        assert client.post(root + "/start", json={}).status_code == 200
        if outcome == "failed":
            after = lifecycle.get_preview(db_session, project_id=ids["project_id"],
                                          user_id=ids["user_id"], plan_id=original.plan.id)
            assert after.tasks == original.tasks
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.parametrize("uncertain", ["missing", "unavailable"])
def test_unconfirmed_generation_does_not_start(db_session, context, monkeypatch, uncertain):
    ids, _, records, _ = context
    original = lifecycle.create_generated_plan(
        db_session, project_id=ids["project_id"], user_id=ids["user_id"],
        generated=GeneratedPlan(tasks=[task_payload()]),
    )
    submit(db_session, ids)
    if uncertain == "missing":
        records.clear()
    else:
        def unavailable(key):
            raise RedisError("test unavailable")
        monkeypatch.setattr(jobs.connection, "get", unavailable)
    with pytest.raises(HTTPException) as error:
        lifecycle.start_learning(db_session, project_id=ids["project_id"],
                                 user_id=ids["user_id"], plan_id=original.plan.id)
    assert error.value.detail["code"] == "GENERATION_UNCONFIRMED"
    assert db_session.get(LearningPlan, original.plan.id).locked_at is None


def test_busy_project_does_not_block_another_users_plan(db_session, context):
    ids, _, records, _ = context
    submit(db_session, ids)
    other = User(username="independent-owner", password_hash="placeholder")
    db_session.add(other)
    db_session.flush()
    project = LearningProject(user_id=other.id, name="Independent project")
    db_session.add(project)
    db_session.commit()
    other_ids = dict(project_id=project.id, user_id=other.id)
    plan = lifecycle.create_generated_plan(db_session, **other_ids, generated=GeneratedPlan(tasks=[task_payload()]))
    started = lifecycle.start_learning(db_session, **other_ids, plan_id=plan.plan.id)
    assert started.plan.locked_at is not None and len(records) == 1
    assert jobs.generation_state(ids["project_id"]).status == "queued"


@pytest.mark.parametrize("change", ["superseded", "source", "plan_created"])
def test_stale_queued_job_stops_before_paid_call(db_session, context, change):
    ids, slots, records, calls = context
    job = records[submit(db_session, ids).job_id]
    if change == "superseded":
        slots[jobs.pointer_key(ids["project_id"])] = "new-request"
    elif change == "source":
        db_session.get(Material, ids["material_id"]).content_hash = "b" * 64
        db_session.commit()
    else:
        lifecycle.create_generated_plan(db_session, project_id=ids["project_id"], user_id=ids["user_id"],
                                        generated=GeneratedPlan(tasks=[task_payload()]))
    outcome = plan_jobs.generate_plan_job(**job.kwargs)
    assert outcome["status"] == "failed" and calls == []


def test_automatic_first_attempt_only_once_and_manual_retry(db_session, context):
    ids, _, records, _ = context
    jobs.try_auto_generate(ids["project_id"], ids["user_id"])
    jobs.try_auto_generate(ids["project_id"], ids["user_id"])
    assert len(records) == 1
    job = next(iter(records.values()))
    job.status, job.result = "finished", {"status": "failed", "message": "test failure"}
    jobs.try_auto_generate(ids["project_id"], ids["user_id"])
    assert len(records) == 1
    submit(db_session, ids)
    assert len(records) == 2


def test_superseded_worker_cannot_save_after_model(db_session, context, monkeypatch):
    ids, slots, records, calls = context
    original = lifecycle.create_generated_plan(
        db_session, project_id=ids["project_id"], user_id=ids["user_id"],
        generated=GeneratedPlan(tasks=[task_payload()]),
    )
    job = records[submit(db_session, ids).job_id]

    async def superseded(messages):
        calls.append(messages)
        slots[jobs.pointer_key(ids["project_id"])] = "replacement-request"
        return ChatResult(model="qwen-test-double", finish_reason="stop",
                          message=ChatMessage(role="assistant", content=json.dumps({"tasks": [task_payload()]})))

    monkeypatch.setattr(generation, "chat_with_llm", superseded)
    outcome = plan_jobs.generate_plan_job(**job.kwargs)
    db_session.expire_all()
    after = lifecycle.get_preview(db_session, project_id=ids["project_id"],
                                  user_id=ids["user_id"], plan_id=original.plan.id)
    assert outcome["status"] == "failed" and len(calls) == 1
    assert after == original
    assert [task.id for task in after.tasks] == [task.id for task in original.tasks]


def test_auto_waits_for_ready_and_does_not_choose_between_materials(db_session, context):
    ids, _, records, _ = context
    material = db_session.get(Material, ids["material_id"])
    material.parse_status = "PARSING"
    db_session.commit()
    jobs.try_auto_generate(ids["project_id"], ids["user_id"])
    assert records == {}
    material.parse_status = "READY"
    extra = Material(user_id=ids["user_id"], name="other", original_filename="other.md",
                     normalized_format="markdown", mime_type="text/markdown", size_bytes=1,
                     content_hash="c" * 64, storage_object_key="other.md", parse_status="UPLOADED")
    db_session.add(extra)
    db_session.flush()
    db_session.add(ProjectMaterialBinding(project_id=ids["project_id"], material_id=extra.id))
    db_session.commit()
    jobs.try_auto_generate(ids["project_id"], ids["user_id"])
    assert records == {}


def test_expired_or_missing_job_needs_explicit_retry(db_session, context):
    ids, _, records, _ = context
    job = records[submit(db_session, ids).job_id]
    job.created_at -= timedelta(minutes=11)
    assert jobs.generation_state(ids["project_id"]).status == "interrupted"
    records.clear()
    assert jobs.generation_state(ids["project_id"]).status == "interrupted"
    jobs.try_auto_generate(ids["project_id"], ids["user_id"])
    assert records == {}
    assert submit(db_session, ids).status == "queued"


def test_queue_failure_does_not_leave_a_plan_or_auto_retry_loop(db_session, context, monkeypatch):
    ids, _, records, _ = context

    def fail(**kwargs):
        raise RedisError("dispatch failed")

    monkeypatch.setattr(jobs.queue, "enqueue_call", fail)
    with pytest.raises(HTTPException) as error:
        submit(db_session, ids)
    assert error.value.status_code == 503
    assert jobs.generation_state(ids["project_id"]).status == "interrupted"
    jobs.try_auto_generate(ids["project_id"], ids["user_id"])
    assert records == {} and db_session.scalar(select(LearningPlan)) is None


def test_read_service_failure_keeps_existing_preview(db_session, context, monkeypatch):
    ids, _, _, _ = context
    lifecycle.create_generated_plan(db_session, project_id=ids["project_id"], user_id=ids["user_id"],
                                    generated=GeneratedPlan(tasks=[task_payload()]))

    def fail(key):
        raise RedisError("unavailable")

    monkeypatch.setattr(jobs.connection, "get", fail)
    state = jobs.get_project_plan_state(db_session, project_id=ids["project_id"], user_id=ids["user_id"])
    assert state.preview is not None and state.generation.status == "unavailable"


def test_binding_and_parse_hooks_fire_after_success(db_session, context, monkeypatch):
    ids, _, _, _ = context
    observed = []
    monkeypatch.setattr(project_material_service, "_auto_generate", lambda *args: observed.append(args))
    project_material_service.bind_material_or_raise(db_session, **ids)
    assert observed == [(ids["project_id"], ids["user_id"])]
    material = db_session.get(Material, ids["material_id"])
    material.parse_status, material.parse_job_id = "QUEUED", "parse-fixture"
    db_session.commit()

    def parsed(db, material):
        material.parse_status = "READY"
        db.commit()

    monkeypatch.setattr(material_jobs, "process_material", parsed)
    monkeypatch.setattr(material_jobs, "_auto_generate", lambda value: observed.append(value))
    assert material_jobs.parse_material_job(ids["material_id"], "parse-fixture") == "READY"
    assert observed[-1] == ids["material_id"]


def test_project_endpoints_enforce_owner_and_delete(client, db_session, context):
    ids, _, records, _ = context
    root = f"/projects/{ids['project_id']}"
    assert client.get(root + "/plan").status_code == 401
    assert client.post(root + "/plan-generation", json={
        "request_id": str(uuid4()), "material_id": ids["material_id"],
    }).status_code == 401
    owner = db_session.get(User, ids["user_id"])
    app.dependency_overrides[get_current_user] = lambda: owner
    payload = {"request_id": str(uuid4()), "material_id": ids["material_id"]}
    try:
        assert client.get(root + "/plan").status_code == 200
        assert client.post(root + "/plan-generation", json=payload).status_code == 202
        assert client.post(root + "/plan-generation", json=payload).status_code == 202
        assert len(records) == 1
        other = User(username="queue-other", password_hash="placeholder")
        db_session.add(other)
        db_session.commit()
        app.dependency_overrides[get_current_user] = lambda: other
        assert client.get(root + "/plan").status_code == 404
        assert client.post(root + "/plan-generation", json=payload).status_code == 404
        app.dependency_overrides[get_current_user] = lambda: owner
        db_session.get(LearningProject, ids["project_id"]).deleted_at = datetime.now(timezone.utc)
        db_session.commit()
        assert client.get(root + "/plan").status_code == 404
        assert client.post(root + "/plan-generation", json=payload).status_code == 404
    finally:
        app.dependency_overrides.pop(get_current_user, None)