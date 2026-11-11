"""One checkpoint-aware email execution. Scheduling/recovery policy comes later."""

import logging

from config.async_db import async_ticket_lock
from utils.error_logging import error_details

logger = logging.getLogger(__name__)


def checkpoint_status(snapshot) -> str:
    if any(task.interrupts for task in snapshot.tasks):
        return "pending_review"

    return "processing" if snapshot.next else "completed"


async def process_event(event_id, repository, graph):
    event = await repository.get_internal(event_id)

    async with async_ticket_lock(event["ticket_id"]):
        event = await repository.get_internal(event_id)

        if event["status"] in ("completed", "needs_reconciliation", "failed"):
            return event["status"]

        config = {"configurable": {"thread_id": event["ticket_id"]}}
        snapshot = await graph.aget_state(config)

        if snapshot.values and checkpoint_status(snapshot) != "processing":
            status = checkpoint_status(snapshot)
            await repository.set_status(event_id, status)

            return status

        await repository.set_status(event_id, "processing")

        try:
            initial = (
                None
                if snapshot.values
                else {
                    "ticket_id": event["ticket_id"],
                    "email": event["sender"],
                    "content": (event["subject"] + "\n\n" + event["body"]).strip(),
                }
            )
            await graph.ainvoke(initial, config)
            snapshot = await graph.aget_state(config)
            status = checkpoint_status(snapshot)
        except Exception as error:
            status = (
                "needs_reconciliation"
                if await repository.uncertain_delivery(event["ticket_id"])
                else "failed"
            )
            logger.error(
                "Email graph failed event_id=%s ticket_id=%s status=%s details=%s",
                event_id,
                event["ticket_id"],
                status,
                error_details(error),
            )

        await repository.set_status(event_id, status)

        return status
