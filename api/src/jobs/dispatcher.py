"""Publish committed outbox entries. Safe to repeat; duplicates are possible."""

import argparse
import logging
import signal
import threading

from config.db import engine
from jobs.celery_app import QUEUE, TASK, create_celery_app
from repositories.outbox import OutboxRepository

logger = logging.getLogger(__name__)


def dispatch_once(repository, publisher, limit: int = 20) -> tuple[int, int]:
    sent = failed = 0

    for _ in range(limit):
        row = repository.claim()

        if row is None:
            break

        try:
            publisher.send_task(
                TASK,
                kwargs={"event_id": row["event_id"]},
                task_id=row["task_id"],
                queue=QUEUE,
                ignore_result=True,
                retry=False,
            )
        except Exception:
            repository.finish(row, published=False)
            logger.warning("Outbox publish failed id=%s", row["id"])
            failed += 1
        else:
            repository.finish(row, published=True)
            sent += 1

    return sent, failed


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--once",
        action="store_true",
        help="Publish at most one batch; no worker is started",
    )
    mode.add_argument(
        "--loop", action="store_true", help="Continuously dispatch committed entries"
    )
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()

    if not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100")

    stopped = threading.Event()

    if args.loop:
        signal.signal(signal.SIGTERM, lambda *_: stopped.set())
        signal.signal(signal.SIGINT, lambda *_: stopped.set())

    app = create_celery_app()

    try:
        while True:
            try:
                sent, failed = dispatch_once(OutboxRepository(engine), app, args.limit)
                print(f"Published: {sent}; failed: {failed}", flush=True)
            except Exception:
                if args.once:
                    raise

                logger.error("Dispatcher database unavailable")

            if args.once or stopped.wait(2):
                break
    finally:
        app.close()

    if args.once and failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
