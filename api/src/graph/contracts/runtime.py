"""Operations required by the ticket application service."""

from typing import Any, Protocol

from langchain_core.runnables import RunnableConfig
from langgraph.types import StateSnapshot


class TicketWorkflow(Protocol):
    async def aget_state(self, config: RunnableConfig) -> StateSnapshot: ...
    async def ainvoke(
        self, input: Any, config: RunnableConfig, **kwargs: Any
    ) -> dict[str, Any]: ...
