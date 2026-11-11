import asyncio
import os
import uuid
from unittest.mock import Mock

import pytest
from alembic import command
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from config.migrations import configuration
from jobs.dispatcher import dispatch_once
from models.email_events import EmailEvent, EmailOutbox
from repositories.email_events import EmailEventRepository
from repositories.outbox import OutboxRepository
from schemas.webhooks import EmailWebhook
from services.errors import ApplicationError


@pytest.fixture
def database():
    url = os.environ.get("TEST_DATABASE_URL")

    if not url:
        pytest.skip("Set TEST_DATABASE_URL")

    schema = "outbox_test_" + uuid.uuid4().hex
    admin = create_engine(url)

    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))

    kwargs = {"options": f"-csearch_path={schema},public"}
    engine = create_engine(url, connect_args=kwargs)

    try:
        with engine.connect() as conn:
            config = configuration()
            config.attributes["connection"] = conn
            command.upgrade(config, "head")

        yield url, kwargs, engine
    finally:
        engine.dispose()

        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

        admin.dispose()


def payload(event_id="email-1", body="original"):
    return EmailWebhook(
        event_id=event_id, sender="customer@example.com", subject="Help", body=body
    )


def test_concurrent_duplicates_and_conflict_persist(database):
    url, kwargs, engine = database

    async def run():
        async_engine = create_async_engine(
            make_url(url).set(drivername="postgresql+psycopg"), connect_args=kwargs
        )

        try:
            repo = EmailEventRepository(async_engine)
            rows = await asyncio.gather(*[repo.accept(payload()) for _ in range(8)])
            assert len({r["ticket_id"] for r in rows}) == 1

            with pytest.raises(ApplicationError):
                await repo.accept(payload(body="changed"))
        finally:
            await async_engine.dispose()

    asyncio.run(run())

    with engine.connect() as conn:
        assert len(conn.execute(select(EmailEvent)).all()) == 1
        assert len(conn.execute(select(EmailOutbox)).all()) == 1

    # A new engine/repository represents process restart.

    async def restarted():
        async_engine = create_async_engine(
            make_url(url).set(drivername="postgresql+psycopg"), connect_args=kwargs
        )

        try:
            assert (await EmailEventRepository(async_engine).get("email-1"))[
                "status"
            ] == "queued"
        finally:
            await async_engine.dispose()

    asyncio.run(restarted())


def test_outbox_insert_failure_rolls_back_event(database):
    url, kwargs, engine = database

    with engine.begin() as conn:
        conn.execute(
            text(
                "ALTER TABLE email_outbox ADD CONSTRAINT force_failure CHECK (attempts < 0)"
            )
        )

    async def run():
        async_engine = create_async_engine(
            make_url(url).set(drivername="postgresql+psycopg"), connect_args=kwargs
        )

        try:
            with pytest.raises(Exception):
                await EmailEventRepository(async_engine).accept(payload())
        finally:
            await async_engine.dispose()

    asyncio.run(run())

    with engine.connect() as conn:
        assert not conn.execute(select(EmailEvent)).all()
        assert not conn.execute(select(EmailOutbox)).all()


def seed(database):
    url, kwargs, engine = database

    async def run():
        async_engine = create_async_engine(
            make_url(url).set(drivername="postgresql+psycopg"), connect_args=kwargs
        )

        try:
            await EmailEventRepository(async_engine).accept(payload())
        finally:
            await async_engine.dispose()

    asyncio.run(run())

    return OutboxRepository(engine)


def test_failed_publication_and_expired_lease_recover(database):
    repo = seed(database)
    engine = database[2]
    publisher = Mock()
    publisher.send_task.side_effect = RuntimeError("broker unavailable")
    assert dispatch_once(repo, publisher) == (0, 1)
    assert repo.claim() is None  # retry delay

    with engine.begin() as conn:
        conn.execute(
            update(EmailOutbox).values(available_at=text("now() - interval '1 second'"))
        )

    old = repo.claim()
    assert old and repo.claim() is None

    with engine.begin() as conn:
        conn.execute(
            update(EmailOutbox).values(lease_until=text("now() - interval '1 second'"))
        )

    new = repo.claim()
    assert new and new["task_id"] == old["task_id"]
    repo.finish(old, published=True)  # stale publisher must not overwrite current lease
    assert repo.claim() is None
    repo.finish(new, published=True)
    assert repo.claim() is None

    with engine.connect() as conn:
        assert conn.execute(select(EmailOutbox.published_at)).scalar_one() is not None
        assert conn.execute(select(EmailEvent.status)).scalar_one() == "queued"


def test_publish_then_crash_can_be_republished(database):
    repo = seed(database)
    row = repo.claim()
    assert row
    publisher = Mock()
    publisher.send_task(
        "jobs.process_email",
        kwargs={"event_id": row["event_id"]},
        task_id=row["task_id"],
    )
    # Crash before finish: Redis may contain the message, but the database must retry.

    with database[2].begin() as conn:
        conn.execute(
            update(EmailOutbox).values(lease_until=text("now() - interval '1 second'"))
        )

    assert dispatch_once(repo, publisher) == (1, 0)
    assert publisher.send_task.call_count == 2
    assert publisher.send_task.call_args.kwargs["task_id"] == row["task_id"]


def test_real_redis_receives_only_event_id(database, monkeypatch):
    import base64
    import json

    from pydantic import SecretStr
    from redis import Redis

    from config.settings import settings
    from jobs import dispatcher
    from jobs.celery_app import create_celery_app

    broker_url = os.environ.get("TEST_REDIS_URL")

    if not broker_url:
        pytest.skip("Set TEST_REDIS_URL for real broker publication")

    queue = "phase2_test_" + uuid.uuid4().hex
    monkeypatch.setattr(settings, "celery_broker_url", SecretStr(broker_url))
    monkeypatch.setattr(dispatcher, "QUEUE", queue)
    repo = seed(database)
    redis = Redis.from_url(broker_url)
    app = create_celery_app()

    try:
        assert dispatch_once(repo, app) == (1, 0)
        assert dispatch_once(repo, app) == (0, 0)
        assert redis.llen(queue) == 1
        message = json.loads(redis.lindex(queue, 0))
        args, kwargs, _ = json.loads(base64.b64decode(message["body"]))
        assert args == []
        assert set(kwargs) == {"event_id"}

        with database[2].connect() as conn:
            assert (
                kwargs["event_id"] == conn.execute(select(EmailEvent.id)).scalar_one()
            )
            assert conn.execute(select(EmailEvent.status)).scalar_one() == "queued"

        assert message["headers"]["task"] == "jobs.process_email"
    finally:
        app.close()
        redis.delete(queue, "_kombu.binding." + queue)
        redis.close()


def test_concurrent_dispatchers_claim_only_once(database):
    from concurrent.futures import ThreadPoolExecutor

    repo = seed(database)

    with ThreadPoolExecutor(max_workers=2) as executor:
        claims = list(executor.map(lambda _: repo.claim(), range(2)))

    assert sum(row is not None for row in claims) == 1
