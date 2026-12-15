"""Link explicit answer messages to immutable evidence."""
from alembic import op
import sqlalchemy as sa

revision = "c17e5f3084ad"
down_revision = "b06d4e2f739c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("evidence_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_messages_evidence", "messages", "evidence", ["evidence_id"], ["id"])
    op.create_unique_constraint("uq_messages_evidence", "messages", ["evidence_id"])
    op.create_check_constraint("ck_messages_evidence_role", "messages",
        "evidence_id IS NULL OR (role = 'user' AND status = 'COMPLETE')")


def downgrade() -> None:
    op.drop_constraint("ck_messages_evidence_role", "messages", type_="check")
    op.drop_constraint("uq_messages_evidence", "messages", type_="unique")
    op.drop_constraint("fk_messages_evidence", "messages", type_="foreignkey")
    op.drop_column("messages", "evidence_id")
