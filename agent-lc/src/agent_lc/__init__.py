"""The LangChain/LangGraph agent backend: agent-contract@2 with LangGraph's loop.

Self-contained: its own API, queue, worker, spend cap and recording (``agent_lc.service``)
and shared types (``agent_lc.common``);
the agent loop is LangChain's ``create_agent`` (a LangGraph graph), run as LangChain ships
it. It records each session's trajectory once, in order, with the exact raw bodies (schema
``agent_lc_v1``); data files come from ``registry/``.
"""

from importlib.metadata import version

__version__ = "0.5.0"
BACKEND = "langchain"
LIBRARIES = {
    name: version(name)
    for name in (
        "langchain",
        "langchain-core",
        "langchain-openai",
        "langchain-anthropic",
        "langchain-google-genai",
        "langgraph",
        "langgraph-checkpoint-postgres",
    )
}
BACKEND_VERSION = f"{__version__} (" + ", ".join(f"{k} {v}" for k, v in LIBRARIES.items()) + ")"
SCHEMA_DEFAULT = "agent_lc_v1"
