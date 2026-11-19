"""Track confirmed clarification rounds and investigation revisions."""

import sqlalchemy as sa
from alembic import op

revision = "0006_clarification_turns"
down_revision = "0005_email_threading"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("delivery", sa.Column("clarification_fields", sa.JSON()))
    op.add_column("delivery", sa.Column("conversation_revision", sa.Integer()))
    op.add_column("delivery", sa.Column("sent_at", sa.DateTime(timezone=True)))
    op.add_column(
        "investigation_case",
        sa.Column("opened_revision", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade():
    raise RuntimeError("Destructive clarification downgrade is disabled")
