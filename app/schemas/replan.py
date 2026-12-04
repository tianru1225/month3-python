from datetime import date, datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.replan import ReplanProposalStatus


class TaskDateChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: int = Field(gt=0, strict=True)
    old_date: date | None
    new_date: date

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if self.old_date == self.new_date:
            raise ValueError("new_date must differ from old_date")
        return self


class PlanDiff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    changes: list[TaskDateChange] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def unique_tasks(self) -> Self:
        ids = [item.task_id for item in self.changes]
        if len(ids) != len(set(ids)):
            raise ValueError("each task may appear only once")
        return self


class ReplanProposalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    base_plan_id: int = Field(gt=0)
    trigger_code: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=5000)
    diff: PlanDiff


class ReplanProposalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    base_plan_id: int
    trigger_code: str
    reason: str
    diff: PlanDiff
    status: ReplanProposalStatus
    decided_at: datetime | None
    created_at: datetime