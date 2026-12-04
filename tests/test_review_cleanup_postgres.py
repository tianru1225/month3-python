import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import MetaData, create_engine, inspect, null, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.mastery import MasteryRecord, ReviewItem
from app.models.replan import ReplanProposal


def migrate(url: str, *args: str) -> None:
    env = dict(os.environ, DATABASE_URL=url)
    subprocess.run([sys.executable, "-m", "alembic", *args], env=env, check=True)


def seed_old_schema(engine):
    meta = MetaData()
    meta.reflect(engine)
    now = datetime(2026, 12, 3, 8, tzinfo=timezone.utc)
    with engine.begin() as conn:
        def add(table_name, **values):
            table = meta.tables[table_name]
            return conn.execute(table.insert().values(**values).returning(table.c.id)).scalar_one()

        user = add("users", username="cleanup-fixture", password_hash="test-only", status="ACTIVE", created_at=now)
        project = add("learning_projects", user_id=user, name="Preserved project", created_at=now, updated_at=now)
        node = add("knowledge_nodes", project_id=project, title="Variables", description="Use variables", difficulty=1, created_at=now, updated_at=now)
        plan = add("learning_plans", project_id=project, content={}, locked_at=now, created_at=now, updated_at=now)
        task = add("learning_tasks", plan_id=plan, position=1, scheduled_date=date(2026, 12, 3),
            title="Explain", objective="Explain variables", instructions="Write", steps=["Write"],
            estimated_minutes=15, deliverable="Answer", acceptance_criteria=["Explain"],
            status="PASSED", completed_at=now, created_at=now)
        evidence = add("evidence", plan_id=plan, task_id=task, attempt_number=1,
            evidence_type="TEXT_ANSWER", source_kind="USER", text_content="Named value",
            test_report=null(), submitted_by_user_id=user, submitted_at=now)
        evaluation = add("evaluations", evidence_id=evidence, rule_status="PASS", rule_result={},
            human_decision="PASSED", human_note="Test fixture", confirmed_by_user_id=user,
            confirmed_at=now, final_decision="PASSED", finalized_by_user_id=user,
            finalized_at=now, created_at=now)
        record = add("mastery_records", project_id=project, knowledge_node_id=node,
            evaluation_id=evaluation, score_before=0, score_after=20, level_after="NOVICE",
            decision="PASSED", interval_days=7, next_review_at=now + timedelta(days=7),
            algorithm_version="mastery-v1", calculation={"delta": 20}, reason="Test fixture", recorded_at=now)
        item = add("review_items", project_id=project, knowledge_node_id=node, last_record_id=record,
            mastery_score=20, mastery_level="NOVICE", status="COMPLETED", interval_days=7,
            next_review_at=now + timedelta(days=9), review_count=1, last_reviewed_at=now,
            completed_at=now, created_at=now, updated_at=now)
        proposal = add("replan_proposals", project_id=project, base_plan_id=plan,
            created_by_user_id=user, trigger_code="USER_REQUEST", reason="Old test proposal",
            proposed_content={}, diff={"added": []}, status="PENDING", created_at=now)
        add("audit_events", project_id=project, proposal_id=proposal, actor_user_id=user,
            event_type="PROPOSAL_CREATED", payload={}, created_at=now)
    return project, plan, record, item, now


def test_postgres_migration_and_constraints():
    raw = os.getenv("REVIEW_CLEANUP_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("requires isolated review_cleanup_check PostgreSQL")
    url = make_url(raw)
    if (url.drivername != "postgresql+psycopg" or url.database != "review_cleanup_check"
            or url.username != "review_check" or url.host != "127.0.0.1"
            or url.port != 5432):
        pytest.fail("refusing non-isolated database configuration")
    engine = create_engine(url)
    try:
        assert inspect(engine).get_table_names() == [], "test requires a fresh empty database"
        migrate(raw, "upgrade", "e73a1b9c406f")
        project, plan, record_id, item_id, now = seed_old_schema(engine)
        migrate(raw, "upgrade", "head")
        migrate(raw, "check")
        inspector = inspect(engine)
        tables = set(inspector.get_table_names()) - {"alembic_version"}
        assert tables == set(Base.metadata.tables) and len(tables) == 17
        assert sum(len(inspector.get_columns(name)) for name in tables) == 150
        for name, table in Base.metadata.tables.items():
            assert {c["name"] for c in inspector.get_columns(name)} == set(table.columns.keys())
        with Session(engine) as db:
            record = db.get(MasteryRecord, record_id)
            item = db.get(ReviewItem, item_id)
            assert record is not None and item is not None
            assert (item.mastery_score, item.mastery_level, item.interval_days) == (20, "NOVICE", 7)
            assert item.status == "COMPLETED" and item.last_reviewed_at == now
            assert item.next_review_at == now + timedelta(days=9)
            assert db.scalar(select(ReplanProposal)) is None
            assert db.scalar(text("SELECT count(*) FROM users")) == 1
            assert db.scalar(text("SELECT count(*) FROM evidence")) == 1
            assert db.scalar(text("SELECT count(*) FROM evaluations")) == 1
            # 新提案可保存，默认PENDING；决定时间约束仍生效。
            proposal = ReplanProposal(project_id=project, base_plan_id=plan,
                trigger_code="USER_REQUEST", reason="New fixture", diff={"changes": []})
            db.add(proposal)
            db.commit()
            proposal.status = "ACCEPTED"
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
            proposal.status, proposal.decided_at = "ACCEPTED", now
            db.commit()
            item.status, item.last_reviewed_at = "COMPLETED", None
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
            item.last_record_id = 999999
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
            record.score_after = 101
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
    finally:
        engine.dispose()