import json
from collections.abc import Sequence
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from config.embedding import EMBEDDING_MODEL
from config.settings import settings
from graph.contracts.state import TicketState
from graph.prompts import RELEVANCE_SYSTEM
from repositories import documents as document_repository

TOP_K = 5
MAX_RETRIES = 2
RELEVANCE_THRESHOLD = 50


class RelevanceScore(BaseModel):
    """Structured output for the relevance scoring node."""

    model_config = ConfigDict(str_strip_whitespace=True)

    score: int = Field(
        ge=0, le=100, description="Knowledge answer coverage from 0 to 100"
    )
    reasoning: str = Field(
        min_length=1, description="Coverage, missing information, or contradictions"
    )
    evidence_status: Literal["sufficient", "empty", "partial", "conflicting"]
    cited_chunk_ids: list[int]


def retrieval_context(rows: Sequence[Any]) -> TicketState:
    return {
        "knowledge": [row[0] for row in rows],
        "cited_chunk_ids": [],
        "document_references": [
            {
                "document_id": row[1],
                "chunk_id": row[2],
                "title": row[4],
                "metadata": row[5],
            }
            for row in rows
        ],
    }


def relevance_messages(state: TicketState, query: str, context: TicketState):
    return [
        SystemMessage(content=RELEVANCE_SYSTEM),
        HumanMessage(
            content=json.dumps(
                {
                    "ticket": state["ticket"].raw_text,
                    "query": query,
                    "chunks": [
                        {"text": text, **reference}
                        for text, reference in zip(
                            context["knowledge"], context["document_references"]
                        )
                    ],
                }
            )
        ),
    ]


def relevance_model():
    return ChatOpenAI(
        model=settings.relevance_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
        temperature=0,
    ).with_structured_output(RelevanceScore, include_raw=True)


def apply_relevance(context: TicketState, parsed: object = None) -> TicketState:
    if not context["knowledge"]:
        return {
            **context,
            "evidence_status": "empty",
            "relevance_score": 0,
            "relevance_reasoning": "No knowledge retrieved.",
        }

    invalid: TicketState = {
        **context,
        "evidence_status": "invalid",
        "relevance_score": 0,
        "relevance_reasoning": "Could not assess the retrieved evidence.",
    }

    try:
        result = RelevanceScore.model_validate(parsed)
    except ValidationError:
        return invalid

    retrieved_ids = {
        reference["chunk_id"] for reference in context["document_references"]
    }
    cited_ids = set(result.cited_chunk_ids)

    if not cited_ids <= retrieved_ids:
        return {
            **invalid,
            "relevance_reasoning": "Evidence assessment cited a chunk outside the retrieval result.",
        }

    if result.evidence_status == "sufficient" and not cited_ids:
        return {
            **invalid,
            "relevance_reasoning": "Evidence assessment marked coverage sufficient without chunk citations.",
        }

    return {
        **context,
        "evidence_status": result.evidence_status,
        "relevance_score": result.score,
        "relevance_reasoning": result.reasoning,
        "cited_chunk_ids": sorted(cited_ids),
    }


def score_relevance(state: TicketState, repository=None) -> TicketState:
    """Retrieve and assess evidence for the original ticket."""
    current_query = state.get("current_query") or state["ticket"].raw_text
    embeddings = OpenAIEmbeddings(
        model=EMBEDDING_MODEL,
        api_key=settings.openai_api_key.get_secret_value() or None,
    )
    query_vector = embeddings.embed_query(current_query)
    repository = (
        repository
        if repository is not None
        else document_repository.DocumentRepository()
    )
    context = retrieval_context(
        repository.search_knowledge(current_query, query_vector, TOP_K)
    )

    if not context["knowledge"]:
        return apply_relevance(context)

    result = relevance_model().invoke(relevance_messages(state, current_query, context))

    return apply_relevance(context, result["parsed"])


def rewrite_query(state: TicketState) -> dict:
    """Rewrite the search query to improve retrieval after a failed attempt.

    Strips greetings/small talk, preserves the original intent, and uses
    formal/policy terminology likely to match internal KB docs. Avoids
    repeating a query already in previous_queries. Outputs only the
    rewritten query string.
    """
    content = state["content"]
    current_query = state.get("current_query") or content
    reasoning = state.get("relevance_reasoning") or ""
    previous_queries = state.get("previous_queries", []) or []

    llm = ChatOpenAI(
        model=settings.rewrite_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
        temperature=0,
    )
    from graph.prompts import REWRITE_SYSTEM

    result = llm.invoke(
        [
            SystemMessage(content=REWRITE_SYSTEM),
            HumanMessage(
                content=json.dumps(
                    {
                        "ticket": content,
                        "current_query": current_query,
                        "retrieval_reasoning": reasoning,
                        "attempted_queries": previous_queries,
                    }
                )
            ),
        ]
    )
    issue = (
        "non_text"
        if not isinstance(result.content, str)
        else "empty"
        if not result.content.strip()
        else None
    )

    if issue:
        return {"rewrite_issue": issue, "retry_count": state.get("retry_count", 0) + 1}

    assert isinstance(result.content, str)
    rewritten = result.content.strip()

    def normalize(value):
        return " ".join(value.casefold().split())

    if normalize(rewritten) in {
        normalize(query) for query in previous_queries + [current_query]
    }:
        return {
            "rewrite_issue": "duplicate",
            "retry_count": state.get("retry_count", 0) + 1,
        }

    return {
        "rewrite_issue": None,
        "current_query": rewritten,
        "previous_queries": list(
            dict.fromkeys(previous_queries + [current_query, rewritten])
        ),
        "retry_count": state.get("retry_count", 0) + 1,
    }


def route_after_relevance(state: TicketState) -> str:
    """Route by evidence coverage, with a fallback for existing checkpoints."""
    evidence = state.get("evidence_status")

    if evidence == "sufficient" or (
        evidence is None and (state.get("relevance_score") or 0) >= RELEVANCE_THRESHOLD
    ):
        return "generate_email"

    if evidence in ("conflicting", "invalid"):
        return "human_review_checkpoint"

    if state.get("retry_count", 0) < state.get("max_retries", MAX_RETRIES):
        return "rewrite_query"

    return "human_review_checkpoint"


async def ascore_relevance(
    state: TicketState, repository, config: RunnableConfig | None = None
) -> TicketState:
    """Retrieve and assess evidence without blocking the event loop."""
    current_query = state.get("current_query") or state["ticket"].raw_text
    embeddings = OpenAIEmbeddings(
        model=EMBEDDING_MODEL,
        api_key=settings.openai_api_key.get_secret_value() or None,
    )
    query_vector = await embeddings.aembed_query(current_query)
    context = retrieval_context(
        await repository.search_knowledge(current_query, query_vector, TOP_K)
    )

    if not context["knowledge"]:
        return apply_relevance(context)

    result = await relevance_model().ainvoke(
        relevance_messages(state, current_query, context), config=config
    )

    return apply_relevance(context, result["parsed"])


async def arewrite_query(
    state: TicketState, config: RunnableConfig | None = None
) -> dict:
    """Rewrite the search query to improve retrieval after a failed attempt.

    Strips greetings/small talk, preserves the original intent, and uses
    formal/policy terminology likely to match internal KB docs. Avoids
    repeating a query already in previous_queries. Outputs only the
    rewritten query string.
    """
    content = state["content"]
    current_query = state.get("current_query") or content
    reasoning = state.get("relevance_reasoning") or ""
    previous_queries = state.get("previous_queries", []) or []

    llm = ChatOpenAI(
        model=settings.rewrite_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
        temperature=0,
    )
    from graph.prompts import REWRITE_SYSTEM

    result = await llm.ainvoke(
        [
            SystemMessage(content=REWRITE_SYSTEM),
            HumanMessage(
                content=json.dumps(
                    {
                        "ticket": content,
                        "current_query": current_query,
                        "retrieval_reasoning": reasoning,
                        "attempted_queries": previous_queries,
                    }
                )
            ),
        ],
        config=config,
    )
    issue = (
        "non_text"
        if not isinstance(result.content, str)
        else "empty"
        if not result.content.strip()
        else None
    )

    if issue:
        return {"rewrite_issue": issue, "retry_count": state.get("retry_count", 0) + 1}

    assert isinstance(result.content, str)
    rewritten = result.content.strip()

    def normalize(value):
        return " ".join(value.casefold().split())

    if normalize(rewritten) in {
        normalize(query) for query in previous_queries + [current_query]
    }:
        return {
            "rewrite_issue": "duplicate",
            "retry_count": state.get("retry_count", 0) + 1,
        }

    return {
        "rewrite_issue": None,
        "current_query": rewritten,
        "previous_queries": list(
            dict.fromkeys(previous_queries + [current_query, rewritten])
        ),
        "retry_count": state.get("retry_count", 0) + 1,
    }
