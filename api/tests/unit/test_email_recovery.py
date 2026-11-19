import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jobs.retry_policy import transient
from services import email_processing, email_recovery, tickets
from services.errors import ApplicationError
from utils.delivery import run_sender


@pytest.fixture(autouse=True)
def isolated_lock(monkeypatch):
    monkeypatch.setattr(
        email_processing, "async_ticket_lock", tickets.async_ticket_lock
    )
    monkeypatch.setattr(email_recovery, "async_ticket_lock", tickets.async_ticket_lock)


def fake_repository(attempts=0, uncertain=False):
    event = dict(
        id="event-1",
        event_id="public-id",
        ticket_id="ticket-1",
        sender="customer@example.com",
        subject="Help",
        body="Test",
        status="queued",
        attempts=attempts,
    )
    repo = Mock(
        get_internal=AsyncMock(side_effect=lambda _: dict(event)),
        due=AsyncMock(return_value=True),
        uncertain_delivery=AsyncMock(return_value=uncertain),
        current_revision=AsyncMock(return_value=0),
        heartbeat=AsyncMock(),
    )

    async def begin(_):
        if event["attempts"] >= 3:
            return None

        event.update(
            attempts=event["attempts"] + 1, run_token="test-token", status="processing"
        )

        return dict(event)

    async def finish(_, token, status, error_type=None, delay=None):
        event.update(status=status, run_token=None)

    async def set_status(_, status):
        event["status"] = status

    repo.begin_attempt = AsyncMock(side_effect=begin)
    repo.finish_attempt = AsyncMock(side_effect=finish)
    repo.set_status = AsyncMock(side_effect=set_status)

    return repo, event


def graph(error=None, *, completed=False, interrupted=False):
    snapshot = SimpleNamespace(
        values={"ticket_id": "ticket-1", "status": "resolved" if completed else None},
        next=() if completed else ("assess_ticket",),
        tasks=[SimpleNamespace(interrupts=["review"])] if interrupted else [],
    )

    return Mock(
        aget_state=AsyncMock(return_value=snapshot),
        ainvoke=AsyncMock(side_effect=error),
    )


def test_transient_retries_have_persistent_budget_and_delay():
    async def run():
        repo, event = fake_repository()
        workflow = graph(ConnectionError("private-error"))
        assert (
            await email_processing.process_event("event-1", repo, workflow) == "queued"
        )
        assert repo.finish_attempt.call_args.args[-1] == 30
        assert event["attempts"] == 1
        assert (
            await email_processing.process_event("event-1", repo, workflow) == "queued"
        )
        assert repo.finish_attempt.call_args.args[-1] == 120
        assert (
            await email_processing.process_event("event-1", repo, workflow) == "failed"
        )
        assert event["attempts"] == 3
        assert (
            await email_processing.process_event("event-1", repo, workflow) == "failed"
        )
        assert workflow.ainvoke.await_count == 3

    asyncio.run(run())


def test_duplicate_before_retry_due_does_not_consume_attempt():
    async def run():
        repo, event = fake_repository()
        repo.due.return_value = False
        workflow = graph()
        assert (
            await email_processing.process_event("event-1", repo, workflow) == "queued"
        )
        repo.begin_attempt.assert_not_called()
        workflow.ainvoke.assert_not_called()
        assert event["attempts"] == 0

    asyncio.run(run())


def test_unknown_error_is_not_retryable():
    assert not transient(ValueError("invalid input"))
    assert not transient(RuntimeError("unknown"))
    assert transient(TimeoutError())


@pytest.mark.parametrize(
    "completed,interrupted,expected",
    [
        (True, False, "completed"),
        (False, True, "pending_review"),
        (False, False, "queued"),
    ],
)
def test_recovery_inspects_checkpoint_without_invoking(
    completed, interrupted, expected
):
    async def run():
        repo, event = fake_repository(attempts=1)
        event["status"] = "processing"
        repo.is_stale = AsyncMock(return_value=True)
        repo.requeue = AsyncMock()
        workflow = graph(completed=completed, interrupted=interrupted)
        assert await email_recovery.recover_event("event-1", repo, workflow) == expected
        workflow.ainvoke.assert_not_called()

        if expected == "queued":
            repo.requeue.assert_awaited_once_with("event-1", 30)

    asyncio.run(run())


def test_uncertain_delivery_prevents_retry_and_manual_retry():
    async def run():
        repo, event = fake_repository(uncertain=True)
        workflow = graph()
        assert (
            await email_processing.process_event("event-1", repo, workflow)
            == "needs_reconciliation"
        )
        repo.begin_attempt.assert_not_called()
        repo.requeue = AsyncMock()

        with pytest.raises(ApplicationError, match="Resolve all delivery claims"):
            await email_recovery.manual_retry(
                "event-1", repo, workflow, "Checked test inbox"
            )

        repo.requeue.assert_not_called()

    asyncio.run(run())


def test_manual_retry_requires_explicit_budget_reset():
    async def run():
        repo, event = fake_repository(attempts=3)
        event["status"] = "failed"
        repo.requeue = AsyncMock()
        workflow = graph()

        with pytest.raises(ApplicationError, match="reset-attempts"):
            await email_recovery.manual_retry(
                "event-1", repo, workflow, "Configuration corrected"
            )

        assert (
            await email_recovery.manual_retry(
                "event-1", repo, workflow, "Configuration corrected", True
            )
            == "queued"
        )
        assert repo.requeue.call_args.kwargs["reset_attempts"] is True

    asyncio.run(run())


def test_heartbeat_failure_cancels_graph(monkeypatch):
    monkeypatch.setattr(email_processing, "HEARTBEAT_SECONDS", 0.01)

    async def run():
        repo, event = fake_repository()
        event.update(run_token="test-token")
        repo.heartbeat.side_effect = RuntimeError("heartbeat disconnected")
        cancelled = asyncio.Event()

        async def execute(*_, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        workflow = Mock(ainvoke=execute)

        with pytest.raises(RuntimeError, match="heartbeat disconnected"):
            await asyncio.wait_for(
                email_processing.invoke_with_heartbeat(workflow, None, {}, repo, event),
                timeout=2,
            )

        assert cancelled.is_set()

    asyncio.run(run())


def test_smtp_thread_drains_before_cancellation_releases_caller():
    async def run():
        started = threading.Event()
        release = threading.Event()

        def sender(*_):
            started.set()
            release.wait(timeout=2)

        task = asyncio.create_task(run_sender(sender, "customer@example.com", "Test"))

        try:
            await asyncio.to_thread(started.wait, 1)
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done()
        finally:
            release.set()

        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


def test_empty_next_without_terminal_outcome_is_not_completed():
    snapshot = SimpleNamespace(values={"ticket_id": "ticket-1"}, tasks=[], next=())
    assert email_processing.checkpoint_status(snapshot) == "processing"


def test_graph_deadline_schedules_retry(monkeypatch):
    monkeypatch.setattr(email_processing, "GRAPH_TIMEOUT_SECONDS", 0.01)

    async def run():
        repo, event = fake_repository()

        async def execute(*args, **kwargs):
            await asyncio.Event().wait()

        workflow = graph()
        workflow.ainvoke = execute
        assert (
            await email_processing.process_event("event-1", repo, workflow) == "queued"
        )
        assert repo.finish_attempt.call_args.args[-1] == 30
        assert event["attempts"] == 1

    asyncio.run(run())
