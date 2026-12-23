"""LangGraph state machine: 7 nodes + conditional edges.

Node sequence:
  START -> research_lead -> literature || data -> hypothesis -> experiment -> critic
                                            │                                         │
                                            └───────── (joined at hypothesis) ───────┘
                                                                                   │
                                                                      PASS          │  REVISE
                                                                                   ▼     ▼
                                                                                 report  targeted retry (bounded, max 2)
                                                                                   │     │
                                                                                   ▼     ▼
                                                                                 END  (re-run hypothesis/experiment/literature -> critic)
"""

import operator
from typing import Annotated, Any, Dict, List, Optional
from typing import TypedDict

from langgraph.graph import END, StateGraph

from .agents import (
    critic_node,
    data_node,
    experiment_node,
    hypothesis_node,
    literature_node,
    report_node,
    research_lead_node,
)


def _merge_dict(left: Dict[str, Any], right: Dict[str, Any]) -> Dict[str, Any]:
    return {**(left or {}), **(right or {})}


def _take_last(current: Any, new: Any) -> Any:
    """Reducer for scalar keys written by parallel branches (Literature || Data)."""
    return new if new is not None else current


class ResearchState(TypedDict, total=False):
    """LangGraph state shared across all 7 agents (reducers allow fan-out)."""

    run_id: str
    research_question: str
    csv_path: str
    text_only: bool
    document_context: str
    file_type: str
    research_mode: str
    csv_hash: str
    csv_schema: Dict[str, Any]
    current_node: Annotated[str, _take_last]
    completed_nodes: Annotated[List[str], operator.add]
    artifact_versions: Annotated[Dict[str, int], _merge_dict]
    retry_counts: Annotated[Dict[str, int], _merge_dict]
    max_retries: int
    status: str
    null_result_confirmed: bool
    unresolved_limitations: Annotated[List[str], operator.add]
    # Agent hand-off fields
    lead_keywords: List[str]
    literature_paper_ids: List[str]
    external_papers_count: int
    data_columns: List[str]
    data_numeric_columns: List[str]
    dependent_var: str
    independent_var: str
    test_spec: Dict[str, Any]
    test_spec_hash: str
    hypothesis_text: str
    experiment_result: Dict[str, Any]
    experiment_error: Optional[str]
    critic_verdict: str
    critic_failure_code: Optional[str]
    critic_target_node: Optional[str]
    critic_result: Dict[str, Any]
    last_failure_code: Optional[str]
    suspected_confounder: Optional[str]
    include_confounder: bool
    last_artifact_id: Annotated[str, _take_last]
    report_result: Dict[str, Any]


def _verdict_str(state: ResearchState) -> str:
    verdict = state.get("critic_verdict", "pass")
    if hasattr(verdict, "value"):
        return str(verdict.value).lower()
    return str(verdict).lower()


def should_continue_after_critic(state: ResearchState) -> str:
    """Conditional edge: Critic decides PASS -> report, REVISE -> targeted retry."""
    verdict = _verdict_str(state)
    failure_code = state.get("critic_failure_code")
    target_node = state.get("critic_target_node")
    retry_counts = state.get("retry_counts") or {}
    max_retries = int(state.get("max_retries", 2) or 2)

    # NULL_RESULT_CONFIRMED terminal state
    if state.get("null_result_confirmed", False):
        return "report"

    if verdict == "pass":
        return "report"

    if verdict == "revise":
        node_retries = int(retry_counts.get(target_node or "experiment", 0) or 0)
        last_code = state.get("last_failure_code")

        if node_retries >= max_retries:
            return "report"

        # Same failure code twice in a row after critic already counted
        # this attempt: only stop if retries already spent on this code.
        # (critic increments retry_counts before this edge runs, so a
        # first REVISE has count=1 and must still be allowed to retry.)
        if failure_code and failure_code == last_code and node_retries >= max_retries:
            return "report"

        return target_node or "experiment"

    return "report"


def build_graph(checkpointer: Optional[Any] = None):
    """Build the LangGraph StateGraph with conditional edges."""
    workflow = StateGraph(ResearchState)

    workflow.add_node("research_lead", research_lead_node)
    workflow.add_node("literature", literature_node)
    workflow.add_node("data", data_node)
    workflow.add_node("hypothesis", hypothesis_node)
    workflow.add_node("experiment", experiment_node)
    workflow.add_node("critic", critic_node)
    workflow.add_node("report", report_node)

    workflow.set_entry_point("research_lead")

    workflow.add_edge("research_lead", "literature")
    workflow.add_edge("research_lead", "data")  # parallel fan-out
    workflow.add_edge("literature", "hypothesis")
    workflow.add_edge("data", "hypothesis")
    workflow.add_edge("hypothesis", "experiment")
    workflow.add_edge("experiment", "critic")

    workflow.add_conditional_edges(
        "critic",
        should_continue_after_critic,
        {
            "report": "report",
            "experiment": "experiment",
            "hypothesis": "hypothesis",
            "literature": "literature",
        },
    )

    workflow.add_edge("report", END)

    return workflow.compile(checkpointer=checkpointer)