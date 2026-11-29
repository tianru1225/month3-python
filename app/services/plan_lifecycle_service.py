from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.evidence import Evidence
from app.models.learning_plan import LearningPlan
from app.models.learning_project import LearningProject
from app.models.learning_task import LearningTask, TaskPrerequisite, TaskStatus
from app.models.material import Material
from app.models.project_material import ProjectMaterialBinding
from app.models.replan import ReplanProposal
from app.repositories.learning_plan_repository import get_owned_plan
from app.repositories.learning_task_repository import add_edge, add_task, list_edges
from app.schemas.learning_plan import LearningPlanResponse
from app.schemas.learning_task import LearningTaskDetailResponse, LearningTaskResponse
from app.schemas.plan_lifecycle import GeneratedPlan, PlanPreview


def _error(code: str, message: str, status: int = 409) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _owned_locked_plan(
    db: Session, *, project_id: int, plan_id: int, user_id: int
) -> LearningPlan:
    _lock_project(db, project_id=project_id, user_id=user_id)
    plan = get_owned_plan(db, plan_id=plan_id, user_id=user_id, lock=True)
    if plan is None or plan.project_id != project_id:
        raise _error("PLAN_NOT_FOUND", "找不到此项目的学习计划", 404)
    return plan


def _lock_project(db: Session, *, project_id: int, user_id: int) -> None:
    project = db.scalar(select(LearningProject).where(
        LearningProject.id == project_id,
        LearningProject.user_id == user_id,
        LearningProject.deleted_at.is_(None),
    ).with_for_update().execution_options(populate_existing=True))
    if project is None:
        raise _error("PLAN_NOT_FOUND", "找不到此项目的学习计划", 404)


def _check_generation_idle(project_id: int) -> None:
    # Caller holds the project lock. Lazy import avoids a service import cycle.
    from app.services.plan_generation_jobs import require_generation_idle

    require_generation_idle(project_id)


def _preview(db: Session, plan: LearningPlan) -> PlanPreview:
    # Read stored timestamps consistently after create/replace (including SQLite tests).
    db.refresh(plan)
    tasks = list(db.scalars(
        select(LearningTask).where(LearningTask.plan_id == plan.id)
        .order_by(LearningTask.position, LearningTask.id)
        .execution_options(populate_existing=True)
    ))
    prerequisites: dict[int, list[int]] = {}
    for edge in list_edges(db, plan_id=plan.id):
        prerequisites.setdefault(edge.task_id, []).append(edge.prerequisite_task_id)
    result = PlanPreview(
        plan=LearningPlanResponse.model_validate(plan),
        tasks=[LearningTaskDetailResponse(
            **LearningTaskResponse.model_validate(task).model_dump(),
            prerequisite_task_ids=sorted(prerequisites.get(task.id, [])),
        ) for task in tasks],
        can_start=plan.locked_at is None and bool(tasks),
        adjustment_direction=(
            plan.content.get("adjustment_direction", "")
            if isinstance(plan.content.get("adjustment_direction", ""), str) else ""
        ),
    )
    return result


def get_preview(
    db: Session, *, project_id: int, plan_id: int, user_id: int
) -> PlanPreview:
    # The request dependency closes the read transaction immediately after response.
    plan = _owned_locked_plan(
        db, project_id=project_id, plan_id=plan_id, user_id=user_id,
    )
    return _preview(db, plan)


def _check_cleanup(db: Session, project_id: int) -> None:
    pending = db.scalar(
        select(Material.id)
        .join(ProjectMaterialBinding, ProjectMaterialBinding.material_id == Material.id)
        .where(
            ProjectMaterialBinding.project_id == project_id,
            Material.deletion_started_at.is_not(None),
        ).limit(1)
    )
    if pending is not None:
        raise _error("MATERIAL_CLEANUP_PENDING", "请先完成未结束的资料清理")


def start_learning(
    db: Session, *, project_id: int, plan_id: int, user_id: int,
) -> PlanPreview:
    try:
        plan = _owned_locked_plan(
            db, project_id=project_id, plan_id=plan_id, user_id=user_id,
        )
        current = _preview(db, plan)
        if plan.locked_at is None:
            _check_generation_idle(project_id)
            _check_cleanup(db, project_id)
            if not current.tasks:
                raise _error("PLAN_EMPTY", "计划还没有任务，暂时不能开始学习")
            plan.locked_at = datetime.now(timezone.utc)
            db.flush()
        # Read the stored timestamp back (SQLite and PostgreSQL differ in timezone handling).
        db.refresh(plan)
        # Already locked: repeated requests return the current fixed plan.
        result = _preview(db, plan)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def replace_generated_plan(
    db: Session, *, project_id: int, plan_id: int, user_id: int,
    generated: GeneratedPlan, commit: bool = True,
) -> PlanPreview:
    """Persist one completed result; never run the model while holding this lock."""
    try:
        # Revalidate even when an internal caller constructed/mutated a model object.
        payload = GeneratedPlan.model_validate(generated.model_dump())
        plan = _owned_locked_plan(
            db, project_id=project_id, plan_id=plan_id, user_id=user_id,
        )
        if plan.locked_at is not None:
            raise _error("PLAN_STARTED", "已经开始学习，不能重新生成整份计划")
        _check_cleanup(db, project_id)
        used = db.scalar(select(LearningTask.id).where(
            LearningTask.plan_id == plan.id,
            LearningTask.status != TaskStatus.DRAFT.value,
        ).limit(1))
        evidence = db.scalar(select(Evidence.id).where(
            Evidence.plan_id == plan.id,
        ).limit(1))
        proposal = db.scalar(select(ReplanProposal.id).where(
            ReplanProposal.base_plan_id == plan.id,
        ).limit(1))
        if used is not None or evidence is not None or proposal is not None:
            raise _error("PLAN_HAS_HISTORY", "计划已有学习或调整记录，不能覆盖")

        # One transaction: dependencies first; do not delete evidence or history.
        db.execute(delete(TaskPrerequisite).where(TaskPrerequisite.plan_id == plan.id))
        db.execute(delete(LearningTask).where(LearningTask.plan_id == plan.id))
        _write_result(db, plan, payload)
        result = _preview(db, plan)
        if commit:
            db.commit()
        return result
    except IntegrityError as exc:
        db.rollback()
        raise _error("PLAN_REPLACE_CONFLICT", "计划存在关联冲突，旧内容已保留") from exc
    except Exception:
        db.rollback()
        raise


def _write_result(db: Session, plan: LearningPlan, payload: GeneratedPlan) -> None:
    plan.content = {
        **payload.content, "adjustment_direction": payload.adjustment_direction,
    }
    plan.provider_name = payload.provider_name
    plan.model_name = payload.model_name
    plan.updated_at = datetime.now(timezone.utc)
    tasks_by_position: dict[int, LearningTask] = {}
    for task in sorted(payload.tasks, key=lambda item: item.position):
        tasks_by_position[task.position] = add_task(
            db, plan_id=plan.id,
            **task.model_dump(exclude={"prerequisite_positions"}),
        )
    for task in payload.tasks:
        for predecessor in task.prerequisite_positions:
            add_edge(
                db, plan_id=plan.id,
                task_id=tasks_by_position[task.position].id,
                prerequisite_task_id=tasks_by_position[predecessor].id,
            )
    db.flush()


def create_generated_plan(
    db: Session, *, project_id: int, user_id: int,
    generated: GeneratedPlan, commit: bool = True,
) -> PlanPreview:
    """Create the first complete plan; do not commit an empty placeholder."""
    try:
        payload = GeneratedPlan.model_validate(generated.model_dump())
        _lock_project(db, project_id=project_id, user_id=user_id)
        _check_cleanup(db, project_id)
        if db.scalar(select(LearningPlan.id).where(
            LearningPlan.project_id == project_id,
        )) is not None:
            raise _error("PLAN_CHANGED", "项目已生成计划，请重新读取后再尝试")
        plan = LearningPlan(project_id=project_id, content={})
        db.add(plan)
        db.flush()
        _write_result(db, plan, payload)
        result = _preview(db, plan)
        if commit:
            db.commit()
        return result
    except IntegrityError as exc:
        db.rollback()
        raise _error("PLAN_CREATE_CONFLICT", "计划保存冲突，本次结果未写入") from exc
    except Exception:
        db.rollback()
        raise