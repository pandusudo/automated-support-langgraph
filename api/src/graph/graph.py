from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy
from openai import (
    APIConnectionError,
    APITimeoutError,
    InternalServerError,
    RateLimitError,
)

from graph.contracts.state import TicketState
from graph.nodes import admin, auto_reply, clarification, investigation
from graph.nodes.assessment import (
    assess_ticket,
    create_ticket,
    out_of_scope_response,
    route_after_assess,
)
from graph.nodes.checkpoints import human_review_checkpoint
from graph.nodes.drafting import assess_risk_gate, generate_email
from graph.nodes.retrieval import rewrite_query, route_after_relevance, score_relevance


def llm_retry_policy() -> RetryPolicy:
    return RetryPolicy(
        max_attempts=3,
        retry_on=(
            APIConnectionError,
            APITimeoutError,
            InternalServerError,
            RateLimitError,
        ),
    )


def build_graph(
    checkpointer,
    ticket_repository=None,
    sender=None,
    document_repository=None,
    *,
    async_mode=False,
):
    from graph.nodes import handling
    from repositories.documents import DocumentRepository
    from repositories.tickets import TicketRepository
    from utils.delivery import smtp_send

    if async_mode and (ticket_repository is None or document_repository is None):
        raise ValueError(
            "Async graph requires explicit async ticket and document repositories"
        )

    ticket_repository = (
        ticket_repository if ticket_repository is not None else TicketRepository()
    )
    sender = sender if sender is not None else smtp_send

    def create_and_store(state, config: RunnableConfig):
        ticket_id = config["configurable"]["thread_id"]

        if state.get("ticket_id", ticket_id) != ticket_id:
            raise ValueError("ticket_id must match thread_id")

        update = create_ticket({**state, "ticket_id": ticket_id})
        ticket_repository.create(update["ticket"])

        return update

    document_repository = (
        document_repository if document_repository is not None else DocumentRepository()
    )

    def retrieve(state):
        return score_relevance(state, document_repository)

    if async_mode:
        from graph.nodes.admin import adraft_from_instruction
        from graph.nodes.assessment import aassess_ticket
        from graph.nodes.drafting import agenerate_email
        from graph.nodes.retrieval import arewrite_query, ascore_relevance

        async def aretrieve(state, config: RunnableConfig):
            return await ascore_relevance(state, document_repository, config=config)

    def execution_repository(config):
        from repositories.async_graph import AsyncTicketRepository

        token = config.get("configurable", {}).get("email_run_token")

        if token and isinstance(ticket_repository, AsyncTicketRepository):
            return ticket_repository.fenced(
                token, config["configurable"].get("email_event_id")
            )

        return ticket_repository

    async def acreate_and_store(state, config: RunnableConfig):
        ticket_id = config["configurable"]["thread_id"]

        if state.get("ticket_id", ticket_id) != ticket_id:
            raise ValueError("ticket_id must match thread_id")

        update = create_ticket({**state, "ticket_id": ticket_id})
        repository = execution_repository(config)
        await repository.create(update["ticket"])

        if (state.get("conversation_revision") or 0) > 0:
            await repository.start_turn(ticket_id)

        return update

    async def asend(state, config: RunnableConfig):
        return await handling.asend_email(state, execution_repository(config), sender)

    def route_retrieved(state: TicketState, config: RunnableConfig) -> str:
        if (
            async_mode
            and config["configurable"].get("email_run_token")
            and auto_reply.approved_answer(state) is not None
        ):
            return "prepare_approved_faq"

        return route_after_relevance(state)

    def prepare_approved_faq(state: TicketState) -> TicketState:
        body = auto_reply.approved_answer(state)

        return {"approved_faq_body": body, "draft_response": body}

    async def send_approved_faq(
        state: TicketState, config: RunnableConfig
    ) -> TicketState:
        body = state.get("approved_faq_body")

        if not body or not config["configurable"].get("email_run_token"):
            raise RuntimeError("Approved FAQ delivery requires email execution")

        repository = execution_repository(config)
        key = handling.response_delivery_key(state, body)

        if auto_reply.approved_answer(state) != body:
            if await repository.delivery_status(key) != "sent":
                return {
                    "auto_reply_withdrawn": True,
                    "approved_faq_body": None,
                    "draft_response": None,
                }

        await handling.adeliver_email(
            state["ticket"],
            repository,
            sender,
            key=key,
            body=body,
            in_reply_to=state.get("inbound_message_id"),
        )

        return {
            "final_body": body,
            "result": body,
            "sent_by": "auto",
            "outcome": "auto_sent",
            "status": "auto_resolved",
            "auto_reply_withdrawn": False,
            "approved_faq_body": None,
        }

    async def ahandoff(state, config: RunnableConfig):
        return await handling.amanual_handoff(state, execution_repository(config))

    def open_investigation(state: TicketState) -> TicketState:
        case = investigation.prepare_case(state)
        ticket_repository.open_investigation(state["ticket"].ticket_id, case)

        return {"status": "escalated", "outcome": "escalated"}

    async def aopen_investigation(
        state: TicketState, config: RunnableConfig
    ) -> TicketState:
        case = await investigation.aprepare_case(state, config=config)
        await execution_repository(config).open_investigation(
            state["ticket"].ticket_id, case
        )

        update: TicketState = {"status": "escalated", "outcome": "escalated"}

        if case.destination == "support" and config["configurable"].get(
            "email_run_token"
        ):
            update["investigation_acknowledgment_body"] = (
                investigation.acknowledgment_body(case.ticket_id)
            )

        return update

    async def send_investigation_acknowledgment(
        state: TicketState, config: RunnableConfig
    ) -> TicketState:
        body = state.get("investigation_acknowledgment_body")

        if not body or not config["configurable"].get("email_run_token"):
            raise RuntimeError("Investigation acknowledgment requires email execution")

        ticket = state["ticket"]
        await handling.adeliver_email(
            ticket,
            execution_repository(config),
            sender,
            key=f"{ticket.ticket_id}:investigation_ack",
            body=body,
            in_reply_to=state.get("inbound_message_id"),
        )

        return {"investigation_acknowledgment_body": None}

    def route_assessed(state: TicketState, config: RunnableConfig) -> str:
        if async_mode and config["configurable"].get("email_run_token"):
            if clarification.should_clarify(state):
                return "prepare_clarification"

            if (
                (state.get("triage") or {}).get("action") == "clarification_candidate"
                and (state.get("clarification_rounds") or 0) > 0
                and state.get("scope_reason_code") == "insufficient_context"
                and (state.get("urgency_score") or 0) < 80
            ):
                return "prepare_review"

        return route_after_assess(state)

    def route_confirmed_scope(state: TicketState, config: RunnableConfig) -> str:
        if (
            async_mode
            and config["configurable"].get("email_run_token")
            and state["in_scope"]
            and clarification.should_clarify(state)
        ):
            return "prepare_clarification"

        return scope.route_after_scope_review(state)

    async def send_clarification(
        state: TicketState, config: RunnableConfig
    ) -> TicketState:
        body = state.get("clarification_body")

        if not body or not config["configurable"].get("email_run_token"):
            raise RuntimeError("Clarification requires email execution")

        ticket = state["ticket"]
        revision = state.get("conversation_revision") or 0
        await handling.adeliver_email(
            ticket,
            execution_repository(config),
            sender,
            key=f"{ticket.ticket_id}:clarification:{revision}",
            body=body,
            in_reply_to=state.get("inbound_message_id"),
            clarification_fields=list(state["clarification_fields"]),
        )

        return {"status": "waiting_customer", "outcome": None}

    async def afinalize(state, config: RunnableConfig):
        return await handling.afinalize(state, execution_repository(config))

    builder = StateGraph(TicketState)

    # Nodes
    builder.add_node(
        "create_ticket", acreate_and_store if async_mode else create_and_store
    )
    builder.add_node(
        "assess_ticket",
        aassess_ticket if async_mode else assess_ticket,
        retry_policy=llm_retry_policy(),
    )
    builder.add_node("out_of_scope_response", out_of_scope_response)
    builder.add_node(
        "open_investigation", aopen_investigation if async_mode else open_investigation
    )
    builder.add_node(
        "rewrite_query",
        arewrite_query if async_mode else rewrite_query,
        retry_policy=llm_retry_policy(),
    )
    builder.add_node(
        "score_relevance",
        aretrieve if async_mode else retrieve,
        retry_policy=llm_retry_policy(),
    )
    builder.add_node(
        "generate_email",
        agenerate_email if async_mode else generate_email,
        retry_policy=llm_retry_policy(),
    )
    builder.add_node(
        "send_email",
        asend
        if async_mode
        else lambda state: handling.send_email(state, ticket_repository, sender),
    )
    builder.add_node("prepare_review", handling.prepare_review)
    builder.add_node("finish_review", handling.finish_review)
    builder.add_node("prepare_regeneration", handling.prepare_regeneration)
    builder.add_node(
        "manual_handoff",
        ahandoff
        if async_mode
        else lambda state: handling.manual_handoff(state, ticket_repository),
    )
    builder.add_node(
        "finalize",
        afinalize
        if async_mode
        else lambda state: handling.finalize(state, ticket_repository),
    )
    builder.add_node("human_review_checkpoint", human_review_checkpoint)

    builder.add_node("admin_compose", admin.admin_compose)
    builder.add_node(
        "draft_from_instruction",
        adraft_from_instruction if async_mode else admin.draft_from_instruction,
        retry_policy=llm_retry_policy(),
    )
    builder.add_node("admin_review_draft", admin.admin_review_draft)
    builder.add_node("prepare_admin_revision", admin.prepare_admin_revision)

    from graph.nodes import scope

    builder.add_node("prepare_scope_review", scope.prepare_scope_review)
    builder.add_node("scope_review_checkpoint", scope.scope_review_checkpoint)
    builder.add_node("apply_scope_review", scope.apply_scope_review)
    clarification_routes = {}
    approved_faq_routes = {}

    if async_mode:
        builder.add_node("prepare_clarification", clarification.prepare_clarification)
        builder.add_node("send_clarification", send_clarification)
        builder.add_edge("prepare_clarification", "send_clarification")
        builder.add_edge("send_clarification", "finalize")
        clarification_routes["prepare_clarification"] = "prepare_clarification"
        builder.add_node("prepare_approved_faq", prepare_approved_faq)
        builder.add_node("send_approved_faq", send_approved_faq)
        builder.add_conditional_edges(
            "prepare_approved_faq",
            lambda state: (
                "send_approved_faq"
                if state.get("approved_faq_body")
                else "generate_email"
            ),
            ["send_approved_faq", "generate_email"],
        )
        builder.add_conditional_edges(
            "send_approved_faq",
            lambda state: (
                "prepare_review" if state.get("auto_reply_withdrawn") else "finalize"
            ),
            ["prepare_review", "finalize"],
        )
        approved_faq_routes["prepare_approved_faq"] = "prepare_approved_faq"

    builder.add_edge("prepare_scope_review", "scope_review_checkpoint")
    builder.add_edge("scope_review_checkpoint", "apply_scope_review")
    builder.add_conditional_edges(
        "apply_scope_review",
        route_confirmed_scope,
        {
            "score_relevance": "score_relevance",
            "out_of_scope_response": "out_of_scope_response",
            "prepare_review": "prepare_review",
            "open_investigation": "open_investigation",
            **clarification_routes,
        },
    )

    # Edges
    builder.add_edge(START, "create_ticket")
    builder.add_edge("create_ticket", "assess_ticket")
    builder.add_conditional_edges(
        "assess_ticket",
        route_assessed,
        {
            "out_of_scope": "out_of_scope_response",
            "score_relevance": "score_relevance",
            "scope_review_checkpoint": "prepare_scope_review",
            "prepare_review": "prepare_review",
            "open_investigation": "open_investigation",
            **clarification_routes,
        },
    )

    builder.add_edge("out_of_scope_response", "finalize")
    builder.add_edge("open_investigation", "finalize")

    builder.add_conditional_edges(
        "rewrite_query",
        handling.route_after_rewrite,
        {"score_relevance": "score_relevance", "prepare_review": "prepare_review"},
    )

    builder.add_conditional_edges(
        "score_relevance",
        route_retrieved,
        {
            "generate_email": "generate_email",
            "rewrite_query": "rewrite_query",
            "human_review_checkpoint": "prepare_review",
            **approved_faq_routes,
        },
    )
    builder.add_conditional_edges(
        "generate_email",
        assess_risk_gate,
        {
            "send_email": "send_email",
            "human_review_checkpoint": "prepare_review",
        },
    )
    builder.add_edge("prepare_review", "human_review_checkpoint")
    builder.add_edge("human_review_checkpoint", "finish_review")
    builder.add_conditional_edges(
        "finish_review",
        handling.route_after_human,
        {
            "send_email": "send_email",
            "prepare_regeneration": "prepare_regeneration",
            "manual_handoff": "manual_handoff",
        },
    )
    builder.add_edge("prepare_regeneration", "generate_email")
    builder.add_edge("send_email", "finalize")
    builder.add_edge("manual_handoff", "admin_compose")
    builder.add_conditional_edges(
        "admin_compose",
        admin.route_after_compose,
        {
            "send_email": "send_email",
            "draft_from_instruction": "draft_from_instruction",
            "finalize": "finalize",
        },
    )
    builder.add_edge("draft_from_instruction", "admin_review_draft")
    builder.add_conditional_edges(
        "admin_review_draft",
        admin.route_after_admin_review,
        {
            "send_email": "send_email",
            "prepare_admin_revision": "prepare_admin_revision",
        },
    )
    builder.add_edge("prepare_admin_revision", "draft_from_instruction")
    if async_mode:
        builder.add_node(
            "send_investigation_acknowledgment", send_investigation_acknowledgment
        )
        builder.add_conditional_edges(
            "finalize",
            lambda state: (
                "send_investigation_acknowledgment"
                if state.get("investigation_acknowledgment_body")
                else END
            ),
            ["send_investigation_acknowledgment", END],
        )
        builder.add_edge("send_investigation_acknowledgment", END)
    else:
        builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer)
