"""Test-only gates proving prefork overlap without external LLM or SMTP calls."""

import asyncio
import os
import time

import psycopg
import worker_fixture

from config.settings import settings
from graph.nodes import assessment, drafting
from jobs import tasks


async def assess(state, config=None):
    async with await psycopg.AsyncConnection.connect(
        settings.database_url.get_secret_value()
    ) as conn:
        await conn.execute(
            "INSERT INTO concurrency_probe(ticket_id,pid) VALUES (%s,%s)",
            (state["ticket_id"], os.getpid()),
        )
        await conn.commit()

        deadline = time.monotonic() + 40

        while time.monotonic() < deadline:
            row = await (
                await conn.execute("SELECT released FROM concurrency_gate")
            ).fetchone()
            await conn.commit()

            if row[0]:
                break

            await asyncio.sleep(0.1)
        else:
            raise TimeoutError("Test gate was not released")

    if "FAIL_TEST" in state["content"]:
        raise ValueError("private-failure-body-canary")

    return {"urgency_score": 10, "in_scope": True}


async def draft(state, config=None):
    body = "FAKE-SMTP:" + state["ticket_id"]

    return {"draft_response": body, "original_draft": body, "result": body}


def sender(recipient, body):
    with psycopg.connect(settings.database_url.get_secret_value()) as conn:
        conn.execute(
            "INSERT INTO concurrency_receipt(ticket_id) VALUES (%s)",
            (body.removeprefix("FAKE-SMTP:"),),
        )


def build(*args, **kwargs):
    kwargs["sender"] = sender

    return worker_fixture.original_build(*args, **kwargs)


assessment.aassess_ticket = assess
drafting.agenerate_email = draft
tasks.build_graph = build
app = tasks.app
