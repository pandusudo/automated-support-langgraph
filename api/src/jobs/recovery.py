"""Periodic recovery and explicit operator commands; no model/SMTP calls here."""

import argparse
import asyncio
import json
import logging
import signal

from jobs.tasks import runtime
from services.email_recovery import (
    expire_waiting_ticket,
    manual_retry,
    reconcile_delivery,
    recover_event,
)
from services.errors import ApplicationError
from utils.error_logging import error_details

logger = logging.getLogger(__name__)


async def recover_once(repository, graph) -> dict:
    counts: dict[str, int] = {}

    for event_id in await repository.stale_ids():
        try:
            status = await recover_event(event_id, repository, graph)
            counts[status] = counts.get(status, 0) + 1
        except Exception as error:
            logger.error(
                "Email recovery failed event_id=%s details=%s",
                event_id,
                error_details(error),
            )
            counts["errors"] = counts.get("errors", 0) + 1

    for ticket_id in await repository.expired_clarifications():
        try:
            if await expire_waiting_ticket(ticket_id, repository):
                counts["closed_no_reply"] = counts.get("closed_no_reply", 0) + 1
        except Exception as error:
            logger.error(
                "Clarification expiry failed ticket_id=%s details=%s",
                ticket_id,
                error_details(error),
            )
            counts["errors"] = counts.get("errors", 0) + 1

    return counts


async def execute(args):
    async with runtime() as (repository, graph):
        if args.command == "stats":
            print(json.dumps(await repository.operational_stats()))
        elif args.command == "inspect":
            event = await repository.get(args.event_id)
            deliveries = await repository.delivery_statuses(event["ticket_id"])
            print(
                json.dumps(
                    {
                        key: event[key]
                        for key in (
                            "id",
                            "event_id",
                            "ticket_id",
                            "status",
                            "attempts",
                            "last_error_type",
                            "heartbeat_at",
                            "next_attempt_at",
                        )
                    },
                    default=str,
                )
            )
            print(json.dumps({"deliveries": deliveries}))
        elif args.command == "replies":
            print(json.dumps(await repository.replies(args.ticket_id), default=str))
        elif args.command == "retry":
            event = await repository.get(args.event_id)
            print(
                await manual_retry(
                    event["id"], repository, graph, args.note, args.reset_attempts
                )
            )
        elif args.command == "reconcile":
            event = await repository.get(args.event_id)
            await reconcile_delivery(
                event["id"],
                repository,
                args.delivery_key,
                args.decision.replace("-", "_"),
                args.note,
            )
            print(
                "Delivery decision recorded; no email sent. Use retry explicitly to continue."
            )
        else:
            counts = await recover_once(repository, graph)
            print(json.dumps(counts), flush=True)

            return counts.get("errors", 0) == 0

    return True


async def run(args):
    stopped = asyncio.Event()

    if getattr(args, "loop", False):
        loop = asyncio.get_running_loop()

        for signum in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(signum, stopped.set)

    while True:
        try:
            success = await execute(args)
        except ApplicationError as error:
            logger.error("Recovery command rejected: %s", error.message)
            success = False
        except Exception as error:
            logger.error("Recovery command failed details=%s", error_details(error))
            success = False

        if not getattr(args, "loop", False):
            return 0 if success else 1

        try:
            await asyncio.wait_for(stopped.wait(), timeout=60)

            return 0
        except asyncio.TimeoutError:
            continue


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("stats", help="Durable workload counts; no email content")
    recover = commands.add_parser("recover")
    mode = recover.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", action="store_true")
    inspect = commands.add_parser("inspect")
    inspect.add_argument("event_id", help="Public webhook event ID")
    replies = commands.add_parser(
        "replies", help="Show linked customer replies for a ticket"
    )
    replies.add_argument("ticket_id")
    retry = commands.add_parser("retry")
    retry.add_argument("event_id")
    retry.add_argument(
        "--note",
        required=True,
        help="Operational evidence only; no secrets or email content",
    )
    retry.add_argument("--reset-attempts", action="store_true")
    reconcile = commands.add_parser("reconcile")
    reconcile.add_argument("event_id")
    reconcile.add_argument("--delivery-key", required=True)
    reconcile.add_argument("--decision", choices=("sent", "not-sent"), required=True)
    reconcile.add_argument(
        "--note",
        required=True,
        help="Evidence checked by operator; no secrets or email content",
    )
    args = parser.parse_args()

    if hasattr(args, "note") and not 1 <= len(args.note.strip()) <= 500:
        parser.error("--note must contain 1 to 500 characters")

    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
