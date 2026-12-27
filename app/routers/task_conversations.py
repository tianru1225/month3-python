from collections.abc import AsyncGenerator

from anyio import CancelScope
from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import StreamingResponse
from starlette.types import Send
from sqlalchemy.orm import Session

from app.deps.auth import get_current_user
from app.deps.db import get_db
from app.models.user import User
from app.schemas.task_conversation import EmptyAction, StopGeneration, TaskMessageCreate, TaskAnswerCreate
from app.schemas.task_conversation import TaskConversationList, TaskConversationResponse
from app.services import task_conversation_service as service
from app.services import task_stream_service as streaming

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


class TaskStream(StreamingResponse):
    def __init__(self, events: AsyncGenerator[str, None]):
        self.events = events
        super().__init__(events, media_type="application/x-ndjson",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            # A disconnect during ASGI send leaves the generator suspended at yield.
            with CancelScope(shield=True):
                await self.events.aclose()


@router.post("/tasks/{task_id}/messages/stream")
async def stream_message(project_id: int, plan_id: int, task_id: int, payload: TaskMessageCreate,
                         db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> TaskStream:
    scope = dict(project_id=project_id, plan_id=plan_id, task_id=task_id, user_id=user.id)
    pending = service.begin_message(db, payload=payload, answer=False, **scope)
    return TaskStream(streaming.events(db, pending, **scope))


@router.post("/tasks/{task_id}/messages/{message_id}/retry/stream")
async def stream_retry(project_id: int, plan_id: int, task_id: int, message_id: int, payload: EmptyAction,
                       db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> TaskStream:
    scope = dict(project_id=project_id, plan_id=plan_id, task_id=task_id, user_id=user.id)
    pending = service.begin_retry(db, message_id=message_id, ordinary_only=True, **scope)
    return TaskStream(streaming.events(db, pending, **scope))


@router.post("/tasks/{task_id}/messages/{message_id}/stop", status_code=204)
def stop_message(project_id: int, plan_id: int, task_id: int, message_id: int, payload: StopGeneration,
                 db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> Response:
    streaming.stop_reply(db, project_id=project_id, plan_id=plan_id, task_id=task_id, user_id=user.id,
                         message_id=message_id, started_at=payload.started_at)
    return Response(status_code=204)
