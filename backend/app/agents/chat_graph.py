"""The chat/RAG workflow as a compiled LangGraph.

    START -> validate_session -> retrieve_context -> build_prompt -> generate_answer -> END

To extend it (query rewriting, tool use, re-ranking, an agent loop...) add a node in
``nodes.py`` and wire it here; the service layer only depends on the compiled graph.
"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents import nodes
from app.agents.state import ChatState


def build_chat_graph() -> CompiledStateGraph:
    builder = StateGraph(ChatState)
    builder.add_node("validate_session", nodes.validate_session)
    builder.add_node("retrieve_context", nodes.retrieve_context)
    builder.add_node("build_prompt", nodes.build_prompt)
    builder.add_node("generate_answer", nodes.generate_answer)

    builder.add_edge(START, "validate_session")
    builder.add_edge("validate_session", "retrieve_context")
    builder.add_edge("retrieve_context", "build_prompt")
    builder.add_edge("build_prompt", "generate_answer")
    builder.add_edge("generate_answer", END)
    return builder.compile(name="gitpilot_chat")
