from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.deps.auth import get_current_user
from app.deps.db import get_db
from app.models.user import User
from app.schemas.task_conversation import EmptyAction, TaskMessageCreate, TaskAnswerCreate
from app.schemas.task_conversation import TaskConversationList, TaskConversationResponse
from app.services import task_conversation_service as service

router = APIRouter(prefix="/projects/{project_id}/plans/{plan_id}", tags=["task-conversations"])


@router.get("/task-conversations", response_model=TaskConversationList)
def list_conversations(project_id: int, plan_id: int, before_id: int | None = Query(None, gt=0),
                       db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return service.list_task_conversations(db, project_id=project_id, plan_id=plan_id, user_id=user.id, before_id=before_id)


@router.get("/tasks/{task_id}/conversation", response_model=TaskConversationResponse)
def get_conversation(project_id: int, plan_id: int, task_id: int, before_id: int | None = Query(None, gt=0),
                     db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return service.get_task_conversation(db, project_id=project_id, plan_id=plan_id, task_id=task_id, user_id=user.id, before_id=before_id)


@router.post("/tasks/{task_id}/start", response_model=TaskConversationResponse)
def start_task(project_id: int, plan_id: int, task_id: int, payload: EmptyAction,
               db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return service.start_task_conversation(db, project_id=project_id, plan_id=plan_id, task_id=task_id, user_id=user.id)


@router.post("/tasks/{task_id}/messages", response_model=TaskConversationResponse)
async def send_message(project_id: int, plan_id: int, task_id: int, payload: TaskMessageCreate,
                       db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return await service.send_task_message(db, project_id=project_id, plan_id=plan_id, task_id=task_id, user_id=user.id, payload=payload)


@router.post("/tasks/{task_id}/messages/{message_id}/retry", response_model=TaskConversationResponse)
async def retry_message(project_id: int, plan_id: int, task_id: int, message_id: int, payload: EmptyAction,
                        db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return await service.retry_task_message(db, project_id=project_id, plan_id=plan_id, task_id=task_id, user_id=user.id, message_id=message_id)


@router.post("/tasks/{task_id}/answers", response_model=TaskConversationResponse)
async def submit_answer(project_id: int, plan_id: int, task_id: int, payload: TaskAnswerCreate,
                        db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return await service.send_task_message(db, project_id=project_id, plan_id=plan_id, task_id=task_id,
                                          user_id=user.id, payload=payload, answer=True)
