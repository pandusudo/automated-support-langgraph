from alembic import context
from sqlalchemy import create_engine, pool
from sqlmodel import SQLModel

import models  # noqa: F401 -- register application metadata
from config.settings import settings

config = context.config
target_metadata = SQLModel.metadata


def include_object(obj, name, type_, reflected, compare_to):
    if type_ == "table":
        return name in target_metadata.tables

    if type_ == "column" and reflected and compare_to is None:
        return False

    return True


def run(connection):
    external_transaction = connection.in_transaction()
    schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()

    if not external_transaction:
        connection.commit()

    context.configure(
        connection=connection,
        version_table_schema=schema,
        target_metadata=target_metadata,
        include_object=include_object,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(
        url=settings.database_url.get_secret_value(),
        target_metadata=target_metadata,
        literal_binds=True,
    )

    with context.begin_transaction():
        context.run_migrations()
elif config.attributes.get("connection") is not None:
    run(config.attributes["connection"])
else:
    engine = create_engine(
        settings.database_url.get_secret_value(), poolclass=pool.NullPool
    )

    with engine.connect() as connection:
        run(connection)
