from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.evaluation import Evaluation, EvaluationDecision
from app.models.evidence import Evidence
from app.models.knowledge import KnowledgeNode
from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask
from app.models.mastery import MasteryRecord, ReviewItem
from app.models.user import User
from app.schemas.mastery import MasteryApplyResponse
from app.services import mastery_service as service


NOW = datetime(2026, 12, 3, 8, tzinfo=timezone.utc)


def test_format_acceptance_cannot_create_mastery(db_session, context):
    result, _ = evaluation(db_session, context)
    result.model_result = None
    db_session.commit()
    with pytest.raises(HTTPException) as error:
        apply(db_session, context, result)
    assert error.value.detail["code"] == "MASTERY_REQUIRES_MODEL_GRADE"
    assert db_session.scalar(select(MasteryRecord)) is None


@pytest.fixture
def context(db_session):
    db = db_session
    owner = User(username="mastery-owner", password_hash="test-only")
    outsider = User(username="mastery-outsider", password_hash="test-only")
    db.add_all([owner, outsider])
    db.flush()
    project = LearningProject(user_id=owner.id, name="Mastery")
    db.add(project)
    db.flush()
    node = KnowledgeNode(project_id=project.id, title="Variables", description="Use variables", difficulty=1)
    other_node = KnowledgeNode(project_id=project.id, title="Loops", description="Use loops", difficulty=1)
    plan = LearningPlan(project_id=project.id, content={}, locked_at=NOW)
    db.add_all([node, other_node, plan])
    db.commit()
    return owner, outsider, project, node, other_node, plan


def evaluation(db, context, *, position=1, decision="PASSED", at=NOW, finalized=True):
    owner, _, _, _, _, plan = context
    task = LearningTask(
        plan_id=plan.id, position=position, title="Practice", objective="Explain variables",
        instructions="Write an explanation", steps=["Explain"], estimated_minutes=15,
        deliverable="Answer", acceptance_criteria=["Explain clearly"],
        status=decision if finalized else "SUBMITTED",
        completed_at=at if finalized and decision == "PASSED" else None,
    )
    db.add(task)
    db.flush()
    answer = Evidence(
        plan_id=plan.id, task_id=task.id, attempt_number=1,
        text_content="A named value", submitted_by_user_id=owner.id,
    )
    db.add(answer)
    db.flush()
    result = Evaluation(
        evidence_id=answer.id, model_result={"schema_version": "task-grade-v1", "fixture": True},
        final_decision=decision if finalized else None,
        finalized_at=at if finalized else None,
    )
    db.add(result)
    db.commit()
    return result, task


def apply(db, context, result, **overrides):
    owner, _, _, node, _, _ = context
    args = {"evaluation_id": result.id, "knowledge_node_id": node.id, "user_id": owner.id}
    args.update(overrides)
    return service.record_evaluation_mastery(db, **args)


@pytest.mark.parametrize("score,level", [(0, "NOVICE"), (39, "NOVICE"), (40, "DEVELOPING"), (69, "DEVELOPING"), (70, "PROFICIENT"), (89, "PROFICIENT"), (90, "MASTERED"), (100, "MASTERED")])
def test_levels(score, level):
    assert service.mastery_level_for_score(score).value == level


@pytest.mark.parametrize("score", [-1, 101])
def test_invalid_scores(score):
    with pytest.raises(ValueError):
        service.mastery_level_for_score(score)
    with pytest.raises(ValueError):
        service.calculate_mastery(score_before=score, decision=EvaluationDecision.PASSED)


def test_calculation_limits():
    assert service.calculate_mastery(score_before=95, decision=EvaluationDecision.PASSED)[::2] == (100, 7)
    assert service.calculate_mastery(score_before=5, decision=EvaluationDecision.REVISION_REQUIRED)[::2] == (0, 1)


def test_record_join_idempotency_and_refresh(db_session, context):
    owner, _, project, node, _, _ = context
    first, _ = evaluation(db_session, context)
    record, item, created = apply(db_session, context, first)
    assert created and record.score_after == 20
    response = MasteryApplyResponse(record=record, review_item=item, created=created).model_dump()
    assert response["review_item"]["mastery_score"] == 20
    assert response["review_item"]["interval_days"] == 7
    assert "calculation" not in response["record"] and "completed_at" not in response["review_item"]
    assert apply(db_session, context, first) == (record, item, False)
    service.complete_review_item(db_session, review_item_id=item.id, user_id=owner.id, completed_at=NOW)
    assert item.status == "COMPLETED" and item.review_count == 1
    assert service._as_utc(item.last_reviewed_at) == NOW
    with pytest.raises(HTTPException) as error:
        service.complete_review_item(db_session, review_item_id=item.id, user_id=owner.id)
    assert error.value.status_code == 409
    second, _ = evaluation(db_session, context, position=2, at=NOW + timedelta(days=1))
    next_record, refreshed, created = apply(db_session, context, second)
    assert created and refreshed.id == item.id and refreshed.last_record_id == next_record.id
    assert refreshed.mastery_score == 40 and refreshed.mastery_level == "DEVELOPING"
    assert refreshed.status == "PENDING" and refreshed.review_count == 1
    assert service._as_utc(refreshed.last_reviewed_at) == NOW
    # 当前实际安排可以和当时推荐不同，不能从推荐记录反推覆盖。
    refreshed.next_review_at = NOW + timedelta(days=20)
    db_session.commit()
    project_id, owner_id, node_id = project.id, owner.id, node.id
    db_session.expunge_all()
    items = service.list_review_items(db_session, project_id=project_id, user_id=owner_id)
    assert items[0].mastery_score == 40 and items[0].interval_days == 7
    assert service._as_utc(items[0].next_review_at) == NOW + timedelta(days=20)
    assert service.list_due_review_items(db_session, project_id=project_id, user_id=owner_id, now=NOW + timedelta(days=10)) == []
    assert len(service.list_due_review_items(db_session, project_id=project_id, user_id=owner_id, now=NOW + timedelta(days=21))) == 1
    assert len(service.get_mastery_history(db_session, project_id=project_id, knowledge_node_id=node_id, user_id=owner_id)) == 2


@pytest.mark.parametrize("case,code", [
    ("unstarted", "PLAN_NOT_STARTED"), ("unfinished", "MASTERY_REQUIRES_FINAL_EVALUATION"),
    ("task_mismatch", "MASTERY_TASK_DECISION_MISMATCH"), ("node_missing", "KNOWLEDGE_NODE_NOT_FOUND"),
    ("outsider", "EVALUATION_NOT_FOUND"), ("deleted", "EVALUATION_NOT_FOUND"),
])
def test_required_context(db_session, context, case, code):
    _, outsider, project, _, _, plan = context
    result, task = evaluation(db_session, context, finalized=case != "unfinished")
    args = {}
    if case == "unstarted":
        plan.locked_at = None
    elif case == "task_mismatch":
        task.status, task.completed_at = "REVISION_REQUIRED", None
    elif case == "node_missing":
        args["knowledge_node_id"] = 999999
    elif case == "outsider":
        args["user_id"] = outsider.id
    elif case == "deleted":
        project.deleted_at = NOW
    db_session.commit()
    with pytest.raises(HTTPException) as error:
        apply(db_session, context, result, **args)
    assert error.value.detail["code"] == code
    assert db_session.scalar(select(MasteryRecord)) is None


def test_node_conflict_and_out_of_order(db_session, context):
    first, _ = evaluation(db_session, context)
    apply(db_session, context, first)
    with pytest.raises(HTTPException) as error:
        apply(db_session, context, first, knowledge_node_id=context[4].id)
    assert error.value.detail["code"] == "MASTERY_EVALUATION_NODE_CONFLICT"
    older, _ = evaluation(db_session, context, position=2, at=NOW - timedelta(days=1))
    with pytest.raises(HTTPException) as error:
        apply(db_session, context, older)
    assert error.value.detail["code"] == "MASTERY_EVENT_OUT_OF_ORDER"


def test_review_and_history_ownership(db_session, context):
    _, outsider, project, node, _, _ = context
    result, _ = evaluation(db_session, context)
    _, item, _ = apply(db_session, context, result)
    calls = [
        lambda: service.get_mastery_history(db_session, project_id=project.id, knowledge_node_id=node.id, user_id=outsider.id),
        lambda: service.list_review_items(db_session, project_id=project.id, user_id=outsider.id),
        lambda: service.list_due_review_items(db_session, project_id=project.id, user_id=outsider.id),
        lambda: service.complete_review_item(db_session, review_item_id=item.id, user_id=outsider.id),
    ]
    for call in calls:
        with pytest.raises(HTTPException) as error:
            call()
        assert error.value.status_code == 404


def test_record_and_review_rollback(db_session, context, monkeypatch):
    result, _ = evaluation(db_session, context)

    def fail(*args, **kwargs):
        raise RuntimeError("review write failed")

    monkeypatch.setattr(service.repo, "create_review_item", fail)
    with pytest.raises(RuntimeError, match="review write failed"):
        apply(db_session, context, result)
    assert db_session.scalar(select(MasteryRecord)) is None
    assert db_session.scalar(select(ReviewItem)) is None


def test_complete_rollback(db_session, context, monkeypatch):
    result, _ = evaluation(db_session, context)
    _, item, _ = apply(db_session, context, result)

    def fail():
        raise RuntimeError("commit failed")

    monkeypatch.setattr(db_session, "commit", fail)
    with pytest.raises(RuntimeError, match="commit failed"):
        service.complete_review_item(db_session, review_item_id=item.id, user_id=context[0].id)
    db_session.refresh(item)
    assert item.status == "PENDING" and item.review_count == 0 and item.last_reviewed_at is None


def test_database_constraints(db_session, context):
    result, _ = evaluation(db_session, context)
    record, item, _ = apply(db_session, context, result)
    for obj, field, value in [
        (record, "score_after", 101), (record, "level_after", "UNKNOWN"),
        (record, "interval_days", 0), (record, "algorithm_version", " "),
        (item, "status", "COMPLETED"), (item, "review_count", -1),
    ]:
        setattr(obj, field, value)
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()
    duplicate = MasteryRecord(**{
        column.name: getattr(record, column.name) for column in MasteryRecord.__table__.columns if column.name != "id"
    })
    db_session.add(duplicate)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
