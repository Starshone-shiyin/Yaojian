"""Pydantic schemas for the three LLM step outputs and the final Analysis."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

Status = Literal["supported", "contradicted", "unclear", "no_facts"]
Certainty = Literal["stated", "uncertain"]


class Participant(BaseModel):
    """Request-local identity proposed by extraction, not an adjudicated fact."""
    id: str
    label: str
    aliases: list[str] = []
    source_span: str
    certainty: Certainty = "uncertain"


class Fact(BaseModel):
    id: str
    statement: str
    actor: str | None = None
    actor_ids: list[str] = []  # candidate identities; empty means unidentified
    source_span: str
    certainty: Certainty = "stated"
    span_valid: bool = True  # set by post-validation


class ExtractedFacts(BaseModel):
    facts: list[Fact]
    requests: list[str] = []
    participants: list[Participant] = []
    narrator_ids: list[str] = []  # candidates, never implicitly the claimant


class ClaimPerspective(BaseModel):
    """One candidate direction and the specific performance it concerns."""
    claimant_id: str | None = None
    respondent_id: str | None = None
    obligation: str = ""
    creditor_id: str | None = None
    debtor_id: str | None = None
    alleged_breacher_id: str | None = None
    third_party_ids: list[str] = []
    fact_ids: list[str] = []
    conduct_fact_ids: list[str] = []  # facts identifying the alleged actor, not element subsumption
    certainty: Certainty = "uncertain"


class SelectedClaim(BaseModel):
    claim_id: str
    reason: str = ""
    fact_ids: list[str] = []
    perspectives: list[ClaimPerspective] = []
    instance_id: str = ""  # assigned by pipeline, not trusted from the model


class ClaimSelection(BaseModel):
    selected: list[SelectedClaim] = []
    uncovered_requests: list[str] = []


class ElementJudgment(BaseModel):
    element_id: str
    status: Status = "no_facts"
    fact_ids: list[str] = []
    rationale: str = ""
    missing_from_llm: bool = False  # post-validation marker, not an LLM field


class BlockingRuleJudgment(BaseModel):
    rule_id: str
    status: Status = "no_facts"
    fact_ids: list[str] = []
    rationale: str = ""
    missing_from_llm: bool = False


class DefenseJudgment(BaseModel):
    defense_id: str
    raised: bool = False
    elements: list[ElementJudgment] = []
    obligations: list[ElementJudgment] = []
    blocking_rule: BlockingRuleJudgment | None = None
    missing_from_llm: bool = False


class NonDefenseJudgment(BaseModel):
    non_defense_id: str
    triggered: bool = False
    fact_ids: list[str] = []
    rationale: str = ""
    missing_from_llm: bool = False


class ElementMapping(BaseModel):
    elements: list[ElementJudgment] = []
    quantum_constraints: list[ElementJudgment] = []
    defenses: list[DefenseJudgment] = []
    non_defenses: list[NonDefenseJudgment] = []
    open_questions: list[str] = []
    perspective_used: ClaimPerspective | None = None
    perspective_conflicts: list[str] = []


class NormRef(BaseModel):
    law_name: str
    article_no: int
    article_label: str
    text: str
    role: str | None = None
    point_id: str | None = None
    paragraph: int | None = None


class ElementResult(BaseModel):
    element_id: str
    label: str
    status: Status
    fact_ids: list[str] = []
    rationale: str = ""
    norms: list[NormRef] = []
    burden: str | None = None
    effect_if_unmet: str | None = None  # obligations only
    missing_from_llm: bool = False


class DefenseResult(BaseModel):
    defense_id: str
    label: str
    kind: str | None = None
    raised: bool
    elements: list[ElementResult] = []
    obligations: list[ElementResult] = []
    blocking_rule: ElementResult | None = None
    effect: str | None = None
    summary: str = ""
    missing_from_llm: bool = False


class NonDefenseResult(BaseModel):
    non_defense_id: str
    label: str
    triggered: bool
    fact_ids: list[str] = []
    rationale: str = ""
    note: str | None = None
    norms: list[NormRef] = []
    missing_from_llm: bool = False


class ClaimAnalysis(BaseModel):
    claim_id: str
    label: str
    selection_reason: str = ""
    selection_fact_ids: list[str] = []
    instance_id: str = ""
    perspectives: list[ClaimPerspective] = []
    perspective_used: ClaimPerspective | None = None
    perspective_status: Literal["consistent", "needs_review"] = "needs_review"
    perspective_issues: list[str] = []
    elements: list[ElementResult] = []
    quantum_constraints: list[ElementResult] = []
    defenses: list[DefenseResult] = []
    non_defenses: list[NonDefenseResult] = []
    basis_norms: list[NormRef] = []
    summary: str = ""
    potential_issues: list[str] = []
    needs_evidence: list[str] = []
    open_questions: list[str] = []


class GraphNode(BaseModel):
    id: str
    type: str
    label: str
    status: str | None = None
    norms: list[str] = []


class GraphEdge(BaseModel):
    source: str
    target: str
    label: str


class Analysis(BaseModel):
    question: str
    facts: list[Fact]
    participants: list[Participant] = []
    narrator_ids: list[str] = []
    requests: list[str] = []
    selected_claims: list[ClaimAnalysis] = []
    uncovered_requests: list[str] = []
    related_norms: list[NormRef] = []
    warnings: list[str] = []
    graph: dict = {"nodes": [], "edges": []}
    mermaid: str = ""
