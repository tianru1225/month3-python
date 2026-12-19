from datetime import date, datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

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
