"""Application baseline after legacy upgrades 001 and 002."""

from pathlib import Path

from alembic import op
from sqlalchemy import inspect

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    existing = set(
        inspect(connection).get_table_names(
            schema=connection.exec_driver_sql("SELECT current_schema()").scalar_one()
        )
    )

    if existing & {
        "ticket",
        "document",
        "documentembedding",
        "delivery",
        "ticketoutcome",
    }:
        raise RuntimeError(
            "Existing application schema: verify and adopt baseline explicitly"
        )

    connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
    connection.exec_driver_sql((Path(__file__).parents[1] / "baseline.sql").read_text())


def downgrade():
    raise RuntimeError("Destructive baseline downgrade is disabled")
