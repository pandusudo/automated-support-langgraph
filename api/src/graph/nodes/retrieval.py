import json

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from pydantic import BaseModel, Field

from config.embedding import EMBEDDING_MODEL
from config.settings import settings
from graph.contracts.state import TicketState
from repositories import documents as document_repository

TOP_K = 5
MAX_RETRIES = 2
RELEVANCE_THRESHOLD = 50


class RelevanceScore(BaseModel):
    """Structured output for the relevance scoring node."""

    score: int = Field(
        ge=0, le=100, description="Knowledge answer coverage from 0 to 100"
    )
    reasoning: str = Field(
        min_length=1, description="Coverage, missing information, or contradictions"
    )


def score_relevance(state: TicketState, repository=None) -> dict:
    """Retrieve relevant knowledge and score its relevance (0-100) in one step.

    Uses hybrid search combining BM25-style full-text search and vector
    semantic search, merged via Reciprocal Rank Fusion (RRF).
    100 means the retrieved knowledge is highly relevant, 0 means not at all.
    """
    ticket = state["ticket"]
    current_query = state.get("current_query") or ticket.raw_text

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
    rows = repository.search_knowledge(current_query, query_vector, TOP_K)

    knowledge = [row[0] for row in rows]
    references = [
        {"document_id": row[1], "chunk_id": row[2], "title": row[4], "metadata": row[5]}
        for row in rows
    ]

    if not knowledge:
        return {
            "relevance_score": 0,
            "relevance_reasoning": "No knowledge retrieved.",
            "knowledge": [],
            "document_references": [],
        }

    from graph.prompts import RELEVANCE_SYSTEM

    llm = ChatOpenAI(
        model=settings.relevance_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
        temperature=0,
    ).with_structured_output(RelevanceScore)
    result = RelevanceScore.model_validate(
        llm.invoke(
            [
                SystemMessage(content=RELEVANCE_SYSTEM),
                HumanMessage(
                    content=json.dumps(
                        {
                            "ticket": ticket.raw_text,
                            "query": current_query,
                            "chunks": [
                                {"text": text, **reference}
                                for text, reference in zip(knowledge, references)
                            ],
                        }
                    )
                ),
            ]
        )
    )

    return {
        "relevance_score": result.score,
        "relevance_reasoning": result.reasoning,
        "knowledge": knowledge,
        "document_references": references,
    }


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
    """Decide whether to draft, retry with a rewritten query, or go to a human.

    - relevance_score >= threshold -> "generate_email"
    - relevance_score < threshold and retry_count < max_retries -> "rewrite_query"
    - relevance_score < threshold and retry_count >= max_retries -> "human_review_checkpoint"
    """
    relevance = state.get("relevance_score", 0)

    if relevance >= RELEVANCE_THRESHOLD:
        return "generate_email"

    retry_count = state.get("retry_count", 0)
    max_retries = state.get("max_retries", MAX_RETRIES)

    if retry_count < max_retries:
        return "rewrite_query"

    return "human_review_checkpoint"


async def ascore_relevance(
    state: TicketState, repository=None, config: RunnableConfig | None = None
) -> dict:
    """Retrieve relevant knowledge and score its relevance (0-100) in one step.

    Uses hybrid search combining BM25-style full-text search and vector
    semantic search, merged via Reciprocal Rank Fusion (RRF).
    100 means the retrieved knowledge is highly relevant, 0 means not at all.
    """
    ticket = state["ticket"]
    current_query = state.get("current_query") or ticket.raw_text

    embeddings = OpenAIEmbeddings(
        model=EMBEDDING_MODEL,
        api_key=settings.openai_api_key.get_secret_value() or None,
    )
    query_vector = await embeddings.aembed_query(current_query)
    repository = (
        repository
        if repository is not None
        else document_repository.DocumentRepository()
    )
    rows = await repository.search_knowledge(current_query, query_vector, TOP_K)

    knowledge = [row[0] for row in rows]
    references = [
        {"document_id": row[1], "chunk_id": row[2], "title": row[4], "metadata": row[5]}
        for row in rows
    ]

    if not knowledge:
        return {
            "relevance_score": 0,
            "relevance_reasoning": "No knowledge retrieved.",
            "knowledge": [],
            "document_references": [],
        }

    from graph.prompts import RELEVANCE_SYSTEM

    llm = ChatOpenAI(
        model=settings.relevance_model,
        api_key=settings.openai_api_key.get_secret_value() or None,
        temperature=0,
    ).with_structured_output(RelevanceScore)
    result = RelevanceScore.model_validate(
        await llm.ainvoke(
            [
                SystemMessage(content=RELEVANCE_SYSTEM),
                HumanMessage(
                    content=json.dumps(
                        {
                            "ticket": ticket.raw_text,
                            "query": current_query,
                            "chunks": [
                                {"text": text, **reference}
                                for text, reference in zip(knowledge, references)
                            ],
                        }
                    )
                ),
            ],
            config=config,
        )
    )

    return {
        "relevance_score": result.score,
        "relevance_reasoning": result.reasoning,
        "knowledge": knowledge,
        "document_references": references,
    }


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
