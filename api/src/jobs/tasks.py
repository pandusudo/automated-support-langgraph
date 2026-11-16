"""Celery prefork entrypoint: each task owns its async runtime and resources."""

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from config.migrations import check_schema
from config.settings import settings
from graph.graph import build_graph
from jobs.celery_app import TASK, create_celery_app
from repositories.async_graph import (
    AsyncDocumentRepository,
    AsyncTicketRepository,
    create_graph_engine,
)
from repositories.email_events import EmailEventRepository
from services.email_processing import process_event
from services.errors import ApplicationError, ErrorKind
from utils.error_logging import error_details

logger = logging.getLogger(__name__)
app = create_celery_app()


@asynccontextmanager
async def runtime():
    await asyncio.to_thread(check_schema)
    engine = create_graph_engine(pool_size=settings.worker_db_pool_size, max_overflow=0)
    pool = AsyncConnectionPool(
        settings.database_url.get_secret_value(),
        min_size=1,
        max_size=settings.worker_checkpoint_pool_size,
        timeout=10,
        kwargs={
            "autocommit": True,
            "row_factory": dict_row,
            "prepare_threshold": 0 if settings.postgres_pooler_enabled else 5,
        },
        open=False,
    )

    try:
        await pool.open()
        await pool.wait()
        graph = build_graph(
            AsyncPostgresSaver(pool),
            AsyncTicketRepository(engine),
            document_repository=AsyncDocumentRepository(engine),
            async_mode=True,
        )
        yield EmailEventRepository(engine), graph
    finally:
        await pool.close()
        await engine.dispose()


async def execute_event(event_id: str):
    async with runtime() as (repository, graph):
        return await process_event(event_id, repository, graph)


@app.task(name=TASK, bind=True)
def process_email(self, event_id: str):
    started = time.monotonic()
    task_id = self.request.id
    status = "infrastructure_failure"
    logger.info(
        "Email task started event_id=%s task_id=%s pid=%s",
        event_id,
        task_id,
        os.getpid(),
    )

    try:
        status = asyncio.run(execute_event(event_id))

        return status
    except ApplicationError as error:
        if error.kind == ErrorKind.CONFLICT:
            # Another owner holds the ticket lock; recovery will inspect it later.
            status = "busy"

            return "busy"

        logger.error(
            "Email task unavailable event_id=%s details=%s",
            event_id,
            error_details(error),
        )

        raise RuntimeError("Email task unavailable") from None
    except Exception as error:
        logger.error(
            "Email task infrastructure failure event_id=%s details=%s",
            event_id,
            error_details(error),
        )

        raise RuntimeError("Email task infrastructure failure") from None
    finally:
        logger.info(
            "Email task finished event_id=%s task_id=%s pid=%s status=%s duration_ms=%s",
            event_id,
            task_id,
            os.getpid(),
            status,
            round((time.monotonic() - started) * 1000),
        )
