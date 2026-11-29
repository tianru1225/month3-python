import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.learning_plan import LearningPlan
from app.services import plan_lifecycle_service as lifecycle
from app.services.errors import LLMUpstreamError
from app.services.plan_generation_jobs import current_job_id
from app.services.plan_generation_service import generate_project_plan


def generate_plan_job(
    *, job_id: str, project_id: int, user_id: int, material_id: int,
    adjustment_direction: str, expected_plan_id: int | None,
    expected_source: dict[str, Any],
) -> dict[str, Any]:
    def guard(db: Session, source: dict[str, Any]) -> None:
        if current_job_id(project_id) != job_id:
            raise HTTPException(409, detail={"message": "旧生成请求已失效，本次结果未保存。"})
        if source != expected_source:
            raise HTTPException(409, detail={"message": "资料或绑定发生变化，请重新生成。"})
        plan = db.scalar(select(LearningPlan).where(LearningPlan.project_id == project_id))
        if (plan.id if plan else None) != expected_plan_id:
            raise HTTPException(409, detail={"message": "项目计划已变化，本次结果未保存。"})
        if plan:
            preview = lifecycle.get_preview(db, project_id=project_id, plan_id=plan.id, user_id=user_id)
            if preview.plan.locked_at is not None:
                raise HTTPException(409, detail={"message": "计划已开始，本次结果未保存。"})

    try:
        saved = asyncio.run(generate_project_plan(
            session_factory=SessionLocal, project_id=project_id, material_id=material_id,
            user_id=user_id, adjustment_direction=adjustment_direction,
            start_date=datetime.now(timezone(timedelta(hours=8))).date(), guard=guard,
        ))
        return {"status": "succeeded", "plan_id": saved.plan.id}
    except HTTPException as exc:
        detail: object = exc.detail
        message = detail.get("message") if isinstance(detail, dict) else None
        return {"status": "failed", "message": message or "生成条件已变化，请刷新核对。"}
    except LLMUpstreamError as exc:
        return {"status": "failed", "message": "模型调用失败，请稍后重试。", "code": exc.code}
    except TimeoutError:
        return {"status": "failed", "message": "模型生成超时，原计划保留，请稍后重试。"}
    except Exception:
        # Do not expose provider payloads, prompts, credentials or DB connection strings.
        return {"status": "failed", "message": "生成未确认成功，请先刷新核对计划再重试。"}