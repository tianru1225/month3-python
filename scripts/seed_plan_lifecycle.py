import argparse
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models.learning_project import LearningProject
from app.models.user import User, UserStatus
from app.repositories.learning_plan_repository import get_project_plan
from app.schemas.plan_lifecycle import GeneratedPlan
from app.services import plan_lifecycle_service as service

PREFIX = "[计划生命周期验收] "


def generated(adjustment: str) -> GeneratedPlan:
    today = datetime.now(timezone(timedelta(hours=8))).date()
    return GeneratedPlan(
        content={"lifecycle_fixture": True, "source_materials": []},
        adjustment_direction=adjustment,
        tasks=[{
            "position": 1, "scheduled_date": today,
            "title": "认识变量（验收用固定内容）",
            "objective": "用一句话解释变量，并给出一个赋值例子。",
            "instructions": "阅读步骤并完成简单练习。这不是模型生成的结果。",
            "steps": ["观察 name = '小明'", "把值改成另一个名字", "解释变量与值"],
            "estimated_minutes": 15, "deliverable": "一句解释和一行赋值代码",
            "acceptance_criteria": ["包含解释和赋值例子"],
        }, {
            "position": 2, "scheduled_date": today,
            "title": "尝试条件判断（验收用固定内容）",
            "objective": "理解条件成立和不成立时的不同结果。",
            "instructions": "先完成变量任务，再尝试判断。",
            "steps": ["设定一个分数", "比较分数是否达到60", "解释两个分支"],
            "estimated_minutes": 20, "deliverable": "一个条件判断例子",
            "acceptance_criteria": ["说明两个分支各在什么情况下执行"],
            "prerequisite_positions": [1],
        }],
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Create/replace clearly labelled lifecycle fixtures")
    parser.add_argument("action", choices=["create", "replace"])
    parser.add_argument("--username", required=True)
    parser.add_argument("--project-id", type=int)
    parser.add_argument("--adjustment", default="先讲例子，再做练习")
    args = parser.parse_args()
    payload = generated(args.adjustment)
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == args.username))
        if user is None or user.status != UserStatus.ACTIVE.value:
            raise SystemExit("Existing active user required")
        user_id = user.id
        if args.action == "create":
            if args.project_id is not None:
                raise SystemExit("create must not target an existing project")
            project = LearningProject(user_id=user_id, name=PREFIX + uuid4().hex[:8])
            db.add(project)
            db.commit()
            project_id = project.id
            print(f"CREATED_TEST_PROJECT={project_id}", flush=True)
            after = service.create_generated_plan(
                db, user_id=user_id, project_id=project_id,
                generated=payload,
            )
        else:
            project = db.scalar(select(LearningProject).where(
                LearningProject.id == args.project_id,
                LearningProject.user_id == user_id,
                LearningProject.deleted_at.is_(None),
            ))
            if project is None or not project.name.startswith(PREFIX):
                raise SystemExit("Only the named user's lifecycle fixture project is allowed")
            project_id = project.id
            plan = get_project_plan(db, project_id=project_id)
            if plan is None or plan.content.get("lifecycle_fixture") is not True:
                raise SystemExit("Fixture plan marker required")
            plan_id = plan.id
            service._lock_project(db, project_id=project_id, user_id=user_id)
            service._check_generation_idle(project_id)
            after = service.replace_generated_plan(
                db, user_id=user_id, project_id=project_id, plan_id=plan_id,
                generated=payload,
            )
        plan_id = after.plan.id
        print(json.dumps({
            "project_id": project_id, "plan_id": plan_id,
            "preview_path": f"/app/plan?project_id={project_id}&plan_id={plan_id}",
            "task_ids": [task.id for task in after.tasks],
            "adjustment_direction": after.adjustment_direction,
            "model_called": False,
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()