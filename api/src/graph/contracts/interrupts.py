"""Preserve explicit runnable context across async/thread boundaries."""

from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import set_config_context
from langgraph.types import interrupt


def interrupt_with_config(value, config: RunnableConfig | None):
    if config is None:
        return interrupt(value)

    with set_config_context(config) as context:
        return context.run(interrupt, value)
