from typing import Annotated

from fastapi import APIRouter, Body, HTTPException

from routers.dependencies import EmailEventRepositoryDep, GraphDep, TicketRepositoryDep
from schemas.errors import ERROR_RESPONSES
from schemas.tickets import PendingResponse, ResumeRequest, TicketCreate, TicketResponse
from services import tickets

router = APIRouter(prefix="/tickets", tags=["tickets"], responses=ERROR_RESPONSES)


@router.post(
    "",
    status_code=201,
    response_model=TicketResponse,
    response_model_exclude_unset=True,
)
async def create_ticket(payload: TicketCreate, graph: GraphDep):
    return await tickets.create_ticket(graph, payload.content, str(payload.email))


@router.get("/{ticket_id}/pending", response_model=PendingResponse)
async def get_pending(
    ticket_id: str, graph: GraphDep, email_event_repository: EmailEventRepositoryDep
):
    return await tickets.pending(graph, ticket_id, email_event_repository)


@router.post(
    "/{ticket_id}/resume",
    response_model=TicketResponse,
    response_model_exclude_unset=True,
)
async def resume_ticket(
    ticket_id: str,
    payload: Annotated[ResumeRequest, Body()],
    graph: GraphDep,
    ticket_repository: TicketRepositoryDep,
    email_event_repository: EmailEventRepositoryDep,
):
    return await tickets.resume(
        graph, ticket_repository, ticket_id, payload, email_event_repository
    )


@router.post("/{ticket_id}/review", deprecated=True)
def review_ticket(ticket_id: str):
    raise HTTPException(410, "Use GET pending and POST resume with interrupt_id")
