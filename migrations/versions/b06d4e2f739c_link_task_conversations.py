"""Link task conversations and persist recoverable question/reply exchanges."""
from alembic import op
import sqlalchemy as sa

revision = "b06d4e2f739c"
down_revision = "a95c3d1e628b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("task_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_conversations_task_id", "conversations", "learning_tasks", ["task_id"], ["id"])
    op.create_unique_constraint("uq_conversations_task_id", "conversations", ["task_id"])
    op.add_column("messages", sa.Column("request_id", sa.String(36), nullable=True))
    op.add_column("messages", sa.Column("reply_to_id", sa.Integer(), nullable=True))
    op.add_column("messages", sa.Column("status", sa.String(20), server_default="COMPLETE", nullable=False))
    op.add_column("messages", sa.Column("error_message", sa.Text(), nullable=True))
    op.add_column("messages", sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.execute("UPDATE messages SET updated_at = created_at")
    op.create_unique_constraint("uq_messages_request", "messages", ["conversation_id", "request_id"])
    op.create_unique_constraint("uq_messages_reply", "messages", ["reply_to_id"])
    op.create_unique_constraint("uq_messages_id_conversation", "messages", ["id", "conversation_id"])
    op.create_foreign_key("fk_messages_reply_conversation", "messages", "messages",
                          ["reply_to_id", "conversation_id"], ["id", "conversation_id"])
    op.create_check_constraint("ck_messages_status", "messages", "status IN ('PENDING','COMPLETE','FAILED')")
    op.create_check_constraint("ck_messages_reply", "messages", "reply_to_id IS NULL OR (reply_to_id != id AND role = 'assistant')")
    op.create_check_constraint("ck_messages_request", "messages", "request_id IS NULL OR (role = 'user' AND status = 'COMPLETE')")
    op.create_check_constraint("ck_messages_pending_role", "messages", "status = 'COMPLETE' OR (role = 'assistant' AND reply_to_id IS NOT NULL)")


def downgrade() -> None:
    for name in ("ck_messages_pending_role", "ck_messages_request", "ck_messages_reply", "ck_messages_status"):
        op.drop_constraint(name, "messages", type_="check")
    op.drop_constraint("fk_messages_reply_conversation", "messages", type_="foreignkey")
    for name in ("uq_messages_id_conversation", "uq_messages_reply", "uq_messages_request"):
        op.drop_constraint(name, "messages", type_="unique")
    for name in ("updated_at", "error_message", "status", "reply_to_id", "request_id"):
        op.drop_column("messages", name)
    op.drop_constraint("uq_conversations_task_id", "conversations", type_="unique")
    op.drop_constraint("fk_conversations_task_id", "conversations", type_="foreignkey")
    op.drop_column("conversations", "task_id")
