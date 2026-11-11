"""Persist bounded execution attempts, liveness, and operator recovery actions."""

import sqlalchemy as sa
from alembic import op

revision = "0003_email_recovery"
down_revision = "0002_email_outbox"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "email_event",
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("email_event", sa.Column("run_token", sa.String()))
    op.add_column("email_event", sa.Column("heartbeat_at", sa.DateTime(timezone=True)))
    op.add_column(
        "email_event", sa.Column("next_attempt_at", sa.DateTime(timezone=True))
    )
    op.add_column("email_event", sa.Column("last_error_type", sa.String()))
    op.add_column(
        "email_event",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.execute("UPDATE email_event SET attempts=1 WHERE status='processing'")
    op.create_index(
        "ix_email_event_recovery",
        "email_event",
        ["status", "heartbeat_at", "updated_at"],
    )
    op.create_table(
        "email_recovery_action",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "event_id", sa.String(), sa.ForeignKey("email_event.id"), nullable=False
        ),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("delivery_key", sa.String()),
        sa.Column("note", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_email_recovery_action_event_id", "email_recovery_action", ["event_id"]
    )


def downgrade():
    raise RuntimeError("Destructive recovery downgrade is disabled")
