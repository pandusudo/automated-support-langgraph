import asyncio
import os
import subprocess
import time
import uuid

import pytest
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from test_email_outbox import database as isolated_database  # noqa: F401 -- shared isolated schema fixture
from test_email_outbox import payload

from models.email_events import EmailEvent
from repositories.email_events import EmailEventRepository
from repositories.outbox import OutboxRepository


@pytest.mark.skipif(
    os.environ.get("RUN_CELERY_INTEGRATION") != "1",
    reason="Set RUN_CELERY_INTEGRATION=1 with TEST_REDIS_URL for subprocess test",
)
def test_prefork_worker_processes_backlog_and_releases_review_slot(
    database, tmp_path, monkeypatch
):
    from pydantic import SecretStr
    from redis import Redis

    from config.settings import settings
    from jobs import dispatcher
    from jobs.celery_app import create_celery_app

    broker = os.environ["TEST_REDIS_URL"]
    url, kwargs, engine = database
    options = kwargs["options"]
    worker_url = (
        make_url(url)
        .update_query_dict({"options": options})
        .render_as_string(hide_password=False)
    )

    with PostgresSaver.from_conn_string(worker_url) as saver:
        saver.setup()

    queue = "worker_test_" + uuid.uuid4().hex
    monkeypatch.setattr(dispatcher, "QUEUE", queue)
    monkeypatch.setattr(settings, "celery_broker_url", SecretStr(broker))

    async def seed():
        async_engine = create_async_engine(
            make_url(worker_url).set(drivername="postgresql+psycopg")
        )

        try:
            repo = EmailEventRepository(async_engine)
            first = await repo.accept(payload("review-email", "Please help"))
            second = await repo.accept(payload("out-email", "OUT_OF_SCOPE_TEST"))

            return first, second
        finally:
            await async_engine.dispose()

    first, second = asyncio.run(seed())
    publisher = create_celery_app()
    assert dispatcher.dispatch_once(OutboxRepository(engine), publisher) == (2, 0)
    environment = os.environ.copy()
    environment.update(
        DATABASE_URL=worker_url,
        CELERY_BROKER_URL=broker,
        PYTHONPATH="src:tests",
        OPENAI_API_KEY="",
        SMTP_HOST="",
        SMTP_FROM="",
    )
    logfile = tmp_path / "worker.log"

    with logfile.open("w") as logs:
        worker = subprocess.Popen(
            [
                ".venv/bin/celery",
                "-A",
                "worker_fixture:app",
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
        for _ in range(60):
            with engine.connect() as conn:
                statuses = dict(
                    conn.execute(select(EmailEvent.event_id, EmailEvent.status)).all()
                )

            if statuses == {"review-email": "pending_review", "out-email": "completed"}:
                break

            if worker.poll() is not None:
                pytest.fail("Worker stopped: " + logfile.read_text()[-2000:])

            time.sleep(0.5)
        else:
            pytest.fail("Worker timed out: " + logfile.read_text()[-2000:])

        # Resume through the actual HTTP router, with the same PostgreSQL checkpoint.

        async def resume_review():
            from unittest.mock import Mock

            import httpx
            from fastapi import FastAPI

            from errors import register_error_handlers
            from graph.graph import build_graph
            from jobs import tasks
            from repositories.async_graph import AsyncTicketRepository
            from routers.tickets import router

            sender = Mock()

            def build(*args, **kwargs):
                return build_graph(*args, **kwargs, sender=sender)

            monkeypatch.setattr(settings, "database_url", SecretStr(worker_url))
            monkeypatch.setattr(tasks, "check_schema", Mock())
            monkeypatch.setattr(tasks, "build_graph", build)

            async with tasks.runtime() as (repo, graph):
                api = FastAPI()
                register_error_handlers(api)
                api.include_router(router)
                api.state.graph = graph
                api.state.email_event_repository = repo
                api.state.ticket_repository = AsyncTicketRepository(repo.engine)

                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=api), base_url="http://test"
                ) as client:
                    pending = (
                        await client.get("/tickets/" + first["ticket_id"] + "/pending")
                    ).json()
                    result = await client.post(
                        "/tickets/" + first["ticket_id"] + "/resume",
                        json={
                            "interrupt_id": pending["interrupt_id"],
                            "kind": "review",
                            "review": {"decision": "approve"},
                        },
                    )
                    assert result.status_code == 200, result.text
                    assert result.json()["status"] == "resolved"

                assert (await repo.get("review-email"))["status"] == "completed"
                sender.assert_called_once_with("customer@example.com", "Test draft")

        asyncio.run(resume_review())
        statuses["review-email"] = "completed"
        # Duplicate deliveries are safe even after the first job released its slot.
        publisher.send_task(
            "jobs.process_email",
            kwargs={"event_id": first["id"]},
            queue=queue,
            retry=False,
        )
        publisher.send_task(
            "jobs.process_email",
            kwargs={"event_id": second["id"]},
            queue=queue,
            retry=False,
        )
        time.sleep(2)

        with engine.connect() as conn:
            assert (
                dict(conn.execute(select(EmailEvent.event_id, EmailEvent.status)).all())
                == statuses
            )
    finally:
        worker.terminate()

        try:
            worker.wait(timeout=20)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait(timeout=5)

        publisher.close()
        redis = Redis.from_url(broker)
        redis.delete(queue, "_kombu.binding." + queue)
        redis.close()


@pytest.fixture
def database(isolated_database):  # noqa: F811 -- pytest fixture injection
    return isolated_database
