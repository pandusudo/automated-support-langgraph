import asyncio
import os
import subprocess
import time
import uuid

import pytest
from langgraph.checkpoint.postgres import PostgresSaver
from pydantic import SecretStr
from redis import Redis
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_email_outbox import database as isolated_database  # noqa: F401
from test_email_outbox import payload

from config.settings import settings
from jobs import dispatcher
from jobs.celery_app import create_celery_app
from models.email_events import EmailEvent, EmailOutbox, EmailRecoveryAction
from models.outcomes import Delivery
from models.tickets import Ticket
from repositories.email_events import EmailEventRepository
from repositories.outbox import OutboxRepository


@pytest.fixture
def database(isolated_database):  # noqa: F811 -- pytest injection
    return isolated_database


@pytest.mark.skipif(
    os.environ.get("RUN_CELERY_INTEGRATION") != "1",
    reason="Explicit subprocess fault injection opt-in required",
)
@pytest.mark.parametrize("fault", ["kill_graph", "kill_smtp", "lost_message"])
def test_real_worker_recovers_without_duplicate_smtp(
    database, tmp_path, monkeypatch, fault
):
    broker = os.environ["TEST_REDIS_URL"]
    url, kwargs, engine = database
    worker_url = (
        make_url(url)
        .update_query_dict({"options": kwargs["options"]})
        .render_as_string(hide_password=False)
    )

    with PostgresSaver.from_conn_string(worker_url) as saver:
        saver.setup()

    queue = "recovery_test_" + uuid.uuid4().hex
    monkeypatch.setattr(settings, "celery_broker_url", SecretStr(broker))
    monkeypatch.setattr(dispatcher, "QUEUE", queue)

    async def seed():
        async_engine = create_async_engine(
            make_url(worker_url).set(drivername="postgresql+psycopg")
        )

        try:
            return await EmailEventRepository(async_engine).accept(payload())
        finally:
            await async_engine.dispose()

    event = asyncio.run(seed())
    publisher = create_celery_app()
    redis = Redis.from_url(broker)
    assert dispatcher.dispatch_once(OutboxRepository(engine), publisher) == (1, 0)
    environment = os.environ.copy()
    environment.update(
        DATABASE_URL=worker_url,
        CELERY_BROKER_URL=broker,
        PYTHONPATH="src:tests",
        OPENAI_API_KEY="",
        SMTP_HOST="",
        SMTP_FROM="",
        WORKER_RECOVERY_FAULT=fault,
    )

    def cli(*args):
        result = subprocess.run(
            [".venv/bin/python", "-m", "jobs.recovery", *args],
            env=environment,
            capture_output=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr.decode()

        return result.stdout.decode()

    if fault == "lost_message":
        assert redis.llen(queue) == 1
        redis.delete(queue)  # Only the unique queue owned by this test.

        with engine.begin() as conn:
            conn.execute(
                update(EmailOutbox).values(
                    published_at=text("now() - interval '21 minutes'")
                )
            )

        assert "queued" in cli("recover", "--once")
        assert dispatcher.dispatch_once(OutboxRepository(engine), publisher) == (1, 0)

    logfile = tmp_path / "worker.log"

    with logfile.open("w") as logs:
        worker = subprocess.Popen(
            [
                ".venv/bin/celery",
                "-A",
                "recovery_worker_fixture:app",
                "worker",
                "--pool=prefork",
                "--concurrency=1",
                "--queues=" + queue,
                "--hostname=" + queue + "@%h",
                "--loglevel=WARNING",
            ],
            env=environment,
            stdout=logs,
            stderr=subprocess.STDOUT,
        )

    try:
        expected = "needs_reconciliation" if fault == "kill_smtp" else "completed"

        for _ in range(100):
            with engine.connect() as conn:
                status = conn.execute(select(EmailEvent.status)).scalar_one()

            if status == expected:
                break

            if worker.poll() is not None:
                pytest.fail(logfile.read_text()[-2000:])

            time.sleep(0.5)
        else:
            pytest.fail("Recovery timeout: " + logfile.read_text()[-2000:])

        with engine.connect() as conn:
            attempts = conn.execute(select(EmailEvent.attempts)).scalar_one()
            assert attempts == (2 if fault == "kill_graph" else 1)
            assert (
                conn.execute(select(func.count()).select_from(Ticket)).scalar_one() == 1
            )

        if fault == "kill_smtp":
            with engine.connect() as conn:
                key = conn.execute(select(Delivery.key)).scalar_one()
                assert conn.execute(select(Delivery.status)).scalar_one() == "claimed"

            assert "needs_reconciliation" in cli("inspect", event["event_id"])
            cli(
                "reconcile",
                event["event_id"],
                "--delivery-key",
                key,
                "--decision",
                "sent",
                "--note",
                "Verified fake SMTP acceptance marker",
            )
            assert "queued" in cli(
                "retry",
                event["event_id"],
                "--note",
                "Continue after verified fake delivery",
            )
            assert dispatcher.dispatch_once(OutboxRepository(engine), publisher) == (
                1,
                0,
            )

            for _ in range(60):
                with engine.connect() as conn:
                    if (
                        conn.execute(select(EmailEvent.status)).scalar_one()
                        == "completed"
                    ):
                        break

                time.sleep(0.5)
            else:
                pytest.fail(logfile.read_text()[-2000:])

            with engine.connect() as conn:
                assert (
                    conn.execute(
                        select(func.count())
                        .select_from(EmailRecoveryAction)
                        .where(EmailRecoveryAction.action == "fixture_smtp_accepted")
                    ).scalar_one()
                    == 1
                )
                assert conn.execute(select(Delivery.status)).scalar_one() == "sent"
    finally:
        worker.terminate()

        try:
            worker.wait(timeout=20)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait(timeout=5)

        publisher.close()
        redis.delete(queue, "_kombu.binding." + queue)
        redis.close()
