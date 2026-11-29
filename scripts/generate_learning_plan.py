import argparse
import asyncio
import json
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.db.session import SessionLocal
from app.models.user import User, UserStatus
from app.services.errors import LLMUpstreamError
from app.services.plan_generation_service import generate_project_plan


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a small real plan from one bound Markdown")
    parser.add_argument("--username", required=True)
    parser.add_argument("--project-id", required=True, type=int)
    parser.add_argument("--material-id", required=True, type=int)
    parser.add_argument("--adjustment", default="")
    parser.add_argument("--start-date", type=date.fromisoformat)
    parser.add_argument("--allow-model-call", action="store_true")
    args = parser.parse_args()
    if not args.allow_model_call:
        raise SystemExit("需要--allow-model-call：指定资料将发送到DashScope并产生调用费用")
    if args.project_id < 1 or args.material_id < 1:
        raise SystemExit("project-id和material-id必须为正整数")
    if not settings.dashscope_api_key.get_secret_value().strip():
        raise SystemExit("后端DASHSCOPE_API_KEY未配置，不会输出密钥")
    if not settings.qwen_model.strip():
        raise SystemExit("后端QWEN_MODEL未配置")
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == args.username))
        if user is None or user.status != UserStatus.ACTIVE.value:
            raise SystemExit("需要现有且有效的登录账号")
        user_id = user.id
    today = datetime.now(timezone(timedelta(hours=8))).date()
    try:
        result = asyncio.run(generate_project_plan(
            session_factory=SessionLocal, project_id=args.project_id,
            material_id=args.material_id, user_id=user_id,
            adjustment_direction=args.adjustment, start_date=args.start_date or today,
        ))
    except HTTPException as exc:
        print(json.dumps(exc.detail, ensure_ascii=False))
        raise SystemExit(1) from None
    except LLMUpstreamError as exc:
        print(json.dumps({"code": exc.code, "message": exc.public_message}, ensure_ascii=False))
        raise SystemExit(1) from None
    except TimeoutError:
        raise SystemExit("MODEL_DEADLINE_EXCEEDED：180秒总时限到达，本次未进入保存阶段") from None
    except ValidationError:
        raise SystemExit("GENERATION_VALIDATION_FAILED：输入或模型结果不符合约定，本次未保存") from None
    except SQLAlchemyError:
        raise SystemExit("DATABASE_OPERATION_FAILED：请重新查询计划确认结果；不要直接重复生成") from None
    print(json.dumps({
        "marker": "REAL_PLAN_GENERATION_OK",
        "project_id": result.plan.project_id, "plan_id": result.plan.id,
        "task_ids": [task.id for task in result.tasks],
        "task_titles": [task.title for task in result.tasks],
        "provider_name": result.plan.provider_name, "model_name": result.plan.model_name,
        "adjustment_direction": result.adjustment_direction,
        "repairs_used": result.plan.content["repairs_used"],
        "preview_path": f"/app/plan?project_id={result.plan.project_id}&plan_id={result.plan.id}",
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()