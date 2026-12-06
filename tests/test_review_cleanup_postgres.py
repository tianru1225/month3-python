import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import MetaData, create_engine, inspect, null, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError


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
        # This is a historical migration test: stop at A, independent of current ORM.
        migrate(raw, "upgrade", "f84b2c0d517a")
        inspector = inspect(engine)
        tables = set(inspector.get_table_names()) - {"alembic_version"}
        assert len(tables) == 17 and "audit_events" not in tables
        assert sum(len(inspector.get_columns(name)) for name in tables) == 150
        meta = MetaData()
        meta.reflect(engine)
        records, items, proposals = (meta.tables[name] for name in
            ("mastery_records", "review_items", "replan_proposals"))
        with engine.begin() as conn:
            record = conn.execute(select(records).where(records.c.id == record_id)).mappings().one()
            item = conn.execute(select(items).where(items.c.id == item_id)).mappings().one()
            assert (record["score_after"], record["level_after"], record["interval_days"]) == (20, "NOVICE", 7)
            assert item["last_record_id"] == record_id
            assert item["status"] == "COMPLETED" and item["last_reviewed_at"] == now
            assert item["next_review_at"] == now + timedelta(days=9)
            assert conn.execute(select(proposals)).first() is None
            for name in ("users", "evidence", "evaluations"):
                assert len(conn.execute(select(meta.tables[name])).all()) == 1
            proposal_id = conn.execute(proposals.insert().values(project_id=project, base_plan_id=plan,
                trigger_code="USER_REQUEST", reason="New fixture", diff={"changes": []},
                status="PENDING", created_at=now).returning(proposals.c.id)).scalar_one()
        invalid = [
            proposals.update().where(proposals.c.id == proposal_id).values(status="ACCEPTED"),
            items.update().where(items.c.id == item_id).values(last_reviewed_at=None),
            items.update().where(items.c.id == item_id).values(last_record_id=999999),
            records.update().where(records.c.id == record_id).values(score_after=101),
        ]
        for statement in invalid:
            with pytest.raises(IntegrityError), engine.begin() as conn:
                conn.execute(statement)
        with engine.begin() as conn:
            conn.execute(proposals.update().where(proposals.c.id == proposal_id).values(status="ACCEPTED", decided_at=now))
    finally:
        engine.dispose()
