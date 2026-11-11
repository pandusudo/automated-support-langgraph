"""Explicit test-only process-kill injection; never imported by application code."""

import logging
import os
import signal
import uuid

import psycopg
import worker_fixture
from psycopg import AsyncConnection

from config.settings import settings
from graph.nodes import assessment, drafting
from jobs import tasks

MODE = os.environ.get("WORKER_RECOVERY_FAULT", "")


async def assess(state, config=None):
    if MODE == "kill_graph":
        async with await AsyncConnection.connect(
            settings.database_url.get_secret_value()
        ) as conn:
            row = await (
                await conn.execute(
                    "SELECT attempts FROM email_event WHERE ticket_id=%s",
                    (state["ticket_id"],),
                )
            ).fetchone()
            logging.getLogger(__name__).warning(
                "Fault fixture graph attempt=%s pid=%s", row[0], os.getpid()
            )

            if row[0] == 1:
                os.kill(os.getpid(), signal.SIGKILL)

        return {"urgency_score": 10, "in_scope": False}

    return {"urgency_score": 10, "in_scope": MODE == "kill_smtp"}


async def draft(state, config=None):
    body = "FAKE-SMTP:" + state["ticket_id"]

    return {"draft_response": body, "original_draft": body, "result": body}


def sender(recipient, body):
    # Record a fake SMTP acceptance in another transaction, then kill the process
    # before the application can mark its durable claim as sent.
    ticket_id = body.removeprefix("FAKE-SMTP:")

    with psycopg.connect(settings.database_url.get_secret_value()) as conn:
        event_id = conn.execute(
            "SELECT id FROM email_event WHERE ticket_id=%s", (ticket_id,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO email_recovery_action(id,event_id,action,note,created_at) VALUES (%s,%s,'fixture_smtp_accepted','No actual SMTP call',now())",
            (str(uuid.uuid4()), event_id),
        )

    os.kill(os.getpid(), signal.SIGKILL)


def build(*args, **kwargs):
    kwargs["sender"] = sender
    graph = worker_fixture.original_build(*args, **kwargs)

    class ObservedGraph:
        async def aget_state(self, config):
            snapshot = await graph.aget_state(config)
            logging.getLogger(__name__).warning(
                "Fault fixture checkpoint next=%s status=%s outcome=%s",
                snapshot.next,
                snapshot.values.get("status"),
                snapshot.values.get("outcome"),
            )

            return snapshot

        async def ainvoke(self, initial, config, **kwargs):
            return await graph.ainvoke(initial, config, **kwargs)

    return ObservedGraph()


assessment.aassess_ticket = assess
drafting.agenerate_email = draft
tasks.build_graph = build
app = tasks.app
