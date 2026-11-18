"""Persist cases requiring support, engineering, or security investigation."""

import sqlalchemy as sa
from alembic import op

revision = "0004_investigation_queue"
down_revision = "0003_email_recovery"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "investigation_case",
        sa.Column(
            "ticket_id",
            sa.String(),
            sa.ForeignKey("ticket.ticket_id"),
            primary_key=True,
        ),
        sa.Column("destination", sa.String(), nullable=False),
        sa.Column("reason_code", sa.String(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("assigned_to", sa.String()),
        sa.Column("close_reason", sa.String()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True)),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "destination IN ('support', 'engineering', 'security')",
            name="ck_investigation_destination",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'assigned', 'closed')",
            name="ck_investigation_status",
        ),
    )
    op.create_index(
        "ix_investigation_queue",
        "investigation_case",
        ["status", "destination", "created_at"],
    )


def downgrade():
    raise RuntimeError("Destructive investigation queue downgrade is disabled")
