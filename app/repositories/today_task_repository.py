from datetime import date, datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, load_only

from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask, TaskPrerequisite, TaskStatus


def get_plan_for_project(
    db: Session, *, project_id: int, plan_id: int, user_id: int
) -> LearningPlan | None:
    statement = (
        select(LearningPlan)
        .join(LearningProject, LearningProject.id == LearningPlan.project_id)
        .where(
            LearningPlan.id == plan_id,
            LearningPlan.project_id == project_id,
            LearningPlan.locked_at.is_not(None),
            LearningProject.user_id == user_id,
            LearningProject.deleted_at.is_(None),
        )
    )
    return db.scalar(statement)


def list_tasks_for_date(
    db: Session, *, plan_id: int, target_date: date,
    start_utc: datetime, end_utc: datetime,
) -> list[LearningTask]:
    pending = and_(
        LearningTask.status != TaskStatus.PASSED.value,
        LearningTask.scheduled_date <= target_date,
    )
    completed = and_(
        LearningTask.status == TaskStatus.PASSED.value,
        LearningTask.completed_at >= start_utc,
        LearningTask.completed_at < end_utc,
    )
    statement = (
        select(LearningTask)
        .where(LearningTask.plan_id == plan_id, or_(pending, completed))
        .order_by(
            LearningTask.scheduled_date.asc().nulls_last(),
            LearningTask.position.asc(),
            LearningTask.id.asc(),
        )
    )
    return list(db.scalars(statement).all())


def list_prerequisite_states(
    db: Session, *, plan_id: int, task_id: int
) -> list[tuple[int, str]]:
    return prerequisite_states_by_task(
        db, plan_id=plan_id, task_ids=[task_id]
    ).get(task_id, [])


def prerequisite_states_by_task(
    db: Session, *, plan_id: int, task_ids: list[int]
) -> dict[int, list[tuple[int, str]]]:
    if not task_ids:
        return {}
    statement = (
        select(
            TaskPrerequisite.task_id,
            TaskPrerequisite.prerequisite_task_id,
            LearningTask.status,
        )
        .join(
            LearningTask,
            LearningTask.id == TaskPrerequisite.prerequisite_task_id,
        )
        .where(
            TaskPrerequisite.plan_id == plan_id,
            TaskPrerequisite.task_id.in_(task_ids),
            LearningTask.plan_id == plan_id,
        )
        .order_by(TaskPrerequisite.prerequisite_task_id.asc())
    )
    grouped: dict[int, list[tuple[int, str]]] = {}
    for task_id, prerequisite_id, status in db.execute(statement):
        grouped.setdefault(task_id, []).append((prerequisite_id, status))
    return grouped


def count_plan_progress(db: Session, *, plan_id: int) -> tuple[int, int]:
    total, passed = db.execute(
        select(
            func.count(LearningTask.id),
            func.count(LearningTask.id).filter(LearningTask.status == TaskStatus.PASSED.value),
        ).where(LearningTask.plan_id == plan_id)
    ).one()
    return total, passed


def list_progress_tasks(
    db: Session, *, plan_id: int, title: str, task_id: int | None,
    status: TaskStatus | None, after_position: int, limit: int,
) -> list[LearningTask]:
    # Within a fixed plan position is unique and does not change on grading.
    statement = (
        select(LearningTask)
        .options(load_only(LearningTask.id, LearningTask.position, LearningTask.title, LearningTask.status))
        .where(LearningTask.plan_id == plan_id, LearningTask.position > after_position)
    )
    if task_id is not None:
        statement = statement.where(LearningTask.id == task_id)
    if title:
        statement = statement.where(LearningTask.title.icontains(title, autoescape=True))
    if status is not None:
        statement = statement.where(LearningTask.status == status.value)
    return list(db.scalars(statement.order_by(LearningTask.position).limit(limit)))
