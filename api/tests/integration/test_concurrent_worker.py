import asyncio
import json
import os
import subprocess
import time
import uuid

import pytest
from langgraph.checkpoint.postgres import PostgresSaver
from pydantic import SecretStr
from redis import Redis
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_email_outbox import database as isolated_database  # noqa: F401
from test_email_outbox import payload

from config.settings import settings
from jobs import dispatcher
from jobs.celery_app import TASK, create_celery_app
from models.email_events import EmailEvent
from models.outcomes import Delivery
from models.tickets import Ticket
from repositories.email_events import EmailEventRepository
from repositories.outbox import OutboxRepository


@pytest.fixture
def database(isolated_database):  # noqa: F811 -- pytest fixture injection
    return isolated_database


@pytest.mark.skipif(
    os.environ.get("RUN_CELERY_INTEGRATION") != "1",
    reason="Set RUN_CELERY_INTEGRATION=1 with TEST_REDIS_URL",
)
def test_four_slots_overlap_and_isolate_failures_and_duplicates(
    database, tmp_path, monkeypatch
):
    url, kwargs, engine = database
    broker = os.environ["TEST_REDIS_URL"]
    worker_url = (
        make_url(url)
        .update_query_dict({"options": kwargs["options"]})
        .render_as_string(hide_password=False)
    )

    with PostgresSaver.from_conn_string(worker_url) as saver:
        saver.setup()

    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE concurrency_probe(ticket_id text PRIMARY KEY, pid integer NOT NULL)"
            )
        )
        conn.execute(text("CREATE TABLE concurrency_gate(released boolean NOT NULL)"))
        conn.execute(text("INSERT INTO concurrency_gate VALUES (false)"))
        conn.execute(
            text("CREATE TABLE concurrency_receipt(ticket_id text PRIMARY KEY)")
        )

    async def seed():
        async_engine = create_async_engine(
            make_url(worker_url).set(drivername="postgresql+psycopg")
        )

        try:
            repo = EmailEventRepository(async_engine)

            return [
                await repo.accept(
                    payload(
                        f"parallel-{i}", "FAIL_TEST" if i == 3 else f"private-body-{i}"
                    )
                )
                for i in range(4)
            ]
        finally:
            await async_engine.dispose()

    events = asyncio.run(seed())
    queue = "concurrent_test_" + uuid.uuid4().hex
    monkeypatch.setattr(settings, "celery_broker_url", SecretStr(broker))
    monkeypatch.setattr(dispatcher, "QUEUE", queue)
    publisher = create_celery_app()
    environment = os.environ.copy()
    environment.update(
        DATABASE_URL=worker_url,
        CELERY_BROKER_URL=broker,
        CELERY_WORKER_CONCURRENCY="4",
        WORKER_DB_POOL_SIZE="2",
        WORKER_CHECKPOINT_POOL_SIZE="2",
        PYTHONPATH="src:tests",
        OPENAI_API_KEY="",
        SMTP_HOST="",
        SMTP_FROM="",
    )
    logfile = tmp_path / "worker.log"

    def publish_duplicate():
        publisher.send_task(
            TASK, kwargs={"event_id": events[0]["id"]}, queue=queue, retry=False
        )

    # Adjacent duplicates must contend while the first execution holds its lock.
    publish_duplicate()
    publish_duplicate()
    assert dispatcher.dispatch_once(OutboxRepository(engine), publisher) == (4, 0)

    with logfile.open("w") as logs:
        worker = subprocess.Popen(
            [
                ".venv/bin/celery",
                "-A",
                "concurrent_worker_fixture:app",
                "worker",
                "--pool=prefork",
                "--queues=" + queue,
                "--hostname=" + queue + "@%h",
                "--loglevel=INFO",
            ],
            env=environment,
            stdout=logs,
            stderr=subprocess.STDOUT,
        )

    def wait_for(predicate):
        deadline = time.monotonic() + 45

        while time.monotonic() < deadline:
            if predicate():
                return

            if worker.poll() is not None:
                pytest.fail("Worker stopped: " + logfile.read_text()[-2000:])

            time.sleep(0.1)

        pytest.fail("Worker timed out: " + logfile.read_text()[-2000:])

    def all_started():
        with engine.connect() as conn:
            return (
                conn.execute(
                    text("SELECT count(DISTINCT pid) FROM concurrency_probe")
                ).scalar_one()
                == 4
            )

    def all_finished():
        with engine.connect() as conn:
            return (
                conn.execute(
                    select(func.count())
                    .select_from(EmailEvent)
                    .where(EmailEvent.status.in_(("completed", "failed")))
                ).scalar_one()
                == 4
            )

    def stats():
        result = subprocess.run(
            [".venv/bin/python", "-m", "jobs.recovery", "stats"],
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr

        return json.loads(result.stdout)

    try:
        wait_for(all_started)
        counts = stats()
        assert counts["events"]["processing"] == 4
        assert counts["outbox"]["unpublished"] == 0
        assert counts["stale_candidates"] == 0
        assert "status=busy" in logfile.read_text()

        with engine.begin() as conn:
            conn.execute(text("UPDATE concurrency_gate SET released=true"))

        wait_for(all_finished)

        with engine.connect() as conn:
            rows = conn.execute(
                select(EmailEvent.event_id, EmailEvent.status, EmailEvent.attempts)
            ).all()
            assert {row.event_id: row.status for row in rows} == {
                "parallel-0": "completed",
                "parallel-1": "completed",
                "parallel-2": "completed",
                "parallel-3": "failed",
            }
            assert all(row.attempts == 1 for row in rows)
            assert (
                conn.execute(select(func.count()).select_from(Ticket)).scalar_one() == 4
            )
            assert (
                conn.execute(
                    select(func.count())
                    .select_from(Delivery)
                    .where(Delivery.status == "sent")
                ).scalar_one()
                == 3
            )
            assert (
                conn.execute(
                    text("SELECT count(*) FROM concurrency_receipt")
                ).scalar_one()
                == 3
            )

        # Replaying completed events must not execute the graph or sender again.
        publish_duplicate()
        wait_for(lambda: logfile.read_text().count("Email task finished") >= 7)

        with engine.connect() as conn:
            assert (
                conn.execute(
                    text("SELECT count(*) FROM concurrency_probe")
                ).scalar_one()
                == 4
            )
            assert (
                conn.execute(
                    text("SELECT count(*) FROM concurrency_receipt")
                ).scalar_one()
                == 3
            )

        with PostgresSaver.from_conn_string(worker_url) as saver:
            for event in events:
                checkpoint = saver.get(
                    {"configurable": {"thread_id": event["ticket_id"]}}
                )
                assert checkpoint["channel_values"]["ticket_id"] == event["ticket_id"]
                assert event["body"] in checkpoint["channel_values"]["content"]

        counts = stats()
        assert counts["events"]["completed"] == 3
        assert counts["events"]["failed"] == 1
        log = logfile.read_text()
        assert "duration_ms=" in log
        assert "attempt=1" in log
        assert "private-failure-body-canary" not in log
        assert "private-body-" not in log
        assert "customer@example.com" not in log
    finally:
        worker.terminate()

        try:
            worker.wait(timeout=20)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait(timeout=5)

        publisher.close()

        with Redis.from_url(broker) as redis:
            redis.delete(queue, "_kombu.binding." + queue)
