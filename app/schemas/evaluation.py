from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.evaluation import EvaluationDecision


class EvaluationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    evidence_id: int
    model_result: dict[str, object] | None
    final_decision: EvaluationDecision | None
    finalized_at: datetime | None
    created_at: datetime
