from datetime import date, datetime, time, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.learning_task import LearningTask, TaskStatus
from app.repositories.today_task_repository import (
    count_plan_progress,
    get_plan_for_project,
    list_progress_tasks,
    list_tasks_for_date,
    prerequisite_states_by_task,
)
from app.schemas.today_task import (
    PrerequisiteTaskStatus,
    ProgressTask,
    TaskProgressPage,
    TodayTaskResponse,
    TodayTasksResponse,
)


# The plan generator also schedules by UTC+08:00.
LEARNING_TZ = timezone(timedelta(hours=8))


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={
            "code": "PLAN_NOT_FOUND",
            "message": "started plan not found",
        },
    )


def _to_response(
    task: LearningTask, states: list[PrerequisiteTaskStatus]
) -> TodayTaskResponse:
    return TodayTaskResponse(
        id=task.id,
        plan_id=task.plan_id,
        position=task.position,
        scheduled_date=task.scheduled_date,
        title=task.title,
        objective=task.objective,
        instructions=task.instructions,
        steps=task.steps,
        estimated_minutes=task.estimated_minutes,
        deliverable=task.deliverable,
        acceptance_criteria=task.acceptance_criteria,
        status=TaskStatus(task.status),
        created_at=task.created_at,
        completed_at=task.completed_at,
        prerequisites=states,
        prerequisites_complete=all(
            state.status is TaskStatus.PASSED for state in states
        ),
    )


def list_today_tasks_or_raise(
    db: Session,
    *,
    project_id: int,
    plan_id: int,
    user_id: int,
    target_date: date,
) -> TodayTasksResponse:
    plan = get_plan_for_project(
        db,
        project_id=project_id,
        plan_id=plan_id,
        user_id=user_id,
    )
    if plan is None:
        raise _not_found()

    if target_date in (date.min, date.max):
        raise HTTPException(status_code=422, detail="学习日期超出可查询范围")
    start_utc = datetime.combine(target_date, time.min, LEARNING_TZ).astimezone(timezone.utc)
    rows = list_tasks_for_date(
        db, plan_id=plan.id, target_date=target_date,
        start_utc=start_utc, end_utc=start_utc + timedelta(days=1),
    )
    prerequisites = prerequisite_states_by_task(
        db, plan_id=plan.id, task_ids=[task.id for task in rows]
    )
    tasks: list[TodayTaskResponse] = []
    for task in rows:
        states = [
            PrerequisiteTaskStatus(
                task_id=task_id,
                status=TaskStatus(raw_status),
            )
            for task_id, raw_status in prerequisites.get(task.id, [])
        ]
        tasks.append(_to_response(task, states))

    return TodayTasksResponse(
        project_id=project_id,
        plan_id=plan.id,
        target_date=target_date,
        tasks=tasks,
    )


def get_task_progress(
    db: Session, *, project_id: int, plan_id: int, user_id: int,
    title: str, task_id: int | None, task_status: TaskStatus | None,
    after_position: int, limit: int,
) -> TaskProgressPage:
    plan = get_plan_for_project(
        db, project_id=project_id, plan_id=plan_id, user_id=user_id,
    )
    if plan is None:
        raise _not_found()
    if "\x00" in title:
        raise HTTPException(status_code=422, detail="任务名称包含无效字符")
    total, passed = count_plan_progress(db, plan_id=plan.id)
    rows = list_progress_tasks(
        db, plan_id=plan.id, title=title.strip(), task_id=task_id,
        status=task_status, after_position=after_position, limit=limit + 1,
    )
    page = rows[:limit]
    dependencies = prerequisite_states_by_task(
        db, plan_id=plan.id, task_ids=[task.id for task in page],
    )
    return TaskProgressPage(
        project_id=project_id, plan_id=plan.id, total=total, passed=passed,
        items=[
            ProgressTask(
                id=task.id, position=task.position, title=task.title, status=TaskStatus(task.status),
                prerequisites_complete=all(
                    state == TaskStatus.PASSED.value for _, state in dependencies.get(task.id, [])
                ),
            )
            for task in page
        ],
        next_after_position=page[-1].position if len(rows) > limit else None,
    )
