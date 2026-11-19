import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from langgraph.checkpoint.memory import MemorySaver

from graph.graph import build_graph
from graph.nodes import assessment, drafting, retrieval
from services.email_processing import process_event


def event():
    return {
        "id": "event-1",
        "ticket_id": "ticket-1",
        "sender": "customer@example.com",
        "subject": "Account",
        "body": "Help",
        "status": "queued",
        "attempts": 0,
    }


def repository(row):
    repo = Mock(
        get_internal=AsyncMock(side_effect=lambda _: dict(row)),
        uncertain_delivery=AsyncMock(return_value=False),
        current_revision=AsyncMock(return_value=0),
    )

    async def set_status(_, status):
        row["status"] = status

    async def begin_attempt(_):
        row["attempts"] += 1
        row["run_token"] = "test-run"
        row["status"] = "processing"

        return dict(row)

    async def finish_attempt(_, token, status, error_type=None, delay=None):
        row["status"] = status
        row["run_token"] = None

    repo.due = AsyncMock(return_value=True)
    repo.begin_attempt = AsyncMock(side_effect=begin_attempt)
    repo.finish_attempt = AsyncMock(side_effect=finish_attempt)
    repo.heartbeat = AsyncMock()
    repo.begin_resume = AsyncMock(return_value=None)
    repo.current_revision = AsyncMock(return_value=0)
    repo.set_status = AsyncMock(side_effect=set_status)

    return repo


def graph_for(monkeypatch, in_scope=True):
    async def assess(state, config=None):
        return {"urgency_score": 90, "in_scope": in_scope}

    async def relevance(state, repository=None, config=None):
        return {"relevance_score": 90}

    async def draft(state, config=None):
        return {"draft_response": "Draft", "result": "Draft", "original_draft": "Draft"}

    monkeypatch.setattr(assessment, "aassess_ticket", assess)
    monkeypatch.setattr(retrieval, "ascore_relevance", relevance)
    monkeypatch.setattr(drafting, "agenerate_email", draft)
    ticket_repo = Mock(
        create=AsyncMock(),
        finalize=AsyncMock(),
        claim=AsyncMock(return_value=True),
        delivered=AsyncMock(),
    )
    sender = Mock()
    graph = build_graph(
        MemorySaver(), ticket_repo, sender, document_repository=Mock(), async_mode=True
    )

    return graph, sender, ticket_repo


def test_worker_review_releases_job_and_resume_updates_event(monkeypatch):
    from pydantic import TypeAdapter

    from schemas.tickets import ResumeRequest
    from services import tickets

    async def run():
        row = event()
        repo = repository(row)
        graph, sender, ticket_repo = graph_for(monkeypatch)
        assert await process_event("event-1", repo, graph) == "pending_review"
        assert row["status"] == "pending_review"
        sender.assert_not_called()
        config = {"configurable": {"thread_id": "ticket-1"}}
        snapshot = await graph.aget_state(config)
        checkpoint_id = snapshot.config["configurable"]["checkpoint_id"]
        assert await process_event("event-1", repo, graph) == "pending_review"
        assert (await graph.aget_state(config)).config["configurable"][
            "checkpoint_id"
        ] == checkpoint_id
        pending = await tickets.pending(graph, "ticket-1")
        repo.sync_ticket = AsyncMock()
        payload = TypeAdapter(ResumeRequest).validate_python(
            {
                "kind": "review",
                "interrupt_id": pending["interrupt_id"],
                "review": {"decision": "approve"},
            }
        )
        result = await tickets.resume(graph, ticket_repo, "ticket-1", payload, repo)
        assert result["status"] == "resolved"
        repo.sync_ticket.assert_awaited_once()
        sender.assert_called_once_with("customer@example.com", "Draft")
        # Simulate the status update that the repository performs for API resume.
        row["status"] = "completed"
        assert await process_event("event-1", repo, graph) == "completed"
        sender.assert_called_once()

    asyncio.run(run())


def test_worker_completed_graph_is_not_restarted(monkeypatch):
    async def run():
        row = event()
        repo = repository(row)
        graph, sender, ticket_repo = graph_for(monkeypatch, in_scope=False)
        assert await process_event("event-1", repo, graph) == "completed"
        row["status"] = "queued"  # crash after graph complete, before status persisted
        assert await process_event("event-1", repo, graph) == "completed"
        ticket_repo.create.assert_awaited_once()
        sender.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize(
    "uncertain,expected", [(False, "failed"), (True, "needs_reconciliation")]
)
def test_worker_failure_is_visible_without_leaking_body(uncertain, expected, caplog):
    async def run():
        row = event()
        repo = repository(row)
        repo.uncertain_delivery.side_effect = [False, False, uncertain]
        graph = Mock(
            aget_state=AsyncMock(
                return_value=SimpleNamespace(
                    values={"ticket_id": "ticket-1"}, tasks=[], next=("send_email",)
                )
            ),
            ainvoke=AsyncMock(side_effect=RuntimeError("private-email-body")),
        )
        assert await process_event("event-1", repo, graph) == expected
        graph.ainvoke.assert_awaited_once_with(
            None,
            {
                "configurable": {
                    "thread_id": "ticket-1",
                    "email_run_token": "test-run",
                    "email_event_id": "event-1",
                }
            },
            durability="sync",
        )
        assert row["status"] == expected

    asyncio.run(run())
    assert "private-email-body" not in caplog.text
    assert "error_type" in caplog.text
    assert "RuntimeError" in caplog.text


def test_celery_entrypoint_owns_runtime_per_task(monkeypatch):
    from jobs import tasks

    loops = []

    @asynccontextmanager
    async def runtime():
        loops.append(asyncio.get_running_loop())
        yield Mock(), Mock()

    monkeypatch.setattr(tasks, "runtime", runtime)
    process = AsyncMock(return_value="completed")
    monkeypatch.setattr(tasks, "process_event", process)
    assert tasks.process_email.run("event-a") == "completed"
    assert tasks.process_email.run("event-b") == "completed"
    assert loops[0] is not loops[1]
    assert all(loop.is_closed() for loop in loops)
    assert tasks.app.conf.task_acks_late
    assert tasks.app.conf.worker_prefetch_multiplier == 1


@pytest.fixture(autouse=True)
def isolated_worker_lock(monkeypatch):
    from services import email_processing, tickets

    monkeypatch.setattr(
        email_processing, "async_ticket_lock", tickets.async_ticket_lock
    )
