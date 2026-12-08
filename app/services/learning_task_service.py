from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.task_state import (
    InvalidTaskStatusTransition,
    require_task_status_transition,
)
from app.models.learning_plan import LearningPlan
from app.models.learning_task import (
    LearningTask,
    TaskPrerequisite,
    TaskStatus,
    utc_now,
)
from app.repositories.learning_task_repository import (
    add_edge,
    add_task,
    compare_and_set_task_status,
    get_edge,
    get_task,
    get_task_by_position,
    list_edges,
    list_prerequisite_ids,
    list_prerequisite_statuses,
    list_tasks,
)
from app.repositories.learning_plan_repository import get_owned_plan
from app.schemas.learning_task import LearningTaskCreate


def _error(code: str, message: str, status_code: int) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message},
    )


def _get_owned_plan_or_raise(
    db: Session, *, plan_id: int, user_id: int, lock: bool = False
) -> LearningPlan:
    plan = get_owned_plan(
        db,
        plan_id=plan_id,
        user_id=user_id,
        lock=lock,
    )
    if plan is None:
        raise _error(
            "PLAN_NOT_FOUND",
            "plan not found",
            status.HTTP_404_NOT_FOUND,
        )
    return plan


def _require_unstarted(plan: LearningPlan) -> None:
    if plan.locked_at is not None:
        raise _error(
            "PLAN_STARTED",
            "tasks cannot be changed after learning starts",
            status.HTTP_409_CONFLICT,
        )


def _require_started(plan: LearningPlan) -> None:
    if plan.locked_at is None:
        raise _error(
            "PLAN_NOT_STARTED",
            "task status can only change on the started plan",
            status.HTTP_409_CONFLICT,
        )


def create_task(
    db: Session,
    *,
    plan_id: int,
    user_id: int,
    payload: LearningTaskCreate,
) -> LearningTask:
    plan = _get_owned_plan_or_raise(
        db,
        plan_id=plan_id,
        user_id=user_id,
        lock=True,
    )
    _require_unstarted(plan)
    if (
        get_task_by_position(
            db,
            plan_id=plan_id,
            position=payload.position,
        )
        is not None
    ):
        raise _error(
            "TASK_POSITION_CONFLICT",
            "task position already exists in this plan",
            status.HTTP_409_CONFLICT,
        )
    try:
        task = add_task(
            db,
            plan_id=plan_id,
            position=payload.position,
            scheduled_date=payload.scheduled_date,
            title=payload.title,
            objective=payload.objective,
            instructions=payload.instructions,
            steps=payload.steps,
            estimated_minutes=payload.estimated_minutes,
            deliverable=payload.deliverable,
            acceptance_criteria=payload.acceptance_criteria,
        )
        db.commit()
        db.refresh(task)
        return task
    except Exception:
        db.rollback()
        raise


def list_plan_tasks(
    db: Session, *, plan_id: int, user_id: int
) -> list[LearningTask]:
    _get_owned_plan_or_raise(
        db,
        plan_id=plan_id,
        user_id=user_id,
    )
    return list_tasks(db, plan_id=plan_id)


def start_task_for_learning(
    db: Session, *, plan_id: int, task_id: int, user_id: int, commit: bool = True,
) -> LearningTask:
    """Use the existing state machine; its conversation can share this transaction."""
    try:
        plan = _get_owned_plan_or_raise(db, plan_id=plan_id, user_id=user_id, lock=True)
        _require_started(plan)
        task = get_task(db, plan_id=plan_id, task_id=task_id)
        if task is None:
            raise _error("LEARNING_TASK_NOT_FOUND", "learning task not found", 404)
        if task.status in ("DRAFT", "READY", "REVISION_REQUIRED"):
            states = list_prerequisite_statuses(db, plan_id=plan_id, task_id=task_id)
            if any(value != "PASSED" for value in states):
                raise _error("TASK_PREREQUISITES_INCOMPLETE", "请先完成前置任务。", 409)
            if task.status == "DRAFT":
                transition_task_status(db, plan_id=plan_id, task_id=task_id, user_id=user_id,
                                       target_status=TaskStatus.READY, commit=False)
            transition_task_status(db, plan_id=plan_id, task_id=task_id, user_id=user_id,
                                   target_status=TaskStatus.IN_PROGRESS, commit=False)
        # SUBMITTED/PASSED are opened for discussion without changing their result.
        if commit:
            db.commit()
        return task
    except Exception:
        db.rollback()
        raise


def _would_create_cycle(
    edges: list[TaskPrerequisite],
    *,
    task_id: int,
    prerequisite_task_id: int,
) -> bool:
    graph: dict[int, set[int]] = {}
    for edge in edges:
        graph.setdefault(edge.task_id, set()).add(edge.prerequisite_task_id)

    stack = [prerequisite_task_id]
    visited: set[int] = set()
    while stack:
        current = stack.pop()
        if current == task_id:
            return True
        if current in visited:
            continue
        visited.add(current)
        stack.extend(graph.get(current, set()))
    return False


def add_task_prerequisite(
    db: Session,
    *,
    plan_id: int,
    task_id: int,
    prerequisite_task_id: int,
    user_id: int,
) -> tuple[TaskPrerequisite, bool]:
    plan = _get_owned_plan_or_raise(
        db,
        plan_id=plan_id,
        user_id=user_id,
        lock=True,
    )
    _require_unstarted(plan)

    task = get_task(
        db,
        plan_id=plan_id,
        task_id=task_id,
    )
    prerequisite = get_task(
        db,
        plan_id=plan_id,
        task_id=prerequisite_task_id,
    )
    if task is None or prerequisite is None:
        raise _error(
            "LEARNING_TASK_NOT_FOUND",
            "learning task not found in this plan",
            status.HTTP_404_NOT_FOUND,
        )
    if task.id == prerequisite.id:
        raise _error(
            "TASK_PREREQUISITE_INVALID",
            "task cannot depend on itself",
            status.HTTP_400_BAD_REQUEST,
        )

    existing = get_edge(
        db,
        task_id=task.id,
        prerequisite_task_id=prerequisite.id,
    )
    if existing is not None:
        return existing, False

    if _would_create_cycle(
        list_edges(db, plan_id=plan_id),
        task_id=task.id,
        prerequisite_task_id=prerequisite.id,
    ):
        raise _error(
            "TASK_PREREQUISITE_CYCLE",
            "task prerequisite would create a cycle",
            status.HTTP_409_CONFLICT,
        )

    try:
        edge = add_edge(
            db,
            plan_id=plan_id,
            task_id=task.id,
            prerequisite_task_id=prerequisite.id,
        )
        db.commit()
        db.refresh(edge)
        return edge, True
    except Exception:
        db.rollback()
        raise


def get_task_prerequisite_ids(
    db: Session,
    *,
    plan_id: int,
    task_id: int,
    user_id: int,
) -> list[int]:
    _get_owned_plan_or_raise(
        db,
        plan_id=plan_id,
        user_id=user_id,
    )
    task = get_task(
        db,
        plan_id=plan_id,
        task_id=task_id,
    )
    if task is None:
        raise _error(
            "LEARNING_TASK_NOT_FOUND",
            "learning task not found in this plan",
            status.HTTP_404_NOT_FOUND,
        )
    return list_prerequisite_ids(db, task_id=task.id)


def transition_task_status(
    db: Session,
    *,
    plan_id: int,
    task_id: int,
    user_id: int,
    target_status: TaskStatus,
    commit: bool = True,
) -> LearningTask:
    plan = _get_owned_plan_or_raise(
        db,
        plan_id=plan_id,
        user_id=user_id,
        lock=True,
    )
    _require_started(plan)

    task = get_task(
        db,
        plan_id=plan_id,
        task_id=task_id,
    )
    if task is None:
        raise _error(
            "LEARNING_TASK_NOT_FOUND",
            "learning task not found in this plan",
            status.HTTP_404_NOT_FOUND,
        )

    current_status = TaskStatus(task.status)
    if current_status == target_status:
        return task

    try:
        require_task_status_transition(current_status, target_status)
    except InvalidTaskStatusTransition as exc:
        raise _error(
            "TASK_STATUS_TRANSITION_INVALID",
            str(exc),
            status.HTTP_409_CONFLICT,
        ) from exc

    if target_status == TaskStatus.READY:
        prerequisite_statuses = list_prerequisite_statuses(
            db,
            plan_id=plan_id,
            task_id=task.id,
        )
        if any(
            prerequisite_status != TaskStatus.PASSED.value
            for prerequisite_status in prerequisite_statuses
        ):
            raise _error(
                "TASK_PREREQUISITES_INCOMPLETE",
                "all task prerequisites must pass before the task is ready",
                status.HTTP_409_CONFLICT,
            )

    completed_at = utc_now() if target_status == TaskStatus.PASSED else None
    try:
        updated = compare_and_set_task_status(
            db,
            plan_id=plan_id,
            task_id=task.id,
            expected_status=current_status.value,
            target_status=target_status.value,
            completed_at=completed_at,
        )
        if not updated:
            db.rollback()
            raise _error(
                "TASK_STATUS_CONFLICT",
                "task status changed concurrently",
                status.HTTP_409_CONFLICT,
            )
        if commit:
            db.commit()
        else:
            db.flush()

    except HTTPException:
        raise
    except Exception:
        db.rollback()
        raise

    db.refresh(task)
    return task
