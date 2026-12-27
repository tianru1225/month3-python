from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints

from app.schemas.today_task import TodayTaskResponse
from app.schemas.evidence import EvidenceResponse
from app.schemas.evaluation import EvaluationResponse


class EmptyAction(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskMessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID

    content: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=8000,
        ),
    ]


class StopGeneration(EmptyAction):
    started_at: AwareDatetime


class TaskMessageResponse(BaseModel):
    id: int
    role: str
    content: str
    request_id: str | None
    reply_to_id: int | None
    status: Literal["PENDING", "COMPLETE", "FAILED", "STOPPED"]
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    can_retry: bool
    evidence_id: int | None = None


class TaskAnswerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20000)]


class TaskConversationResponse(BaseModel):
    task: TodayTaskResponse
    conversation_id: int | None
    messages: list[TaskMessageResponse]
    next_before_id: int | None
    latest_evidence: EvidenceResponse | None = None
    latest_evaluation: EvaluationResponse | None = None


class TaskConversationItem(BaseModel):
    conversation_id: int
    task_id: int
    title: str
    status: str
    created_at: datetime


class TaskConversationList(BaseModel):
    items: list[TaskConversationItem]
    next_before_id: int | None
