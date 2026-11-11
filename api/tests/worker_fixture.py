"""Subprocess worker fixture: real persistence, deterministic nodes, no network LLM/SMTP."""

from graph.graph import build_graph as original_build
from graph.nodes import assessment, drafting, retrieval
from jobs import tasks


async def assess(state, config=None):
    return {
        "urgency_score": 90,
        "in_scope": "OUT_OF_SCOPE_TEST" not in state["content"],
    }


async def relevance(state, repository=None, config=None):
    return {"relevance_score": 90}


async def draft(state, config=None):
    return {
        "draft_response": "Test draft",
        "original_draft": "Test draft",
        "result": "Test draft",
    }


def build(*args, **kwargs):
    kwargs["sender"] = lambda *_: None

    return original_build(*args, **kwargs)


assessment.aassess_ticket = assess
retrieval.ascore_relevance = relevance
drafting.agenerate_email = draft
tasks.build_graph = build
app = tasks.app
