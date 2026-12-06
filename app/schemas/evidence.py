from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


class EvidenceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text_content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20000)]


class EvidenceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    plan_id: int
    task_id: int
    attempt_number: int
    text_content: str
    submitted_by_user_id: int
    submitted_at: datetime
