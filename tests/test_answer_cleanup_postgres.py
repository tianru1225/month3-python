import os
from datetime import date

import pytest
from sqlalchemy import MetaData, create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.evaluation import Evaluation
from app.models.evidence import Evidence
from app.models.learning_task import LearningTask
from app.schemas.evidence import EvidenceCreate
from app.services.evidence_service import submit_evidence
from tests.test_review_cleanup_postgres import migrate, seed_old_schema


def test_answer_cleanup_postgres():
    raw = os.getenv("ANSWER_CLEANUP_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("requires isolated answer_cleanup_check PostgreSQL")
    url = make_url(raw)
    if (url.drivername != "postgresql+psycopg" or url.database != "answer_cleanup_check"
            or url.username != "answer_check" or url.host != "127.0.0.1" or url.port != 5432):
        pytest.fail("refusing non-isolated database configuration")
    engine = create_engine(url)
    try:
        assert inspect(engine).get_table_names() == [], "requires an empty disposable database"
        migrate(raw, "upgrade", "e73a1b9c406f")
        project_id, plan_id, _, _, now = seed_old_schema(engine)
        migrate(raw, "upgrade", "f84b2c0d517a")
        meta = MetaData()
        meta.reflect(engine)
        assert sum(len(t.columns) for n, t in meta.tables.items() if n != "alembic_version") == 150
        with engine.begin() as conn:
            user_id = conn.execute(select(meta.tables["users"].c.id)).scalar_one()
            task_id = conn.execute(select(meta.tables["learning_tasks"].c.id)).scalar_one()
            conn.execute(meta.tables["evidence"].insert().values(plan_id=plan_id, task_id=task_id,
                attempt_number=2, evidence_type="TEST_REPORT", source_kind="AUTOMATION",
                source_ref="test-only", text_content=None, test_report={"exit_code": 1},
                submitted_by_user_id=user_id, submitted_at=now))
            conn.execute(meta.tables["materials"].insert().values(user_id=user_id, name="Keep file pointer",
                description="Retired", updated_at=now, original_filename="notes.md",
                normalized_format="markdown", mime_type="text/markdown", size_bytes=10,
                content_hash="a" * 64, storage_object_key="fixture/notes.md", parse_status="READY",
                parser_name="markdown", parser_version="1", content_summary="Keep summary",
                source_metadata={}, uploaded_at=now))
            conversation = meta.tables["conversations"]
            conversation_id = conn.execute(conversation.insert().values(user_id=user_id,
                title="Retired title", created_at=now).returning(conversation.c.id)).scalar_one()
            conn.execute(meta.tables["messages"].insert().values(conversation_id=conversation_id,
                role="user", content="Keep conversation content", created_at=now))
            conn.execute(meta.tables["replan_proposals"].insert().values(project_id=project_id,
                base_plan_id=plan_id, trigger_code="FIXTURE", reason="Keep proposal",
                diff={"changes": []}, status="PENDING", created_at=now))
            conn.execute(meta.tables["learning_tasks"].insert().values(plan_id=plan_id, position=2,
                scheduled_date=date(2026, 12, 5), title="Untouched", objective="Keep",
                instructions="Keep", steps=["Keep"], estimated_minutes=10, deliverable="Text",
                acceptance_criteria=["Keep"], status="DRAFT", created_at=now))
            preserved = {}
            dropped = {"learning_projects": {"updated_at"}, "materials": {"description"},
                       "knowledge_nodes": {"updated_at"}, "conversations": {"title"}}
            for name in ("users", "learning_projects", "materials", "knowledge_nodes", "learning_plans",
                         "conversations", "messages", "replan_proposals"):
                cols = [c for c in meta.tables[name].c if c.name not in dropped.get(name, set())]
                preserved[name] = conn.execute(select(*cols).order_by(meta.tables[name].c.id)).all()
        # Historical B migration stays fixed even after newer conversation migrations.
        migrate(raw, "upgrade", "a95c3d1e628b")
        inspector = inspect(engine)
        tables = set(inspector.get_table_names()) - {"alembic_version"}
        assert len(tables) == 17 and "audit_events" not in tables
        assert sum(len(inspector.get_columns(n)) for n in tables) == 135
        assert {c["name"] for c in inspector.get_columns("evidence")} == {
            "id", "plan_id", "task_id", "attempt_number", "text_content", "submitted_by_user_id", "submitted_at"}
        assert {c["name"] for c in inspector.get_columns("evaluations")} == {
            "id", "evidence_id", "model_result", "final_decision", "finalized_at", "created_at"}
        after = MetaData()
        after.reflect(engine)
        with engine.connect() as conn:
            for name, rows in preserved.items():
                assert conn.execute(select(after.tables[name]).order_by(after.tables[name].c.id)).all() == rows
            for name in ("evidence", "evaluations", "mastery_records", "review_items"):
                assert conn.execute(select(after.tables[name])).all() == []
        with Session(engine) as db:
            task = db.get(LearningTask, task_id)
            assert task.status == "IN_PROGRESS" and task.completed_at is None
            assert db.scalar(select(LearningTask).where(LearningTask.position == 2)).status == "DRAFT"
            answer = submit_evidence(db, plan_id=plan_id, task_id=task_id, user_id=user_id,
                payload=EvidenceCreate(text_content="New answer after cleanup"))
            assert answer.attempt_number == 1
            # Historical fixture: do not call the removed non-empty auto-pass service.
            result = Evaluation(evidence_id=answer.id, model_result=None, final_decision="PASSED", finalized_at=now)
            db.add(result)
            task.status, task.completed_at = "PASSED", now
            db.commit()
            assert result.final_decision == "PASSED" and result.model_result is None
            assert db.scalar(text("SELECT model_result IS NULL FROM evaluations WHERE id=:id"), {"id": result.id})
            assert task.status == "PASSED" and task.completed_at is not None
            answer_id = answer.id
            # Unique attempt, task/plan FK and answer checks remain real PG constraints.
            for values in ({"attempt_number": 1}, {"plan_id": plan_id + 99999},
                           {"text_content": " "}, {"text_content": None}):
                fields = dict(plan_id=plan_id, task_id=task_id, attempt_number=2,
                              text_content="Another", submitted_by_user_id=user_id)
                fields.update(values)
                db.add(Evidence(**fields))
                with pytest.raises(IntegrityError):
                    db.commit()
                db.rollback()
            db.add(Evaluation(evidence_id=answer_id))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
            for field, value in (("final_decision", "UNKNOWN"), ("finalized_at", None)):
                setattr(result, field, value)
                with pytest.raises(IntegrityError):
                    db.commit()
                db.rollback()
    finally:
        engine.dispose()
