import asyncio
import os
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import MetaData, create_engine, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.conversation import Conversation
from app.models.evaluation import Evaluation
from app.models.evidence import Evidence
from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask
from app.models.message import Message
from app.models.user import User
from app.schemas.task_conversation import TaskAnswerCreate
from app.services import answer_grading_service, material_service
from app.services import task_conversation_service as service
from tests.test_evaluation import attach_source, response
from tests.test_review_cleanup_postgres import migrate


def test_postgres_answer_chat_migration(monkeypatch, tmp_path):
    raw = os.getenv("ANSWER_CHAT_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("requires isolated answer_chat_check PostgreSQL")
    url = make_url(raw)
    if (url.drivername != "postgresql+psycopg" or url.database != "answer_chat_check"
            or url.username != "answer_chat_check" or url.host != "127.0.0.1" or url.port != 5432):
        pytest.fail("refusing non-isolated database configuration")
    engine = create_engine(url)
    try:
        assert inspect(engine).get_table_names() == []
        migrate(raw, "upgrade", "b06d4e2f739c")
        with Session(engine) as db:
            owner = User(username="answer-chat-fixture", password_hash="test-only")
            db.add(owner)
            db.flush()
            project = LearningProject(user_id=owner.id, name="Answer chat")
            db.add(project)
            db.flush()
            plan = LearningPlan(project_id=project.id, content={}, locked_at=datetime.now(timezone.utc))
            db.add(plan)
            db.flush()
            task = LearningTask(plan_id=plan.id, position=1, title="Variables", objective="Explain variables",
                instructions="Write", steps=["Explain"], estimated_minutes=10, deliverable="Text",
                acceptance_criteria=["Explain"], status="IN_PROGRESS")
            db.add(task)
            db.commit()
            monkeypatch.setattr(material_service, "MATERIAL_STORAGE_DIR", tmp_path)
            attach_source(db, (owner, owner, project, plan, task), tmp_path)
            scope = dict(user_id=owner.id, project_id=project.id, plan_id=plan.id, task_id=task.id)
        old = MetaData()
        old.reflect(engine)
        now = datetime.now(timezone.utc)
        with engine.begin() as conn:
            c = old.tables["conversations"]
            legacy = conn.execute(c.insert().values(user_id=scope["user_id"], created_at=now).returning(c.c.id)).scalar_one()
            conn.execute(old.tables["messages"].insert().values(conversation_id=legacy, role="user",
                content="Old conversation", status="COMPLETE", created_at=now, updated_at=now))
            e = old.tables["evidence"]
            old_answer = conn.execute(e.insert().values(plan_id=scope["plan_id"], task_id=scope["task_id"],
                attempt_number=1, text_content="Historical format answer", submitted_by_user_id=scope["user_id"],
                submitted_at=now).returning(e.c.id)).scalar_one()
            conn.execute(old.tables["evaluations"].insert().values(evidence_id=old_answer, model_result=None,
                final_decision="REVISION_REQUIRED", finalized_at=now, created_at=now))
        migrate(raw, "upgrade", "head")
        migrate(raw, "check")
        inspector = inspect(engine)
        names = set(inspector.get_table_names()) - {"alembic_version"}
        assert names == set(Base.metadata.tables) and len(names) == 17
        assert sum(len(inspector.get_columns(n)) for n in names) == 142
        for name, table in Base.metadata.tables.items():
            assert {c["name"] for c in inspector.get_columns(name)} == set(table.columns.keys())
        async def complete(messages):
            return response()
        monkeypatch.setattr(answer_grading_service, "chat_with_llm", complete)
        with Session(engine) as db:
            assert db.scalar(select(Message).where(Message.conversation_id == legacy)).evidence_id is None
            assert db.get(Evidence, old_answer).text_content == "Historical format answer"
            service.start_task_conversation(db, **scope)
            payload = TaskAnswerCreate(request_id=uuid4(), content="count = 3 names a value")
            view = asyncio.run(service.send_task_message(db, **scope, answer=True, payload=payload))
            assert view.task.status.value == "PASSED", view.messages[-1].error_message
            assert view.latest_evidence.attempt_number == 2
            answer_id = view.latest_evidence.id
            assert asyncio.run(service.send_task_message(db, **scope, answer=True, payload=payload)) == view
            assert db.scalar(select(Evaluation).where(Evaluation.evidence_id == answer_id)).model_result is not None
            for values in ({"evidence_id": answer_id}, {"evidence_id": 999999}, {"evidence_id": old_answer, "role": "assistant"}):
                fields = dict(conversation_id=view.conversation_id, role="user", content="Invalid link")
                fields.update(values)
                db.add(Message(**fields))
                with pytest.raises(IntegrityError):
                    db.commit()
                db.rollback()
            db.add(Evaluation(evidence_id=answer_id))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
        with Session(engine) as db:
            assert service.get_task_conversation(db, **scope) == view
            assert db.get(Conversation, legacy).task_id is None
        # Disposable database only: structure round-trip is not a business restore procedure.
        migrate(raw, "downgrade", "b06d4e2f739c")
        assert "evidence_id" not in {c["name"] for c in inspect(engine).get_columns("messages")}
        migrate(raw, "upgrade", "head")
        migrate(raw, "check")
        with Session(engine) as db:
            assert db.get(Evidence, answer_id) is not None
            assert db.scalar(select(Evaluation).where(Evaluation.evidence_id == answer_id)) is not None
    finally:
        engine.dispose()
