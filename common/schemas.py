from pydantic import BaseModel, Field, model_validator
from typing import Optional, Literal, List, Dict, Any


class ServiceInfo(BaseModel):
    """Explicit description of a selectable service in the catalog."""

    id: str
    description: str
    endpoints: List[str] = Field(default_factory=list)


class ProvenanceMetadata(BaseModel):
    """Structured factual provenance and web-search status kept separate from answer text."""

    knowledge_basis: Literal["local_model", "web_grounded", "web_evidence", "mixed", "none"] = "none"
    web_search_status: Literal["not_needed", "completed", "unavailable", "failed", "disabled"] = "not_needed"
    model_id: Optional[str] = None
    knowledge_as_of: str = "unknown"
    sources: List[Any] = Field(default_factory=list)
    retrieved_at: Optional[str] = None
    verification_note: Optional[str] = None


class TraceEvent(BaseModel):
    """Single recorded directed HTTP request or response event."""

    request_id: str
    event_id: str
    call_id: str
    event_type: Literal["request", "response"]
    from_service: str
    from_endpoint: str
    to_service: str
    to_endpoint: str
    http_method: str
    path: str
    step_id: Optional[str] = None
    started_at: str
    completed_at: Optional[str] = None
    duration_ms: Optional[float] = None
    http_status: Optional[int] = None
    outcome: Literal["sent", "success", "error", "timeout"]
    error: Optional[str] = None


class TraceNode(BaseModel):
    """Display metadata for a node that actually appeared in the recorded trace."""

    service_id: str
    endpoint: str
    label: str
    role: Optional[str] = None
    address_source: Literal["configured_registry", "controller_listener", "unavailable"]


class ExecutionTrace(BaseModel):
    """Completed execution trace built strictly from recorded HTTP events."""

    request_id: str
    status: Literal["completed", "partial", "error"]
    mode: Literal["completed_trace"] = "completed_trace"
    controller_endpoint: str
    endpoint_note: str = (
        "Addresses are configured endpoints (not verified remote peer identities). "
        "Outcomes reflect HTTP transport status only, not model verification."
    )
    started_at: str
    completed_at: str
    total_duration_ms: float
    nodes: List[TraceNode] = Field(default_factory=list)
    events: List[TraceEvent] = Field(default_factory=list)
    undispatched_steps: List[Dict[str, Any]] = Field(default_factory=list)


class QueryRequest(BaseModel):
    request_id: str
    query: str
    session_id: Optional[str] = None
    context: Dict[str, Any] = Field(default_factory=dict)


class QueryResponse(BaseModel):
    request_id: str
    node: str
    status: Literal["success", "error", "partial"]
    answer: str
    metadata: Dict[str, Any] = Field(default_factory=dict)


class PlanStep(BaseModel):
    id: str = Field(..., min_length=1)
    service: str = Field(..., min_length=1)
    task: str = Field(..., min_length=1)
    depends_on: List[str] = Field(default_factory=list)
    input: Dict[str, Any] = Field(default_factory=dict)


class Plan(BaseModel):
    request_id: str = Field(..., min_length=1)
    objective: str = Field(..., min_length=1)
    steps: List[PlanStep] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_dag(self) -> "Plan":
        step_ids = [s.id for s in self.steps]
        if len(step_ids) != len(set(step_ids)):
            raise ValueError("Plan step IDs must be unique.")

        id_set = set(step_ids)
        for step in self.steps:
            for dep in step.depends_on:
                if dep == step.id:
                    raise ValueError(f"Step '{step.id}' cannot depend on itself.")
                if dep not in id_set:
                    raise ValueError(f"Step '{step.id}' depends on unknown step '{dep}'.")

        # Verify plan is acyclic (Kahn's algorithm)
        in_degree = {s.id: len(s.depends_on) for s in self.steps}
        dependents: Dict[str, List[str]] = {s.id: [] for s in self.steps}
        for s in self.steps:
            for dep in s.depends_on:
                dependents[dep].append(s.id)

        ready = [sid for sid, deg in in_degree.items() if deg == 0]
        visited = 0
        while ready:
            current = ready.pop()
            visited += 1
            for nxt in dependents[current]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    ready.append(nxt)

        if visited != len(self.steps):
            raise ValueError("Plan contains a dependency cycle.")

        return self


class PlannerRequest(BaseModel):
    request_id: str
    query: str
    session_id: Optional[str] = None
    context: Dict[str, Any] = Field(default_factory=dict)


class PlannerResponse(BaseModel):
    request_id: str
    node: str = "planner"
    status: Literal["success", "error"]
    plan: Optional[Plan] = None
    error: Optional[str] = None
    available_services: List[ServiceInfo] = Field(default_factory=list)
    trace_events: List[TraceEvent] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class StepExecutionResult(BaseModel):
    step_id: str
    service: str
    task: str
    depends_on: List[str] = Field(default_factory=list)
    endpoint: Optional[str] = None
    status: Literal["success", "error", "skipped"]
    answer: str = ""
    error: Optional[str] = None
    latency_ms: Optional[float] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class OrchestratorRequest(BaseModel):
    request_id: str
    query: str
    plan: Plan
    session_id: Optional[str] = None
    context: Dict[str, Any] = Field(default_factory=dict)


class ClaimAssessment(BaseModel):
    """Per-claim verification outcome produced by the report search evaluator."""

    claim_id: str
    claim: str
    status: Literal["supported", "contradicted", "insufficient_evidence", "not_checked"]
    rationale: str
    citation_issue: Optional[str] = None
    sources: List[Dict[str, Any]] = Field(default_factory=list)


class ReportEvaluation(BaseModel):
    """Structured post-generation evaluation kept strictly separate from report content."""

    report_id: str
    request_id: str
    eligible: bool
    eligibility_reason: str
    status: Literal["passed", "passed_with_caveats", "failed", "unavailable"]
    claims_checked: int = 0
    claims_supported: int = 0
    claims_contradicted: int = 0
    claims_unverified: int = 0
    claim_assessments: List[ClaimAssessment] = Field(default_factory=list)
    verification_mode: Optional[Literal["ddgs_snippet_verification"]] = None
    search_provider: Optional[str] = None
    search_model: Optional[str] = None
    evaluated_at: str
    sources: List[Dict[str, Any]] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    unavailable_reason: Optional[str] = None
    repair_recommendation: Optional[str] = None


class OrchestratorResponse(BaseModel):
    request_id: str
    node: str = "orchestrator"
    status: Literal["success", "error", "partial"]
    plan: Plan
    step_results: List[StepExecutionResult] = Field(default_factory=list)
    answer: str = ""
    trace_events: List[TraceEvent] = Field(default_factory=list)
    evaluations: List[Dict[str, Any]] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)
