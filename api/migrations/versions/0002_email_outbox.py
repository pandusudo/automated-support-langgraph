"""Add inbound email events and transactional publication intent."""

import sqlalchemy as sa
from alembic import op

revision = "0002_email_outbox"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "email_event",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("ticket_id", sa.String(), nullable=False, unique=True),
        sa.Column("payload_hash", sa.String(), nullable=False),
        sa.Column("sender", sa.String(), nullable=False),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("body", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source", "event_id", name="uq_email_event_source_event"),
    )
    op.create_table(
        "email_outbox",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "event_id",
            sa.String(),
            sa.ForeignKey("email_event.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("task_id", sa.String(), nullable=False, unique=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", sa.String()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_email_outbox_pending",
        "email_outbox",
        ["published_at", "available_at", "lease_until"],
    )


def downgrade():
    raise RuntimeError("Destructive downgrade is disabled; preserve events and outbox")
