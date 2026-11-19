"""Recovery and operator actions never execute graph nodes themselves."""

from config.async_db import async_ticket_lock
from jobs.retry_policy import MAX_ATTEMPTS, retry_delay
from services.email_processing import checkpoint_revision, checkpoint_status
from services.errors import ApplicationError, ErrorKind


async def recover_event(event_id, repository, graph):
    event = await repository.get_internal(event_id)

    try:
        async with async_ticket_lock(event["ticket_id"]):
            if not await repository.is_stale(event_id):
                return "unchanged"

            event = await repository.get_internal(event_id)

            snapshot = await graph.aget_state(
                {"configurable": {"thread_id": event["ticket_id"]}}
            )
            revision = event.get("revision", 0)
            same_turn = (
                bool(snapshot.values) and checkpoint_revision(snapshot) == revision
            )

            if await repository.uncertain_delivery(event["ticket_id"]):
                if revision > checkpoint_revision(snapshot):
                    await repository.requeue(event_id, delay=retry_delay(1))

                    return "queued"

                status = "needs_reconciliation"
            elif same_turn and checkpoint_status(snapshot) != "processing":
                status = checkpoint_status(snapshot)
            elif event["attempts"] >= MAX_ATTEMPTS:
                status = "failed"
            else:
                delay = (
                    retry_delay(event["attempts"])
                    if event["status"] == "processing"
                    else 0
                )
                await repository.requeue(event_id, delay)

                return "queued"

            await repository.set_status(event_id, status)

            return status
    except ApplicationError as error:
        if error.kind == ErrorKind.CONFLICT:
            return "busy"

        raise


async def manual_retry(
    event_id, repository, graph, note: str, reset_attempts: bool = False
):
    event = await repository.get_internal(event_id)

    async with async_ticket_lock(event["ticket_id"]):
        event = await repository.get_internal(event_id)

        if event["status"] not in ("failed", "needs_reconciliation"):
            raise ApplicationError(
                ErrorKind.CONFLICT,
                "Only failed or reconciled events can be manually retried",
            )

        if await repository.uncertain_delivery(event["ticket_id"]):
            raise ApplicationError(
                ErrorKind.CONFLICT, "Resolve all delivery claims before retrying"
            )

        snapshot = await graph.aget_state(
            {"configurable": {"thread_id": event["ticket_id"]}}
        )

        if (
            snapshot.values
            and checkpoint_revision(snapshot) == event.get("revision", 0)
            and checkpoint_status(snapshot) != "processing"
        ):
            status = checkpoint_status(snapshot)
            await repository.set_status(event_id, status)

            return status

        if event["attempts"] >= MAX_ATTEMPTS and not reset_attempts:
            raise ApplicationError(
                ErrorKind.CONFLICT,
                "Attempt budget exhausted; explicitly pass --reset-attempts",
            )

        await repository.requeue(
            event_id,
            reset_attempts=reset_attempts,
            action="manual_retry_reset" if reset_attempts else "manual_retry",
            note=note,
        )

        return "queued"


async def expire_waiting_ticket(ticket_id: str, repository) -> bool:
    try:
        async with async_ticket_lock(ticket_id):
            return await repository.expire_clarification(ticket_id)
    except ApplicationError as error:
        if error.kind == ErrorKind.CONFLICT:
            return False

        raise


async def reconcile_delivery(
    event_id, repository, delivery_key: str, decision: str, note: str
):
    event = await repository.get_internal(event_id)

    async with async_ticket_lock(event["ticket_id"]):
        event = await repository.get_internal(event_id)
        await repository.reconcile(event, delivery_key, decision, note)
