from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.conversation import Conversation
from app.models.learning_task import LearningTask
from app.models.message import Message


def get_conversation(db: Session, *, task_id: int, user_id: int) -> Conversation | None:
    return db.scalar(select(Conversation).where(Conversation.task_id == task_id, Conversation.user_id == user_id))


def add_conversation(db: Session, *, task_id: int, user_id: int) -> Conversation:
    row = Conversation(task_id=task_id, user_id=user_id)
    db.add(row)
    db.flush()
    return row


def list_conversations(db: Session, *, plan_id: int, user_id: int, before_id: int | None):
    statement = select(Conversation, LearningTask).join(LearningTask, LearningTask.id == Conversation.task_id).where(
        LearningTask.plan_id == plan_id, Conversation.user_id == user_id)
    if before_id is not None:
        statement = statement.where(Conversation.id < before_id)
    return list(db.execute(statement.order_by(Conversation.id.desc()).limit(51)))


def list_messages(db: Session, *, conversation_id: int, before_id: int | None = None, limit: int = 51) -> list[Message]:
    statement = select(Message).where(Message.conversation_id == conversation_id)
    if before_id is not None:
        statement = statement.where(Message.id < before_id)
    return list(db.scalars(statement.order_by(Message.id.desc()).limit(limit)))


def get_request(db: Session, *, conversation_id: int, request_id: str) -> Message | None:
    return db.scalar(select(Message).where(Message.conversation_id == conversation_id, Message.request_id == request_id))


def get_question(db: Session, *, reply_id: int) -> Message | None:
    reply = db.get(Message, reply_id)
    return db.get(Message, reply.reply_to_id) if reply and reply.reply_to_id else None


def add_exchange(db: Session, *, conversation_id: int, request_id: str, content: str,
                 now: datetime, evidence_id: int | None = None) -> Message:
    question = Message(conversation_id=conversation_id, role="user", content=content,
                       request_id=request_id, evidence_id=evidence_id)
    db.add(question)
    db.flush()
    reply = Message(conversation_id=conversation_id, role="assistant", content="", reply_to_id=question.id,
                    status="PENDING", updated_at=now)
    db.add(reply)
    db.flush()
    return reply


def restart_reply(db: Session, reply: Message, *, now: datetime) -> None:
    reply.status, reply.content, reply.error_message, reply.updated_at = "PENDING", "", None, now
    db.flush()


def finish_reply(db: Session, *, message_id: int, started_at: datetime, content: str, error: str | None) -> bool:
    result = db.execute(update(Message).where(Message.id == message_id, Message.status == "PENDING",
        Message.updated_at == started_at).values(content=content, status="FAILED" if error else "COMPLETE",
        error_message=error, updated_at=datetime.now(started_at.tzinfo)).returning(Message.id))
    return result.scalar_one_or_none() is not None
