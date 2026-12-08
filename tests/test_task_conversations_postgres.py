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
from app.models.learning_project import LearningProject
from app.models.learning_plan import LearningPlan
from app.models.learning_task import LearningTask
from app.models.message import Message
from app.models.user import User
from app.schemas.chat import ChatMessage, ChatResult
from app.schemas.task_conversation import TaskMessageCreate
from app.services import task_conversation_service as service
from tests.test_review_cleanup_postgres import migrate


def test_postgres_task_conversation_migration(monkeypatch):
    raw = os.getenv("TASK_CONVERSATION_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("requires isolated task_conversation_check PostgreSQL")
    url = make_url(raw)
    if (url.drivername != "postgresql+psycopg" or url.database != "task_conversation_check"
            or url.username != "conversation_check" or url.host != "127.0.0.1" or url.port != 5432):
        pytest.fail("refusing non-isolated database configuration")
    engine = create_engine(url)
    try:
        assert inspect(engine).get_table_names() == []
        migrate(raw, "upgrade", "a95c3d1e628b")
        now = datetime.now(timezone.utc)
        with Session(engine) as db:
            owner = User(username="conversation-fixture", password_hash="test-only")
            db.add(owner)
            db.flush()
            project = LearningProject(user_id=owner.id, name="Task conversation")
            db.add(project)
            db.flush()
            plan = LearningPlan(project_id=project.id, content={}, locked_at=now)
            db.add(plan)
            db.flush()
            task = LearningTask(plan_id=plan.id, position=1, title="Variables", objective="Learn variables",
                instructions="Explain", steps=["Try"], estimated_minutes=10, deliverable="Text", acceptance_criteria=["Explain"])
            db.add(task)
            db.commit()
            scope = dict(user_id=owner.id, project_id=project.id, plan_id=plan.id, task_id=task.id)
        old = MetaData()
        old.reflect(engine)
        with engine.begin() as conn:
            c = old.tables["conversations"]
            legacy_id = conn.execute(c.insert().values(user_id=scope["user_id"], created_at=now).returning(c.c.id)).scalar_one()
            conn.execute(old.tables["messages"].insert().values(conversation_id=legacy_id, role="user", content="Old free chat", created_at=now))
        migrate(raw, "upgrade", "head")
        migrate(raw, "check")
        inspector = inspect(engine)
        tables = set(inspector.get_table_names()) - {"alembic_version"}
        assert tables == set(Base.metadata.tables) and len(tables) == 17
        assert sum(len(inspector.get_columns(n)) for n in tables) == 141
        for name, table in Base.metadata.tables.items():
            assert {c["name"] for c in inspector.get_columns(name)} == set(table.columns.keys())
        async def reply(messages):
            return ChatResult(model="test-double", message=ChatMessage(role="assistant", content="Try an example."))
        monkeypatch.setattr(service, "chat_with_llm", reply)
        with Session(engine) as db:
            assert db.get(Conversation, legacy_id).task_id is None
            old_message = db.scalar(select(Message).where(Message.conversation_id == legacy_id))
            assert old_message.content == "Old free chat" and old_message.status == "COMPLETE"
            assert old_message.updated_at == now
            view = service.start_task_conversation(db, **scope)
            assert view.task.status.value == "IN_PROGRESS"
            result = asyncio.run(service.send_task_message(db, **scope,
                payload=TaskMessageCreate(request_id=uuid4(), content="How do variables work?")))
            assert result.messages[-1].status == "COMPLETE"
            db.add(Conversation(user_id=scope["user_id"], task_id=scope["task_id"]))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
            db.add(Message(conversation_id=legacy_id, role="assistant", content="Wrong task", reply_to_id=result.messages[0].id))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
            db.add(Message(conversation_id=view.conversation_id, role="user", content="Duplicate", request_id=result.messages[0].request_id))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
            db.add(Message(conversation_id=view.conversation_id, role="assistant", content="Duplicate reply", reply_to_id=result.messages[0].id))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
        with Session(engine) as db:
            restored = service.get_task_conversation(db, **scope)
            assert restored == result
    finally:
        engine.dispose()
