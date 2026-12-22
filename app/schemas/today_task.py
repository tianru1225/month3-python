from datetime import date

from pydantic import BaseModel

from app.models.learning_task import TaskStatus
from app.schemas.learning_task import LearningTaskResponse


class PrerequisiteTaskStatus(BaseModel):
    task_id: int
    status: TaskStatus


class TodayTaskResponse(LearningTaskResponse):
    prerequisites: list[PrerequisiteTaskStatus]
    prerequisites_complete: bool


class TodayTasksResponse(BaseModel):
    project_id: int
    plan_id: int
    target_date: date
    tasks: list[TodayTaskResponse]


class ProgressTask(BaseModel):
    id: int
    position: int
    title: str
    status: TaskStatus
    prerequisites_complete: bool


class TaskProgressPage(BaseModel):
    project_id: int
    plan_id: int
    total: int
    passed: int
    items: list[ProgressTask]
    next_after_position: int | None