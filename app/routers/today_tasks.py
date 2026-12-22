from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.deps.auth import get_current_user
from app.deps.db import get_db
from app.models.learning_task import TaskStatus
from app.models.user import User
from app.schemas.today_task import TaskProgressPage, TodayTasksResponse
from app.services.today_task_service import get_task_progress, list_today_tasks_or_raise

router = APIRouter(prefix="/projects", tags=["today-tasks"])


@router.get(
    "/{project_id}/plans/{plan_id}/today-tasks",
    response_model=TodayTasksResponse,
    summary="查询指定日期的学习任务",
)
def list_today_tasks(
    project_id: int,
    plan_id: int,
    target_date: date = Query(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TodayTasksResponse:
    return list_today_tasks_or_raise(
        db,
        project_id=project_id,
        plan_id=plan_id,
        user_id=current_user.id,
        target_date=target_date,
    )


@router.get(
    "/{project_id}/plans/{plan_id}/tasks",
    response_model=TaskProgressPage,
    summary="查询固定计划的整体进度和任务列表",
)
def list_progress_tasks(
    project_id: int,
    plan_id: int,
    title: str = Query("", max_length=160),
    task_id: int | None = Query(None, ge=1, le=2_147_483_647),
    status: TaskStatus | None = None,
    after_position: int = Query(0, ge=0, le=2_147_483_647),
    limit: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TaskProgressPage:
    return get_task_progress(
        db, project_id=project_id, plan_id=plan_id, user_id=current_user.id,
        title=title, task_id=task_id, task_status=status,
        after_position=after_position, limit=limit,
    )
