"""Record email threading metadata and ordered replies."""

import sqlalchemy as sa
from alembic import op

revision = "0005_email_threading"
down_revision = "0004_investigation_queue"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("delivery", sa.Column("message_id", sa.String()))
    op.create_unique_constraint("uq_delivery_message_id", "delivery", ["message_id"])
    op.add_column(
        "email_event",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("email_event", sa.Column("message_id", sa.String()))
    op.add_column("email_event", sa.Column("in_reply_to", sa.String()))
    op.add_column(
        "email_event",
        sa.Column(
            "sender_verified", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.create_unique_constraint(
        "uq_email_event_ticket_revision", "email_event", ["ticket_id", "revision"]
    )
    op.drop_constraint("email_event_ticket_id_key", "email_event", type_="unique")


def downgrade():
    raise RuntimeError("Destructive threading downgrade is disabled")
