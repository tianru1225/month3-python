import logging
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from redis import Redis
from redis.exceptions import RedisError
from rq import Queue
from rq.exceptions import NoSuchJobError
from rq.job import Job
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.session import SessionLocal
from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.material import Material, ParseStatus
from app.models.project_material import ProjectMaterialBinding
from app.repositories.project_material_repository import list_active_materials
from app.schemas.plan_lifecycle import GenerationRequest, GenerationState, ProjectPlanState
from app.schemas.project_material import ProjectMaterialResponse
from app.services import plan_lifecycle_service as lifecycle
from app.services.plan_generation_service import _read_source

logger = logging.getLogger("app.plan_generation")
connection = Redis(
    host=settings.redis_host, port=settings.redis_port, db=settings.redis_db,
    socket_connect_timeout=2, socket_timeout=2,
)
queue = Queue("default", connection=connection)
ACTIVE = {"queued", "started", "deferred", "scheduled"}


def pointer_key(project_id: int) -> str:
    return f"learning:plan-generation:{project_id}"


def current_job_id(project_id: int) -> str | None:
    value = connection.get(pointer_key(project_id))
    return value.decode() if isinstance(value, bytes) else str(value) if value is not None else None


def generation_state(project_id: int) -> GenerationState:
    try:
        job_id = current_job_id(project_id)
        if not job_id:
            return GenerationState()
        try:
            job = Job.fetch(job_id, connection=connection)
        except NoSuchJobError:
            return GenerationState(status="interrupted", job_id=job_id,
                                   message="生成记录已过期或未成功入队，请核对计划后手动重试。")
        raw = job.get_status(refresh=True)
        state = raw.value if hasattr(raw, "value") else str(raw)
        created = job.created_at
        if created and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if state in ACTIVE:
            if created and (datetime.now(timezone.utc) - created).total_seconds() > 600:
                return GenerationState(status="interrupted", job_id=job_id,
                                       message="生成等待已超时，请核对当前计划后手动重试。")
            return GenerationState(status=state, job_id=job_id,
                                   message="正在生成，完成前会保留原计划。" if state == "started" else "正在排队生成计划。")
        if state == "finished":
            result = job.result
            if isinstance(result, dict) and result.get("status") == "succeeded":
                return GenerationState(status="succeeded", job_id=job_id, message="计划已生成。")
            message = result.get("message") if isinstance(result, dict) else None
            return GenerationState(status="failed", job_id=job_id,
                                   message=message if isinstance(message, str) else "生成失败，请手动重试。")
        return GenerationState(status="failed", job_id=job_id,
                               message="后台任务未正常完成，请核对计划后手动重试。")
    except RedisError:
        return GenerationState(status="unavailable", message="生成服务暂不可用，已有计划仍可查看。")


def get_project_plan_state(db: Session, *, project_id: int, user_id: int) -> ProjectPlanState:
    lifecycle._lock_project(db, project_id=project_id, user_id=user_id)
    plan = db.scalar(select(LearningPlan).where(LearningPlan.project_id == project_id))
    preview = lifecycle.get_preview(db, project_id=project_id, plan_id=plan.id, user_id=user_id) if plan else None
    materials = [ProjectMaterialResponse(
        id=binding.id, project_id=project_id, material_id=material.id,
        bound_at=binding.bound_at, unbound_at=binding.unbound_at,
        name=material.name, original_filename=material.original_filename,
        parse_status=ParseStatus(material.parse_status), parse_error_code=material.parse_error_code,
        parse_error_message=material.parse_error_message,
    ) for binding, material in list_active_materials(db, project_id=project_id, user_id=user_id)]
    return ProjectPlanState(project_id=project_id, preview=preview, materials=materials,
                            generation=generation_state(project_id))


def require_generation_idle(project_id: int) -> None:
    state = generation_state(project_id)
    if state.status in ACTIVE:
        raise HTTPException(409, detail={"code": "GENERATION_BUSY", "message": "正在生成计划，请完成后再开始学习"})
    if state.status not in {"idle", "succeeded", "failed"}:
        raise HTTPException(503, detail={"code": "GENERATION_UNCONFIRMED", "message": "生成状态尚未确认，请刷新；记录中断时先手动重试生成"})


def enqueue_generation(
    db: Session, *, project_id: int, user_id: int, payload: GenerationRequest,
) -> GenerationState:
    try:
        # Material -> project lock order agrees with deletion and result persistence.
        source, _ = _read_source(db, project_id=project_id, material_id=payload.material_id, user_id=user_id)
        job_id = f"plan-{project_id}-{payload.request_id.hex}"
        previous_id = current_job_id(project_id)
        previous = generation_state(project_id)
        if previous.status == "unavailable":
            raise HTTPException(503, detail={"code": "GENERATION_UNAVAILABLE", "message": previous.message})
        if previous_id == job_id:
            try:
                prior = Job.fetch(job_id, connection=connection)
                expected = (payload.material_id, payload.adjustment_direction)
                actual = (prior.kwargs["material_id"], prior.kwargs["adjustment_direction"])
                if actual != expected:
                    raise HTTPException(409, detail={"code": "REQUEST_ID_REUSED", "message": "同一请求编号不能用于不同内容"})
            except NoSuchJobError:
                pass
            return previous
        plan = db.scalar(select(LearningPlan).where(LearningPlan.project_id == project_id))
        # Automatic attempts are once per project, never repeated by refresh/rebinding.
        if payload.initial and (plan is not None or previous_id is not None):
            return previous
        if previous.status in ACTIVE:
            raise HTTPException(409, detail={"code": "GENERATION_BUSY", "message": "已有生成请求，请等待结果"})
        if plan is not None:
            preview = lifecycle.get_preview(db, project_id=project_id, plan_id=plan.id, user_id=user_id)
            if preview.plan.locked_at is not None:
                raise HTTPException(409, detail={"code": "PLAN_STARTED", "message": "已经开始学习，不能整份重新生成"})
            if len(preview.tasks) > 6:
                raise HTTPException(422, detail={"code": "PLAN_TOO_LARGE", "message": "本阶段仅支持最多6项任务的计划"})
        if payload.initial:
            bindings = list_active_materials(db, project_id=project_id, user_id=user_id)
            if len(bindings) != 1 or bindings[0][1].id != payload.material_id:
                raise HTTPException(409, detail={"code": "SELECT_MATERIAL", "message": "请在计划预览中选择本次使用的资料"})
        if not settings.dashscope_api_key.get_secret_value().strip():
            raise HTTPException(503, detail={"code": "MODEL_NOT_CONFIGURED", "message": "模型服务尚未配置"})
        # Set first: enqueue failure leaves a visible interrupted marker, not an auto-retry loop.
        connection.set(pointer_key(project_id), job_id)
        queue.enqueue_call(
            func="app.tasks.plan_jobs.generate_plan_job", job_id=job_id,
            kwargs={
                "job_id": job_id, "project_id": project_id, "user_id": user_id,
                "material_id": payload.material_id,
                "adjustment_direction": payload.adjustment_direction,
                "expected_plan_id": plan.id if plan else None,
                "expected_source": source,
            },
            timeout=240, ttl=600, result_ttl=86400, failure_ttl=86400,
        )
        db.commit()
        return GenerationState(status="queued", job_id=job_id, message="生成请求已提交。")
    except RedisError as exc:
        db.rollback()
        raise HTTPException(503, detail={"code": "GENERATION_UNAVAILABLE", "message": "生成请求未确认，请刷新状态核对。"}) from exc
    finally:
        # No uncommitted domain writes belong to this dispatch operation.
        db.rollback()


def try_auto_generate(project_id: int, user_id: int) -> None:
    try:
        with SessionLocal() as db:
            if db.scalar(select(LearningPlan.id).where(LearningPlan.project_id == project_id)):
                return
            items = list_active_materials(db, project_id=project_id, user_id=user_id)
            if len(items) != 1 or items[0][1].parse_status != "READY":
                return
            material_id = items[0][1].id
            db.rollback()
            enqueue_generation(db, project_id=project_id, user_id=user_id, payload=GenerationRequest(
                request_id=uuid4(), material_id=material_id, initial=True,
            ))
    except Exception:
        # Parsing/binding is already committed; generation failure must not undo it.
        logger.warning("automatic plan dispatch unavailable for project %s", project_id)


def auto_generate_for_material(material_id: int) -> None:
    try:
        with SessionLocal() as db:
            projects = list(db.execute(select(LearningProject.id, LearningProject.user_id)
                .join(ProjectMaterialBinding, ProjectMaterialBinding.project_id == LearningProject.id)
                .join(Material, Material.id == ProjectMaterialBinding.material_id)
                .where(ProjectMaterialBinding.material_id == material_id,
                       ProjectMaterialBinding.unbound_at.is_(None), LearningProject.deleted_at.is_(None),
                       Material.user_id == LearningProject.user_id)).all())
        for project_id, user_id in projects:
            try_auto_generate(project_id, user_id)
    except Exception:
        logger.warning("automatic plan dispatch unavailable for material %s", material_id)