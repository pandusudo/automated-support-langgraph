"""Explicit database release commands. Never invoked as a startup migration."""

import argparse
from pathlib import Path

from alembic import command
from alembic.config import Config
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import inspect, text
from sqlmodel import SQLModel

from config.db import engine
from config.settings import settings

BASELINE = "0001_baseline"
CURRENT_REVISION = "0006_clarification_turns"
BASELINE_TABLES = {
    "document",
    "documentembedding",
    "ticket",
    "delivery",
    "ticketoutcome",
}


def configuration() -> Config:
    return Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))


def migrate() -> None:
    # A session lock spans Alembic transactions and checkpoint autocommit DDL.
    with engine.connect() as lock:
        if not lock.execute(text("SELECT pg_try_advisory_lock(81720461)")).scalar():
            raise RuntimeError("Another migration is running")

        try:
            with engine.connect() as connection:
                connection.execute(text("SET lock_timeout = '5s'"))
                connection.execute(text("SET statement_timeout = '120s'"))
                connection.commit()
                config = configuration()
                config.attributes["connection"] = connection
                command.upgrade(config, "head")

            with PostgresSaver.from_conn_string(
                settings.database_url.get_secret_value()
            ) as saver:
                saver.setup()
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(81720461)"))


def adopt() -> None:
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import MetaData

    baseline_metadata = MetaData()

    for name in BASELINE_TABLES:
        SQLModel.metadata.tables[name].to_metadata(baseline_metadata)

    with engine.begin() as connection:
        if MigrationContext.configure(connection).get_current_revision() is not None:
            raise RuntimeError(
                "Database already versioned; use migrate instead of adopt"
            )

        inspector = inspect(connection)

        for name, table in baseline_metadata.tables.items():
            if name not in inspector.get_table_names():
                raise RuntimeError(f"Missing table: {name}")

            columns = {c["name"]: c for c in inspector.get_columns(name)}

            for column in table.columns:
                if column.name not in columns:
                    raise RuntimeError(f"Missing column: {name}.{column.name}")

        context = MigrationContext.configure(
            connection,
            opts={
                "include_object": lambda obj, name, type_, reflected, compare_to: (
                    not (reflected and compare_to is None)
                ),
                "compare_type": True,
            },
        )
        differences = compare_metadata(context, baseline_metadata)

        if differences:
            raise RuntimeError("Schema differs from baseline; inspect before adoption")

        config = configuration()
        config.attributes["connection"] = connection
        command.stamp(config, BASELINE)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["upgrade", "adopt", "status"])
    action = parser.parse_args().action

    if action == "upgrade":
        migrate()
    elif action == "adopt":
        adopt()
    else:
        command.current(configuration())


def check_schema() -> None:
    from alembic.migration import MigrationContext
    from langgraph.checkpoint.postgres.base import MIGRATIONS

    with engine.connect() as connection:
        revision = MigrationContext.configure(connection).get_current_revision()

        if revision != CURRENT_REVISION:
            raise RuntimeError(
                "Database schema incompatible; run the release migration command"
            )

        version = connection.execute(
            text("SELECT max(v) FROM checkpoint_migrations")
        ).scalar()

        if version != len(MIGRATIONS) - 1:
            raise RuntimeError(
                "Checkpoint schema incompatible; run the release migration command"
            )


if __name__ == "__main__":
    main()
