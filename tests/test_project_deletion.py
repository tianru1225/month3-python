from datetime import date
from functools import partial
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.models.evaluation import Evaluation
from app.models.evidence import Evidence
from app.models.knowledge import KnowledgeNode
from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask, TaskStatus
from app.models.mastery import MasteryRecord, ReviewItem
from app.models.material import Material
from app.models.project_material import ProjectMaterialBinding
from app.models.replan import ReplanProposal
from app.models.user import User
from app.schemas.learning_plan import PlanCreate
from app.schemas.learning_task import LearningTaskCreate
from app.services import (
    evaluation_service, learning_plan_service, learning_task_service, mastery_service,
    material_service, project_service, replan_service,
)
from app.services import answer_grading_service
from tests.test_evaluation import attach_source, response as model_response


def _login(client, username):
    password = "project-deletion-test-password"
    assert client.post("/users", json={"username": username, "password": password}).status_code == 201
    response = client.post("/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _project(client, headers, name):
    response = client.post("/projects", headers=headers, json={"name": name})
    assert response.status_code == 201
    return response.json()["id"]


def _task_payload(position):
    return LearningTaskCreate(
        position=position, scheduled_date=date(2026, 10, 28), title=f"Task {position}",
        objective="Verify retained task", instructions="Submit text", steps=["Write"],
        estimated_minutes=20, deliverable="Answer", acceptance_criteria=["Non-empty"],
    )


@pytest.fixture
def learning_context(client, db_session, tmp_path, monkeypatch):
    db = db_session
    headers = _login(client, "deletion-owner")
    user = db.scalar(select(User).where(User.username == "deletion-owner"))
    project_id = _project(client, headers, "Remove")
    other_id = _project(client, headers, "Keep")
    storage = tmp_path / "materials"
    monkeypatch.setattr(material_service, "MATERIAL_STORAGE_DIR", storage)
    uploaded = client.post("/materials", headers=headers, data={"name": "Shared"},
        files={"file": ("notes.md", b"# Notes\n\nKeep this file.\n", "text/markdown")})
    assert uploaded.status_code == 201
    material_id = uploaded.json()["material_id"]
    for pid in (project_id, other_id):
        assert client.post(f"/projects/{pid}/materials/{material_id}", headers=headers).status_code == 201
    material = db.get(Material, material_id)
    original = storage / material.storage_object_key
    node_response = client.post(f"/projects/{project_id}/knowledge-nodes", headers=headers,
        json={"title": "Variables", "description": "Use a variable", "difficulty": 1})
    assert node_response.status_code == 201
    node_id = node_response.json()["id"]
    plan = learning_plan_service.create_plan(db, project_id=project_id, user_id=user.id, payload=PlanCreate(content={}))
    task = learning_task_service.create_task(db, plan_id=plan.id, user_id=user.id, payload=_task_payload(1))
    pending = learning_task_service.create_task(db, plan_id=plan.id, user_id=user.id, payload=_task_payload(2))
    learning_plan_service.start_plan(db, plan_id=plan.id, user_id=user.id)
    for state in (TaskStatus.READY, TaskStatus.IN_PROGRESS):
        learning_task_service.transition_task_status(db, plan_id=plan.id, task_id=task.id, user_id=user.id, target_status=state)
    task_path = f"/projects/{project_id}/plans/{plan.id}/tasks/{task.id}"
    # Deletion regression uses the real grading path with a model test double.
    attach_source(db, (user, user, db.get(LearningProject, project_id), plan, task), storage)
    async def complete(messages):
        return model_response()
    monkeypatch.setattr(answer_grading_service, "chat_with_llm", complete)
    assert client.post(task_path + "/start", headers=headers, json={}).status_code == 200
    response = client.post(task_path + "/answers", headers=headers,
        json={"content": "A variable holds a value.", "request_id": str(uuid4())})
    assert response.status_code == 200 and response.json()["task"]["status"] == "PASSED"
    evaluation_id = response.json()["latest_evaluation"]["id"]
    record, review, created = mastery_service.record_evaluation_mastery(db,
        evaluation_id=evaluation_id, knowledge_node_id=node_id, user_id=user.id)
    assert created
    proposal = replan_service.create_replan_proposal(db, project_id=project_id,
        user_id=user.id, base_plan_id=plan.id, trigger_code="USER_REQUEST", reason="Move pending task",
        diff={"changes": [{"task_id": pending.id, "old_date": "2026-10-28", "new_date": "2026-10-29"}]})
    return dict(headers=headers, user_id=user.id, project_id=project_id, other_id=other_id,
        material_id=material_id, file=original, node_id=node_id, plan_id=plan.id,
        task_id=task.id, pending_id=pending.id, task_path=task_path, evaluation_id=evaluation_id,
        record_id=record.id, review_id=review.id, proposal_id=proposal.id)


def test_delete_requires_owner_persists_and_is_idempotent(client, db_session):
    owner, outsider = _login(client, "owner"), _login(client, "outsider")
    project_id = _project(client, owner, "Remove")
    kept_id = _project(client, owner, "Keep")
    path = f"/projects/{project_id}"
    assert client.delete(path).status_code == 401
    assert client.delete(path, headers=outsider).status_code == 404
    assert client.delete("/projects/999999", headers=owner).status_code == 404
    assert client.delete(path, headers=owner).status_code == 204
    db_session.expire_all()
    project = db_session.get(LearningProject, project_id)
    deleted_at = project.deleted_at
    assert deleted_at is not None
    assert client.delete(path, headers=owner).status_code == 204
    db_session.refresh(project)
    assert project.deleted_at == deleted_at
    assert client.delete(path, headers=outsider).status_code == 404
    assert client.get(path, headers=owner).status_code == 404
    assert [p["id"] for p in client.get("/projects", headers=owner).json()] == [kept_id]


def test_deleted_project_blocks_http_and_retains_data(client, db_session, learning_context):
    c = learning_context
    headers = c["headers"]
    base = f"/projects/{c['project_id']}"
    today = base + f"/plans/{c['plan_id']}/today-tasks?target_date=2026-10-28"
    assert client.get(today, headers=headers).status_code == 200
    models = (LearningProject, Material, ProjectMaterialBinding, KnowledgeNode, LearningPlan,
              LearningTask, Evidence, Evaluation, MasteryRecord, ReviewItem, ReplanProposal)
    before = [db_session.scalar(select(func.count()).select_from(model)) for model in models]
    assert all(count > 0 for count in before)
    assert client.delete(base, headers=headers).status_code == 204
    for path in (base, today, base + "/materials", base + "/knowledge-nodes", base + f"/knowledge-nodes/{c['node_id']}"):
        assert client.get(path, headers=headers).status_code == 404
    binding = base + f"/materials/{c['material_id']}"
    assert client.post(binding, headers=headers).status_code == 404
    assert client.delete(binding, headers=headers).status_code == 404
    assert client.post(base + "/knowledge-nodes", headers=headers,
        json={"title": "Blocked", "description": "Blocked", "difficulty": 1}).status_code == 404
    assert client.post(c["task_path"] + "/answers", headers=headers,
        json={"content": "Blocked", "request_id": str(uuid4())}).status_code == 404
    assert client.post(c["task_path"] + "/start", headers=headers, json={}).status_code == 404
    assert before == [db_session.scalar(select(func.count()).select_from(model)) for model in models]
    assert c["file"].read_bytes() == b"# Notes\n\nKeep this file.\n"
    bindings = db_session.scalars(select(ProjectMaterialBinding).where(
        ProjectMaterialBinding.material_id == c["material_id"])).all()
    assert len(bindings) == 2 and all(item.unbound_at is None for item in bindings)
    kept = client.get(f"/projects/{c['other_id']}/materials", headers=headers)
    assert kept.status_code == 200 and [m["material_id"] for m in kept.json()] == [c["material_id"]]
    assert client.get(f"/materials/{c['material_id']}/parse", headers=headers).status_code == 200
    assert db_session.get(LearningTask, c["task_id"]).status == "PASSED"


def test_deleted_project_blocks_services(client, db_session, learning_context):
    c, db = learning_context, db_session
    owner = {"user_id": c["user_id"]}
    project = {**owner, "project_id": c["project_id"]}
    plan = {**owner, "plan_id": c["plan_id"]}
    evaluation = {**owner, "evaluation_id": c["evaluation_id"]}
    mastery = {**project, "knowledge_node_id": c["node_id"]}
    proposal = {**owner, "proposal_id": c["proposal_id"]}
    assert mastery_service.get_mastery_history(db, **mastery)[0].id == c["record_id"]
    assert mastery_service.list_review_items(db, **project)[0].id == c["review_id"]
    assert replan_service.get_replan_proposal(db, **proposal).id == c["proposal_id"]
    assert client.delete(f"/projects/{c['project_id']}", headers=c["headers"]).status_code == 204
    operations = [
        partial(learning_plan_service.create_plan, db, **project, payload=PlanCreate(content={})),
        partial(learning_plan_service.get_plan, db, **plan),
        partial(learning_plan_service.start_plan, db, **plan),
        partial(learning_task_service.list_plan_tasks, db, **plan),
        partial(learning_task_service.create_task, db, **plan, payload=_task_payload(3)),
        partial(learning_task_service.transition_task_status, db, **plan, task_id=c["task_id"], target_status=TaskStatus.IN_PROGRESS),
        partial(evaluation_service.get_evaluation, db, **evaluation),
        partial(mastery_service.record_evaluation_mastery, db, **evaluation, knowledge_node_id=c["node_id"]),
        partial(mastery_service.get_mastery_history, db, **mastery),
        partial(mastery_service.list_review_items, db, **project),
        partial(mastery_service.list_due_review_items, db, **project),
        partial(mastery_service.complete_review_item, db, **owner, review_item_id=c["review_id"]),
        partial(replan_service.get_replan_proposal, db, **proposal),
        partial(replan_service.list_replan_proposals, db, **project),
        partial(replan_service.accept_replan_proposal, db, **proposal),
        partial(replan_service.reject_replan_proposal, db, **proposal),
        partial(replan_service.create_replan_proposal, db, **project, base_plan_id=c["plan_id"],
                trigger_code="USER_REQUEST", reason="Blocked", diff={}),
    ]
    for operation in operations:
        with pytest.raises(HTTPException) as error:
            operation()
        assert error.value.status_code == 404, operation.func.__name__
    db.expire_all()
    assert db.get(ReviewItem, c["review_id"]).status == "PENDING"
    assert db.get(ReplanProposal, c["proposal_id"]).status == "PENDING"


def test_failed_delete_rolls_back(client, db_session, monkeypatch):
    headers = _login(client, "rollback-owner")
    project_id = _project(client, headers, "Keep on failure")
    project = db_session.get(LearningProject, project_id)

    def fail():
        raise RuntimeError("simulated storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(db_session, "commit", fail)
        with pytest.raises(RuntimeError, match="simulated storage failure"):
            project_service.delete_project_or_raise(db_session, project_id=project_id, user_id=project.user_id)
    db_session.refresh(project)
    assert project.deleted_at is None
    assert client.get(f"/projects/{project_id}", headers=headers).status_code == 200
