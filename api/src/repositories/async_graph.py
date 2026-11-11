"""Native async database transport with existing repository transaction behavior."""

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import Session

from config.settings import settings
from repositories.documents import DocumentRepository
from repositories.tickets import TicketRepository


class AsyncRepository:
    def __init__(self, engine, repository_type):
        self.engine = engine
        self.repository_type = repository_type

    async def call(self, method, *args):
        async with self.engine.connect() as connection:

            def execute(sync_connection):
                with Session(bind=sync_connection) as session:
                    return getattr(self.repository_type(session), method)(*args)

            return await connection.run_sync(execute)


class AsyncTicketRepository(AsyncRepository):
    def __init__(self, engine):
        super().__init__(engine, TicketRepository)

    async def create(self, ticket):
        return await self.call("create", ticket)

    async def handoff(self, ticket_id, reason):
        return await self.call("handoff", ticket_id, reason)

    async def claim(self, key, ticket_id, body):
        return await self.call("claim", key, ticket_id, body)

    async def delivered(self, key):
        return await self.call("delivered", key)

    async def finalize(self, ticket_id, details):
        return await self.call("finalize", ticket_id, details)


class AsyncDocumentRepository(AsyncRepository):
    def __init__(self, engine):
        super().__init__(engine, DocumentRepository)

    async def search_knowledge(self, query, vector, limit):
        return await self.call("search_knowledge", query, vector, limit)


def create_graph_engine():
    url = make_url(settings.database_url.get_secret_value()).set(
        drivername="postgresql+psycopg"
    )

    return create_async_engine(
        url,
        connect_args={
            "connect_timeout": 5,
            "prepare_threshold": 0 if settings.postgres_pooler_enabled else 5,
        },
    )
