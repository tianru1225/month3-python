from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.evaluation import Evaluation
from app.models.evidence import Evidence
from app.services import evaluation_service as service
from tests.test_evidence import answer_context as answer_context, submit


def test_format_result_is_atomic_readonly_and_not_a_model_grade(db_session, answer_context):
    answer = submit(db_session, answer_context)
    result = service.evaluate_text_format(db_session, evidence_id=answer.id, user_id=answer_context[0].id)
    original_time = result.finalized_at
    assert result.final_decision == "PASSED" and result.model_result is None
    assert result.finalized_at is not None and answer_context[4].status == "PASSED"
    repeated = service.evaluate_text_format(db_session, evidence_id=answer.id, user_id=answer_context[0].id)
    assert repeated.id == result.id and repeated.finalized_at == original_time
    assert len(db_session.scalars(select(Evaluation)).all()) == 1
    assert service.get_evaluation(db_session, evaluation_id=result.id, user_id=answer_context[0].id).id == result.id


def test_finalization_failure_keeps_answer_and_retries(db_session, answer_context, monkeypatch):
    answer = submit(db_session, answer_context)
    def fail(*args, **kwargs):
        raise RuntimeError("transition failed")
    with monkeypatch.context() as patch:
        patch.setattr(service, "transition_task_status", fail)
        with pytest.raises(RuntimeError):
            service.evaluate_text_format(db_session, evidence_id=answer.id, user_id=answer_context[0].id)
    assert db_session.scalar(select(Evaluation)) is None
    assert db_session.get(Evidence, answer.id) is not None and answer_context[4].status == "SUBMITTED"
    assert service.evaluate_text_format(db_session, evidence_id=answer.id, user_id=answer_context[0].id).final_decision == "PASSED"


@pytest.mark.parametrize("case,code", [("other", 404), ("deleted", 404), ("unlocked", 409), ("state", 409), ("stale", 409)])
def test_evaluation_guards(db_session, answer_context, case, code):
    answer = submit(db_session, answer_context)
    owner, other, project, plan, task = answer_context
    user_id = owner.id
    if case == "other":
        user_id = other.id
    elif case == "deleted":
        project.deleted_at = datetime.now(timezone.utc)
    elif case == "unlocked":
        plan.locked_at = None
    elif case == "state":
        task.status = "IN_PROGRESS"
    else:
        db_session.add(Evidence(plan_id=plan.id, task_id=task.id, attempt_number=2,
            text_content="Newer", submitted_by_user_id=owner.id))
    db_session.commit()
    with pytest.raises(HTTPException) as error:
        service.evaluate_text_format(db_session, evidence_id=answer.id, user_id=user_id)
    assert error.value.status_code == code


def test_saved_result_permissions_and_database_constraints(db_session, answer_context):
    answer = submit(db_session, answer_context)
    owner, other, _, _, _ = answer_context
    result = service.evaluate_text_format(db_session, evidence_id=answer.id, user_id=owner.id)
    with pytest.raises(HTTPException) as error:
        service.get_evaluation(db_session, evaluation_id=result.id, user_id=other.id)
    assert error.value.status_code == 404
    for field, value in [("final_decision", "UNKNOWN"), ("finalized_at", None)]:
        setattr(result, field, value)
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()
    db_session.add(Evaluation(evidence_id=answer.id))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
