"""Stream only ordinary task questions. A text delta is never a saved answer."""
import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.message import Message
from app.repositories import task_conversation_repository as repo
from app.schemas.llm_stream import DoneEvent, ErrorEvent, TextDeltaEvent
from app.services import task_conversation_service as chat
from app.services.llm_service import stream_chat_with_llm

logger = logging.getLogger(__name__)
INTERRUPTED = "回答未完成，问题已保存，请重试这条回答。"


def stop_reply(
    db: Session,
    *,
    message_id: int,
    started_at: datetime,
    **scope
) -> None:

    """即使最初的生成请求由另一个 API 工作进程处理，也要能够准确识别本次需要停止的生成。"""

    try:
        task = chat._task(db, lock=True, **scope)

        conversation = repo.get_conversation(
            db,
            task_id=task.id,
            user_id=scope["user_id"]
        )

        latest = (
            repo.list_messages(
                db,
                conversation_id=conversation.id,
                limit=1
            )
            if conversation else []
        )

        if not latest or latest[0].id != message_id:
            raise chat._error(
                "REPLY_NOT_FOUND",
                "找不到当前回答。",
                404
            )

        question = repo.get_question(
            db,
            reply_id=message_id
        )

        if question is None or question.evidence_id is not None:
            raise chat._error(
                "NOT_QUESTION",
                "正式批改不能从这里停止。"
            )

        #停止请求只能停止当前这一次生成，不能误伤之后的重试，也不能覆盖已经完成的回答。
        repo.finish_reply(
            db,
            message_id=message_id,
            started_at=started_at.astimezone(timezone.utc),
            content="",
            error=chat.STOP_CODE
        )

        db.commit()

    except Exception:
        db.rollback()
        raise


def _save(db: Session, pending: chat.PendingReply, content: str, **scope) -> bool:
    try:
        chat._task(db, lock=True, **scope)
        updated = repo.finish_reply(db, message_id=pending.reply_id, started_at=pending.started_at,
                                    content=content, error=None if content else INTERRUPTED)
        db.commit()
        return updated
    except Exception:
        db.rollback()
        logger.exception("Could not finalize task reply %s", pending.reply_id)
        return False


def _active(db: Session, pending: chat.PendingReply) -> bool:
    # Some proxies keep the upstream connection open after the browser stops.
    try:
        row = db.get(Message, pending.reply_id, populate_existing=True)
        if not row or row.status != "PENDING":
            return False
        stamp = row.updated_at
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)) == pending.started_at
    finally:
        db.rollback()


async def events(db: Session, pending: chat.PendingReply | None, **scope) -> AsyncGenerator[str, None]:
    if pending is None:
        # Same request ID or an already completed retry. Read the existing result.
        yield '{"type":"sync"}\n'
        return

    parts: list[str] = []
    complete = False
    saved = False
    try:
        messages = chat._context(db, conversation_id=pending.conversation_id, **scope)
        db.rollback()
        yield json.dumps({"type": "started", "reply_id": pending.reply_id,
                          "started_at": pending.started_at.isoformat()}) + "\n"
        loop = asyncio.get_running_loop()
        deadline = loop.time() + chat.GENERATION_SECONDS
        next_check = loop.time() + 1
        async with aclosing(stream_chat_with_llm(messages)) as stream:
            while True:
                try:
                    # Timeout only the upstream read, never the caller consuming a yield.
                    async with asyncio.timeout_at(deadline):
                        event = await anext(stream)
                except StopAsyncIteration:
                    break
                if loop.time() >= next_check:
                    if not _active(db, pending):
                        break
                    next_check = loop.time() + 1
                if isinstance(event, TextDeltaEvent):
                    parts.append(event.text)
                    yield event.model_dump_json() + "\n"
                elif isinstance(event, DoneEvent):
                    complete = event.finish_reason == "stop" and bool("".join(parts).strip())
                    break
                elif isinstance(event, ErrorEvent):
                    break
    except (asyncio.CancelledError, GeneratorExit):
        complete = False
        raise
    except Exception:
        complete = False
        logger.warning("Incomplete task reply %s", pending.reply_id)
    finally:
        db.rollback()
        saved = _save(db, pending, "".join(parts) if complete else "", **scope)
    if complete and saved:
        yield DoneEvent(finish_reason="stop").model_dump_json() + "\n"
    else:
        yield ErrorEvent(code="TASK_REPLY_INCOMPLETE", message="请核对服务器上的回答状态。",
                         retryable=True).model_dump_json() + "\n"
