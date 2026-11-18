"""Native async database transport with existing repository transaction behavior."""

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import Session, select

from config.settings import settings
from models.investigations import InvestigationCase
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
    def __init__(self, engine, execution_token=None):
        super().__init__(engine, TicketRepository)
        self.execution_token = execution_token

    def fenced(self, token):
        return AsyncTicketRepository(self.engine, token)

    async def call(self, method, *args):
        if self.execution_token is None:
            return await super().call(method, *args)

        from models.email_events import EmailEvent
        from models.outcomes import Delivery

        async with self.engine.connect() as connection:

            def execute(sync_connection):
                with Session(bind=sync_connection) as session:
                    if method == "create":
                        ticket_id = args[0].ticket_id
                    elif method == "claim":
                        ticket_id = args[1]
                    elif method == "delivered":
                        delivery = session.get(Delivery, args[0])

                        if delivery is None:
                            raise RuntimeError("Missing delivery claim")

                        ticket_id = delivery.ticket_id
                    else:
                        ticket_id = args[0]

                    current = session.exec(
                        select(EmailEvent.run_token)
                        .where(EmailEvent.ticket_id == ticket_id)
                        .with_for_update()
                    ).one()

                    if current != self.execution_token:
                        raise RuntimeError("Refusing stale worker database write")

                    repo = TicketRepository(session)
                    repo.execution_token = self.execution_token

                    return getattr(repo, method)(*args)

            return await connection.run_sync(execute)

    async def create(self, ticket):
        return await self.call("create", ticket)

    async def handoff(self, ticket_id, reason):
        return await self.call("handoff", ticket_id, reason)

    async def open_investigation(
        self, ticket_id: str, investigation: InvestigationCase
    ) -> None:
        await self.call("open_investigation", ticket_id, investigation)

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


def create_graph_engine(*, pool_size: int = 5, max_overflow: int = 10):
    url = make_url(settings.database_url.get_secret_value()).set(
        drivername="postgresql+psycopg"
    )

    return create_async_engine(
        url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=10,
        connect_args={
            "connect_timeout": 5,
            "prepare_threshold": 0 if settings.postgres_pooler_enabled else 5,
        },
    )
