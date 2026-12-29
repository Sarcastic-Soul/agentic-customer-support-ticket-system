from langgraph.graph import END, StateGraph

from app.agent.checkpoint import get_checkpointer
from app.agent.nodes.answer import answer_node
from app.agent.nodes.classify import classify_node
from app.agent.nodes.commit import commit_node
from app.agent.nodes.escalate import escalate_node, route_after_wait, wait_for_person_node
from app.agent.nodes.hard_route import hard_route_node, route_after_hard_route
from app.agent.nodes.prepare import prepare_node
from app.agent.nodes.reconcile import reconcile_node, route_after_reconcile
from app.agent.nodes.respond import respond_node
from app.agent.nodes.retrieve import retrieve_node
from app.agent.nodes.specialist import specialist_node
from app.agent.nodes.supervisor import dispatch, supervisor_node
from app.agent.nodes.verify import route_after_verify, verify_node
from app.agent.state import AgentState

_graph = None


async def get_graph():
    """prepare -> classify -> hard_route -[escalate|answer(clarify)|supervisor]
    supervisor -> retrieve -[specialist x1-2 in parallel | reconcile]
    specialist -> reconcile -[escalate|commit]
    commit -> answer -> verify -[escalate|answer(repair)|respond]
    escalate -> wait_for_person (paused) -[answer(human note)|END]
    respond -> END

    Compiled once and cached - the checkpointer's pool is a long-lived
    resource, not something to recreate per call.
    """
    global _graph
    if _graph is not None:
        return _graph

    checkpointer = await get_checkpointer()

    builder = StateGraph(AgentState)
    builder.add_node("prepare", prepare_node)
    builder.add_node("classify", classify_node)
    builder.add_node("hard_route", hard_route_node)
    builder.add_node("supervisor", supervisor_node)
    builder.add_node("retrieve", retrieve_node)
    builder.add_node("specialist", specialist_node)
    builder.add_node("reconcile", reconcile_node)
    builder.add_node("commit", commit_node)
    builder.add_node("answer", answer_node)
    builder.add_node("verify", verify_node)
    builder.add_node("escalate", escalate_node)
    builder.add_node("wait_for_person", wait_for_person_node)
    builder.add_node("respond", respond_node)

    builder.set_entry_point("prepare")
    builder.add_edge("prepare", "classify")
    builder.add_edge("classify", "hard_route")
    builder.add_conditional_edges(
        "hard_route",
        route_after_hard_route,
        {"escalate": "escalate", "clarify": "answer", "supervisor": "supervisor"},
    )
    builder.add_edge("supervisor", "retrieve")
    builder.add_conditional_edges("retrieve", dispatch, ["specialist", "reconcile"])
    builder.add_edge("specialist", "reconcile")
    builder.add_conditional_edges(
        "reconcile", route_after_reconcile, {"escalate": "escalate", "commit": "commit"}
    )
    builder.add_edge("commit", "answer")
    builder.add_edge("answer", "verify")
    builder.add_conditional_edges(
        "verify",
        route_after_verify,
        {"escalate": "escalate", "answer": "answer", "respond": "respond"},
    )
    builder.add_edge("escalate", "wait_for_person")
    builder.add_conditional_edges(
        "wait_for_person", route_after_wait, {"answer": "answer", "end": END}
    )
    builder.add_edge("respond", END)

    _graph = builder.compile(checkpointer=checkpointer)
    return _graph
