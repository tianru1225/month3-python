from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint
from sqlalchemy import Index, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.conversation import Conversation


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Message(Base):
    __tablename__ = "messages"

    __table_args__ = (
        # 原有索引
        Index("ix_messages_conversation_id", "conversation_id"),

        Index(
            "ix_messages_conversation_created_at",
            "conversation_id",
            "created_at",
        ),

        # 新增：唯一约束
        UniqueConstraint(
            "conversation_id",
            "request_id",
            name="uq_messages_request",
        ),

        UniqueConstraint(
            "reply_to_id",
            name="uq_messages_reply",
        ),
        UniqueConstraint("evidence_id", name="uq_messages_evidence"),
        CheckConstraint(
            "evidence_id IS NULL OR (role = 'user' AND status = 'COMPLETE')",
            name="ck_messages_evidence_role",
        ),

        UniqueConstraint(
            "id",
            "conversation_id",
            name="uq_messages_id_conversation",
        ),

        # 新增：联合外键
        ForeignKeyConstraint(
            ["reply_to_id", "conversation_id"],
            ["messages.id", "messages.conversation_id"],
            name="fk_messages_reply_conversation",
        ),

        # 新增：检查约束
        CheckConstraint(
            "status IN ('PENDING','COMPLETE','FAILED')",
            name="ck_messages_status",
        ),

        CheckConstraint(
            "reply_to_id IS NULL OR (reply_to_id != id AND role = 'assistant')",
            name="ck_messages_reply",
        ),

        CheckConstraint(
            "request_id IS NULL OR (role = 'user' AND status = 'COMPLETE')",
            name="ck_messages_request",
        ),

        CheckConstraint(
            "status = 'COMPLETE' OR "
            "(role = 'assistant' AND reply_to_id IS NOT NULL)",
            name="ck_messages_pending_role",
        ),
    )

    # 原有字段
    id: Mapped[int] = mapped_column(
        primary_key=True,
        index=True,
    )

    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id"),
        nullable=False,
    )

    role: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    content: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
    )

    # 新增字段
    request_id: Mapped[str | None] = mapped_column(
        String(36),
        nullable=True,
    )

    reply_to_id: Mapped[int | None] = mapped_column(
        nullable=True,
    )

    evidence_id: Mapped[int | None] = mapped_column(
        ForeignKey("evidence.id", name="fk_messages_evidence"), nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        default="COMPLETE",
        server_default="COMPLETE",
        nullable=False,
    )

    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        server_default=func.now(),
        nullable=False,
    )

    # 修改：增加 foreign_keys
    conversation: Mapped["Conversation"] = relationship(
        back_populates="messages",
        foreign_keys=[conversation_id],
    )
