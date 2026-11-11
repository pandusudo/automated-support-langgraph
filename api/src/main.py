import asyncio
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from config.settings import settings
from errors import register_error_handlers
from graph.graph import build_graph
from repositories.async_graph import (
    AsyncDocumentRepository,
    AsyncTicketRepository,
    create_graph_engine,
)
from repositories.email_events import EmailEventRepository
from routers.documents import router as documents_router
from routers.health import router as health_router
from routers.tickets import router as tickets_router
from routers.webhooks import router as webhooks_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    kwargs = {"autocommit": True, "row_factory": dict_row}

    if settings.postgres_pooler_enabled:
        kwargs["prepare_threshold"] = 0

    pool: AsyncConnectionPool[AsyncConnection[dict[str, Any]]] = AsyncConnectionPool(
        settings.database_url.get_secret_value(),
        min_size=1,
        max_size=5,
        kwargs=kwargs,
        open=False,
    )
    graph_engine = create_graph_engine()

    try:
        await pool.open()
        await pool.wait()
        await asyncio.to_thread(on_startup)
        saver = AsyncPostgresSaver(pool)
        app.state.email_event_repository = EmailEventRepository(graph_engine)
        app.state.ticket_repository = AsyncTicketRepository(graph_engine)
        app.state.graph = build_graph(
            saver,
            ticket_repository=app.state.ticket_repository,
            async_mode=True,
            document_repository=AsyncDocumentRepository(graph_engine),
        )
        yield
    finally:
        await pool.close()
        await graph_engine.dispose()


app = FastAPI(lifespan=lifespan)
register_error_handlers(app)

app.include_router(health_router)
app.include_router(documents_router)
app.include_router(tickets_router)
app.include_router(webhooks_router)


def on_startup():
    from config.migrations import check_schema

    check_schema()
