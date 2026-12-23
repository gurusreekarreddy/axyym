"""Pydantic v2 contracts for all 7 agents + WebSocket envelope."""

from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any
from enum import Enum
from datetime import datetime


class RunStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETE = "complete"
    FAILED = "failed"
    PARTIAL = "partial"


class CriticVerdict(str, Enum):
    PASS = "pass"
    REVISE = "revise"


class FailureCode(str, Enum):
    BAD_STAT_ASSUMPTION = "bad_stat_assumption"
    UNTESTABLE_HYPOTHESIS = "untestable_hypothesis"
    MISSING_CITATION = "missing_citation"
    NUMERIC_MISMATCH = "numeric_mismatch"
    STATS_ERROR = "stats_error"


class RegistrationTier(str, Enum):
    CONFIRMATORY = "confirmatory"
    EXPLORATORY = "exploratory"


class EpistemicTier(str, Enum):
    TIER_1_ASSOC = "tier_1_assoc"
    TIER_2_ADJ_ASSOC = "tier_2_adj_assoc"
    TIER_3_CAUSAL = "tier_3_causal"


# ---------- Run Envelope ----------

class RunCreate(BaseModel):
    research_question: str = Field(..., min_length=1)
    csv_filename: str
    csv_hash: str
    csv_schema: Optional[Dict[str, Any]] = None


class RunResponse(BaseModel):
    run_id: str
    status: RunStatus


# ---------- Agent Output Contracts ----------

class ResearchLeadOutput(BaseModel):
    sub_questions: List[str]
    literature_keywords: List[str]
    candidate_variables: List[str]
    required_tests: List[str]


class LiteratureOutput(BaseModel):
    papers: List[Dict[str, Any]]
    key_findings: List[str]
    verified_by_tool: bool = True


class DataOutput(BaseModel):
    column_stats: Dict[str, Dict[str, float]]
    distributions: Dict[str, List[float]]
    shape: Dict[str, int]
    verified_by_python: bool = True


class HypothesisOutput(BaseModel):
    hypotheses: List[Dict[str, Any]]
    verified_by_python: bool = False


class ExperimentOutput(BaseModel):
    execution_plan: str
    results: Dict[str, Any]
    warnings: List[str]
    verified_by_python: bool = True


class CriticOutput(BaseModel):
    verdict: CriticVerdict
    rubric_scores: Dict[str, float]
    failure_code: Optional[FailureCode] = None
    target_node: Optional[str] = None
    feedback: str
    suspected_confounder: Optional[str] = None


class ReportOutput(BaseModel):
    markdown: str
    artifact_citations: List[Dict[str, str]]
    unresolved_limitations: List[str]
    confirmatory_section: str
    exploratory_section: str
    background_section: str


# ---------- Auth ----------

class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=1)
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=6)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=1)


class UserOut(BaseModel):
    user_id: str
    name: str
    email: str


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


# ---------- Phebi (optional, included for Phase 2 readiness) ----------

class PhebiCueCreate(BaseModel):
    run_id: str
    cue_type: str  # hello | heads_up | try_this | science_win | almost_there | ta_da | oopsie
    message: str
    simple_explanation: str
    mood: str = "idle"
    trigger_node: Optional[str] = None


class PhebiCueResponse(BaseModel):
    cue_id: str
    message: str
    simple_explanation: str
    mood: str
    shown_at: str


class PhebiAskRequest(BaseModel):
    run_id: str
    text: str
    source: str = "text"  # text | voice


class PhebiAskResponse(BaseModel):
    reply: str
    mood: str = "idle"


# ---------- WebSocket Envelope ----------

class WSMessage(BaseModel):
    type: str  # sync_state | node_start | node_end | experiment_result | critic_result | audit_pass | audit_fail | null_result_triggered | report_complete | phebi_cue | phebi_reply | run_paused | run_cancelled | ping | error
    run_id: str
    request_id: str
    payload: Dict[str, Any]
    timestamp: str