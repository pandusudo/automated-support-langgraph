"""Checkpoint-aware execution with a persistent retry budget and heartbeat."""

import asyncio
import logging
import time

from config.async_db import async_ticket_lock
from jobs.retry_policy import HEARTBEAT_SECONDS, MAX_ATTEMPTS, retry_delay, transient
from utils.error_logging import error_details

logger = logging.getLogger(__name__)
GRAPH_TIMEOUT_SECONDS = 500


def checkpoint_status(snapshot) -> str:
    if any(task.interrupts for task in snapshot.tasks):
        return "pending_review"

    if not snapshot.next and snapshot.values.get("status") in (
        "resolved",
        "auto_resolved",
        "out_of_scope",
        "closed",
        "escalated",
    ):
        return "completed"

    return "processing"


async def invoke_with_heartbeat(graph, initial, config, repository, event):
    async def heartbeat():
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            await repository.heartbeat(event["id"], event["run_token"])

    execution = asyncio.create_task(
        asyncio.wait_for(
            graph.ainvoke(initial, config, durability="sync"),
            timeout=GRAPH_TIMEOUT_SECONDS,
        )
    )
    pulse = asyncio.create_task(heartbeat())

    try:
        done, _ = await asyncio.wait(
            (execution, pulse), return_when=asyncio.FIRST_COMPLETED
        )

        if execution in done:
            return execution.result()

        pulse.result()  # Propagate heartbeat failures and stop executing without liveness.

        raise RuntimeError("Heartbeat ended unexpectedly")
    finally:
        for task in (execution, pulse):
            if not task.done():
                task.cancel()

        await asyncio.gather(execution, pulse, return_exceptions=True)


async def process_event(event_id, repository, graph):
    event = await repository.get_internal(event_id)

    async with async_ticket_lock(event["ticket_id"]):
        event = await repository.get_internal(event_id)

        if event["status"] in ("completed", "needs_reconciliation", "failed"):
            return event["status"]

        if event.get("revision", 0) > 0:
            await repository.complete_recorded_replies(
                event["ticket_id"], event["revision"]
            )

            return "completed"

        config = {"configurable": {"thread_id": event["ticket_id"]}}
        snapshot = await graph.aget_state(config)

        if await repository.uncertain_delivery(event["ticket_id"]):
            await repository.set_status(event_id, "needs_reconciliation")

            return "needs_reconciliation"

        if snapshot.values and checkpoint_status(snapshot) != "processing":
            status = checkpoint_status(snapshot)
            await repository.set_status(event_id, status)

            return status

        if not await repository.due(event_id):
            return "queued"

        attempt = await repository.begin_attempt(event_id)

        if attempt is None:
            if event["attempts"] >= MAX_ATTEMPTS:
                await repository.set_status(event_id, "failed")

                return "failed"

            return "queued"

        if await repository.uncertain_delivery(event["ticket_id"]):
            await repository.finish_attempt(
                event_id, attempt["run_token"], "needs_reconciliation"
            )

            return "needs_reconciliation"

        config["configurable"]["email_run_token"] = attempt["run_token"]
        config["configurable"]["email_event_id"] = event_id
        started = time.monotonic()
        logger.info(
            "Email graph started event_id=%s ticket_id=%s attempt=%s",
            event_id,
            event["ticket_id"],
            attempt["attempts"],
        )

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
            await invoke_with_heartbeat(graph, initial, config, repository, attempt)
            status = checkpoint_status(await graph.aget_state(config))

            if status == "processing":
                raise RuntimeError(
                    "Graph returned without a terminal outcome or interrupt"
                )
        except Exception as error:
            delay = None

            if await repository.uncertain_delivery(event["ticket_id"]):
                status = "needs_reconciliation"
            elif transient(error) and attempt["attempts"] < MAX_ATTEMPTS:
                status = "queued"
                delay = retry_delay(attempt["attempts"])
            else:
                status = "failed"

            logger.error(
                "Email graph failed event_id=%s ticket_id=%s status=%s attempt=%s retry_delay=%s duration_ms=%s details=%s",
                event_id,
                event["ticket_id"],
                status,
                attempt["attempts"],
                delay,
                round((time.monotonic() - started) * 1000),
                error_details(error),
            )
            await repository.finish_attempt(
                event_id, attempt["run_token"], status, type(error).__name__, delay
            )

            return status

        await repository.finish_attempt(event_id, attempt["run_token"], status)
        logger.info(
            "Email graph finished event_id=%s ticket_id=%s attempt=%s status=%s duration_ms=%s",
            event_id,
            event["ticket_id"],
            attempt["attempts"],
            status,
            round((time.monotonic() - started) * 1000),
        )

        return status
