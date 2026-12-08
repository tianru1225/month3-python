from datetime import datetime, timezone
from typing import TYPE_CHECKING

# 新增 UniqueConstraint
from sqlalchemy import DateTime, ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.message import Message


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Conversation(Base):
    __tablename__ = "conversations"

    __table_args__ = (
        Index("ix_conversations_user_id", "user_id"),
        Index("ix_conversations_user_id_created_at", "user_id", "created_at"),

        # 新增：一个任务最多对应一个会话
        UniqueConstraint("task_id", name="uq_conversations_task_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, index=True)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"),
        nullable=False,
    )

    # 新增：关联学习任务
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("learning_tasks.id"),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
    )

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        cascade="all,delete-orphan",

        # 新增：明确指定关联所使用的外键
        foreign_keys="Message.conversation_id",
    )