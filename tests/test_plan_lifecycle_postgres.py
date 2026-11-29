import os
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask
from app.models.user import User
from app.schemas.plan_lifecycle import GeneratedPlan
from app.services import plan_lifecycle_service as service


def result(title):
    return GeneratedPlan(tasks=[{
        "position": 1, "title": title, "objective": "Objective",
        "instructions": "Instructions", "steps": ["Step"],
        "estimated_minutes": 10, "deliverable": "Answer",
        "acceptance_criteria": ["Explain"],
    }])


@pytest.fixture
def context():
    url = os.environ.get("PLAN_LIFECYCLE_TEST_URL")
    if not url:
        pytest.skip("requires isolated migrated PostgreSQL")
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql" or parsed.database != "plan_lifecycle_check":
        raise RuntimeError("Only disposable plan_lifecycle_check is allowed")
    engine = create_engine(url)
    with Session(engine) as db:
        assert db.scalar(text("SELECT current_database()")) == "plan_lifecycle_check"
        user = User(username="lifecycle-" + uuid4().hex[:20], password_hash="not-for-login")
        db.add(user)
        db.flush()
        project = LearningProject(user_id=user.id, name="Lifecycle transaction test")
        db.add(project)
        db.commit()
        ids = dict(user_id=user.id, project_id=project.id)
        initial = service.create_generated_plan(db, **ids, generated=result("Original"))
        ids["plan_id"] = initial.plan.id
    try:
        yield engine, ids
    finally:
        engine.dispose()


def test_postgres_replace_then_start(context):
    engine, ids = context
    with Session(engine) as db:
        before = service.get_preview(db, **ids)
        after = service.replace_generated_plan(db, **ids, generated=result("Replacement"))
        assert after.plan.id == before.plan.id
        assert after.tasks[0].id != before.tasks[0].id
        assert db.get(LearningTask, before.tasks[0].id) is None
        started = service.start_learning(db, **ids)
        assert started.plan.locked_at is not None
        assert service.start_learning(db, **ids).plan.locked_at == started.plan.locked_at
        with pytest.raises(HTTPException) as error:
            service.replace_generated_plan(db, **ids, generated=result("Forbidden"))
        assert error.value.detail["code"] == "PLAN_STARTED"
    with Session(engine) as db:
        saved = service.get_preview(db, **ids)
        assert saved.tasks[0].title == "Replacement" and saved.tasks[0].status == "DRAFT"
        assert saved.plan.locked_at is not None


@pytest.mark.parametrize("existing", [False, True])
def test_postgres_interrupted_save_is_atomic(context, monkeypatch, existing):
    engine, ids = context
    with Session(engine) as db:
        if existing:
            project_id = ids["project_id"]
            before = service.get_preview(db, **ids)
        else:
            project = LearningProject(user_id=ids["user_id"], name="Atomic first creation")
            db.add(project)
            db.commit()
            project_id = project.id
            before = None
    original = service.add_task
    inserted_ids = []

    def interrupted(*args, **kwargs):
        inserted_ids.append(original(*args, **kwargs).id)
        raise RuntimeError("insert interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(service, "add_task", interrupted)
        with Session(engine) as db, pytest.raises(RuntimeError, match="insert interrupted"):
            if existing:
                service.replace_generated_plan(db, **ids, generated=result("Incomplete"))
            else:
                service.create_generated_plan(
                    db, project_id=project_id, user_id=ids["user_id"], generated=result("Incomplete"),
                )
    with Session(engine) as db:
        assert inserted_ids and db.get(LearningTask, inserted_ids[0]) is None
        if existing:
            assert service.get_preview(db, **ids) == before
        else:
            assert db.scalar(select(LearningPlan.id).where(LearningPlan.project_id == project_id)) is None