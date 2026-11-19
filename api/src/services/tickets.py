"""Ticket workflow operations independent of HTTP requests."""

import uuid
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import Command

from config.async_db import async_ticket_lock
from config.settings import settings
from graph.contracts.runtime import TicketWorkflow
from graph.nodes.handling import validate_email_body
from repositories.async_graph import AsyncTicketRepository
from repositories.email_events import EmailEventRepository
from schemas.tickets import ResumeRequest
from services.email_processing import checkpoint_revision
from services.errors import ApplicationError, ErrorKind


def config(ticket_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": ticket_id}}


async def pending(
    graph: TicketWorkflow,
    ticket_id: str,
    email_event_repository: EmailEventRepository | None = None,
) -> dict[str, Any]:
    snapshot = await graph.aget_state(config(ticket_id))

    if not snapshot.values:
        raise ApplicationError(ErrorKind.NOT_FOUND, "Ticket not found")

    for task in snapshot.tasks:
        for item in task.interrupts:
            payload = item.value
            draft_revision = checkpoint_revision(snapshot)

            if email_event_repository is not None:
                revision = await email_event_repository.current_revision(ticket_id)

                if revision > 0:
                    payload = {**payload, "conversation_revision": revision}

                if revision > draft_revision:
                    payload["stale"] = True

            return {
                "interrupt_id": item.id,
                "kind": payload["kind"],
                "payload": payload,
                "thread_id": ticket_id,
                "status": "pending_review",
                "draft_revision": draft_revision,
            }

    raise ApplicationError(ErrorKind.CONFLICT, "Ticket has no pending interrupt")


async def response(
    graph: TicketWorkflow, ticket_id: str, result: dict[str, Any]
) -> dict[str, Any]:
    if result.get("__interrupt__"):
        value = await pending(graph, ticket_id)

        return {**value, **value["payload"]}

    return {
        **{
            key: value
            for key, value in result.items()
            if not key.startswith("__")
            and key
            not in (
                "investigation_acknowledgment_body",
                "inbound_message_id",
                "clarification_body",
                "asked_clarification_fields",
            )
        },
        "thread_id": ticket_id,
    }


async def create_ticket(
    graph: TicketWorkflow, content: str, email: str
) -> dict[str, Any]:
    ticket_id = str(uuid.uuid4())

    async with async_ticket_lock(ticket_id):
        result = await graph.ainvoke(
            {
                "content": content,
                "email": email,
                "ticket_id": ticket_id,
            },
            config(ticket_id),
        )

    return await response(graph, ticket_id, result)


async def resume(
    graph: TicketWorkflow,
    ticket_repository: AsyncTicketRepository,
    ticket_id: str,
    payload: ResumeRequest,
    email_event_repository: EmailEventRepository | None = None,
) -> dict[str, Any]:
    decision: Any
    body: str | None

    async with async_ticket_lock(ticket_id):
        current = await pending(graph, ticket_id, email_event_repository)

        if (
            current["kind"] != payload.kind
            or current["interrupt_id"] != payload.interrupt_id
        ):
            raise ApplicationError(
                ErrorKind.CONFLICT, "Resume kind does not match pending interrupt"
            )

        abandons_response = (
            (payload.kind == "review" and payload.review.decision == "reject")
            or (payload.kind == "admin_compose" and payload.compose.mode == "close")
            or (
                payload.kind == "scope_review"
                and payload.review.decision == "out_of_scope"
            )
        )

        if current["payload"].get("stale") and not abandons_response:
            raise ApplicationError(
                ErrorKind.CONFLICT, "A newer customer reply supersedes this response"
            )

        if payload.kind == "scope_review":
            decision = payload.review
            body = None
        elif payload.kind == "review":
            decision = payload.review

            if decision.decision == "approve" and not current["payload"].get(
                "ai_response"
            ):
                raise ApplicationError(
                    ErrorKind.INVALID_INPUT, "Cannot approve without a draft"
                )

            body = (
                current["payload"].get("ai_response")
                if decision.decision == "approve"
                else decision.edited_body
                if decision.decision == "edit"
                else None
            )
        elif payload.kind == "admin_compose":
            decision = payload.compose
            body = decision.body if decision.mode == "manual" else None

            if decision.mode == "ai" and not settings.admin_draft_model.strip():
                raise ApplicationError(
                    ErrorKind.UNAVAILABLE,
                    "Configure ADMIN_DRAFT_MODEL before using AI composition",
                )
        else:
            decision = payload.review
            body = (
                current["payload"].get("ai_draft")
                if decision.action == "approve"
                else decision.body
                if decision.action == "edit"
                else None
            )

            if decision.action == "revise" and not settings.admin_draft_model.strip():
                raise ApplicationError(
                    ErrorKind.UNAVAILABLE,
                    "Configure ADMIN_DRAFT_MODEL before revising AI drafts",
                )

        if body is not None:
            try:
                validate_email_body(body)
            except ValueError as error:
                raise ApplicationError(ErrorKind.INVALID_INPUT, str(error)) from error

        resume_config = config(ticket_id)
        execution = None

        if email_event_repository is not None:
            execution = await email_event_repository.begin_resume(
                ticket_id, current["draft_revision"]
            )

        try:
            command: Command[Any] = Command(
                resume={payload.interrupt_id: decision.model_dump()}
            )

            if execution is not None:
                from services.email_processing import invoke_with_heartbeat

                resume_config.setdefault("configurable", {}).update(
                    email_run_token=execution["run_token"],
                    email_event_id=execution["id"],
                )
                result = await invoke_with_heartbeat(
                    graph, command, resume_config, email_event_repository, execution
                )
            else:
                result = await graph.ainvoke(command, resume_config)
        except Exception:
            if email_event_repository is not None:
                await email_event_repository.mark_ticket_failure(
                    ticket_id, current["draft_revision"]
                )

            raise

        if email_event_repository is not None:
            await email_event_repository.sync_ticket(
                ticket_id, await graph.aget_state(config(ticket_id))
            )

        return await response(graph, ticket_id, result)
