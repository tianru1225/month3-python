import json
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.schemas.learning_plan import LearningPlanResponse, PlanCreate
from app.schemas.learning_task import LearningTaskCreate, LearningTaskDetailResponse
from app.schemas.project_material import ProjectMaterialResponse

Adjustment = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=2000)
]


class GeneratedTask(LearningTaskCreate):
    model_config = ConfigDict(extra="forbid")

    prerequisite_positions: list[int] = Field(default_factory=list, max_length=200)


class GeneratedPlan(PlanCreate):
    adjustment_direction: Adjustment = ""
    tasks: list[GeneratedTask] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def validate_graph(self) -> "GeneratedPlan":
        positions = [task.position for task in self.tasks]
        if sorted(positions) != list(range(1, len(self.tasks) + 1)):
            raise ValueError("task positions must be unique and continuous from 1")
        by_position = {task.position: task for task in self.tasks}
        for task in self.tasks:
            predecessors = task.prerequisite_positions
            if len(predecessors) != len(set(predecessors)):
                raise ValueError("duplicate prerequisite position")
            for position in predecessors:
                if position not in by_position or position >= task.position:
                    raise ValueError("generated prerequisites must appear before the task")
                earlier = by_position[position].scheduled_date
                if earlier and task.scheduled_date and earlier > task.scheduled_date:
                    raise ValueError("prerequisite cannot be scheduled after the task")
        # Validate JSON before any database mutation, including non-finite numbers.
        json.dumps(self.content, allow_nan=False)
        return self


class StartPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanPreview(BaseModel):
    plan: LearningPlanResponse
    tasks: list[LearningTaskDetailResponse]
    can_start: bool
    adjustment_direction: str

class GenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    material_id: int = Field(gt=0)
    adjustment_direction: Adjustment = ""
    initial: bool = False


class GenerationState(BaseModel):
    status: str = "idle"
    job_id: str | None = None
    message: str = ""


class ProjectPlanState(BaseModel):
    project_id: int
    preview: PlanPreview | None
    materials: list[ProjectMaterialResponse]
    generation: GenerationState