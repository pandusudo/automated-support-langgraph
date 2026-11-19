"""HTTP providers for application-scoped ticket workflow dependencies."""

from typing import Annotated

from fastapi import Depends, Request

from graph.contracts.runtime import TicketWorkflow
from repositories.async_graph import AsyncTicketRepository
from repositories.email_events import EmailEventRepository


def get_graph(request: Request) -> TicketWorkflow:
    return request.app.state.graph


def get_ticket_repository(request: Request) -> AsyncTicketRepository:
    return request.app.state.ticket_repository


GraphDep = Annotated[TicketWorkflow, Depends(get_graph)]
TicketRepositoryDep = Annotated[AsyncTicketRepository, Depends(get_ticket_repository)]


def get_email_event_repository(request: Request) -> EmailEventRepository | None:
    return getattr(request.app.state, "email_event_repository", None)


EmailEventRepositoryDep = Annotated[
    EmailEventRepository | None, Depends(get_email_event_repository)
]
