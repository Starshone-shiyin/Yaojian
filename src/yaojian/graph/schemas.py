"""Pydantic schemas for the three LLM step outputs and the final Analysis."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, PrivateAttr, field_validator, model_validator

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
    alleged_breacher_id: str | None = None  # deprecated: legacy outputs only, never compared
    debtor_staff_ids: list[str] = []  # debtor's own staff: their acts are the debtor's performance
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


class Subsumption(BaseModel):
    """One fact placed under one part of an element (事实涵摄)."""
    fact_id: str
    norm_id: str | None = None  # one of the judged item's norm_ids ("<point_id>:<paragraph|all>")
    aspect: str = ""  # which part of the element / norm wording the fact speaks to
    effect: Literal["supports", "contradicts"]
    reasoning: str = ""


def _is_invalid_subsumption(item) -> bool:
    """A dict subsumption whose effect is a string outside the enum is droppable."""
    return (isinstance(item, dict) and isinstance(item.get("effect"), str)
            and item["effect"] not in ("supports", "contradicts"))


def _drop_invalid_subsumption(items):
    """Drop only dict items with an out-of-enum string effect; anything else
    stays and fails validation as before."""
    if not isinstance(items, list):
        return items
    return [s for s in items if not _is_invalid_subsumption(s)]


def _invalid_subsumption_notes(judgments) -> list[str]:
    """Warning notes for items _drop_invalid_subsumption removes, on raw dicts."""
    notes = []
    for j in judgments or []:
        if not isinstance(j, dict):
            continue
        jid = j.get("element_id") or j.get("rule_id") or "?"
        for s in j.get("subsumption") or []:
            if _is_invalid_subsumption(s):
                notes.append(f"丢弃无效涵摄条目：element {jid} fact "
                             f"{s.get('fact_id')} effect={s['effect']}")
    return notes


class ElementJudgment(BaseModel):
    element_id: str
    status: Status = "no_facts"
    fact_ids: list[str] = []
    subsumption: list[Subsumption] = []
    rationale: str = ""
    missing_from_llm: bool = False  # post-validation marker, not an LLM field

    @field_validator("subsumption", mode="before")
    @classmethod
    def _prune_subsumption(cls, v):
        return _drop_invalid_subsumption(v)


class BlockingRuleJudgment(BaseModel):
    rule_id: str
    status: Status = "no_facts"
    fact_ids: list[str] = []
    subsumption: list[Subsumption] = []
    rationale: str = ""
    missing_from_llm: bool = False

    @field_validator("subsumption", mode="before")
    @classmethod
    def _prune_subsumption(cls, v):
        return _drop_invalid_subsumption(v)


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
    narrator_ids_used: list[str] | None = None  # null/omitted = not reported; [] = unknown
    _format_notes: list[str] = PrivateAttr(default_factory=list)

    @model_validator(mode="wrap")
    @classmethod
    def _normalize_conflict_objects(cls, data, handler):
        """Losslessly encode only the observed conflict-object shape as text.

        No inference, key selection or semantic repair: all keys/values survive.
        Other type/JSON errors still fail validation and use the bounded retry.
        Private notes cannot be supplied by the model and are not output fields.
        """
        notes = []
        if isinstance(data, dict):
            notes += _invalid_subsumption_notes(data.get("elements"))
            notes += _invalid_subsumption_notes(data.get("quantum_constraints"))
            for d in data.get("defenses") or []:
                if not isinstance(d, dict):
                    continue
                notes += _invalid_subsumption_notes(d.get("elements"))
                notes += _invalid_subsumption_notes(d.get("obligations"))
                notes += _invalid_subsumption_notes(
                    [d["blocking_rule"]] if isinstance(d.get("blocking_rule"), dict) else [])
        if isinstance(data, dict) and isinstance(data.get("perspective_conflicts"), list):
            conflicts = []
            for index, item in enumerate(data["perspective_conflicts"]):
                allowed = {"issue", "description", "type", "fact_ids"}
                if (isinstance(item, dict) and set(item) <= allowed
                        and any(isinstance(item.get(k), str) and item[k].strip()
                                for k in ("issue", "description"))
                        and all(isinstance(v, str) if k != "fact_ids" else
                                isinstance(v, list) and all(isinstance(f, str) for f in v)
                                for k, v in item.items())):
                    item = json.dumps(item, ensure_ascii=False, sort_keys=True)
                    notes.append(f"perspective_conflicts[{index}]: object preserved as JSON string")
                conflicts.append(item)
            data = {**data, "perspective_conflicts": conflicts}
        result = handler(data)
        result._format_notes = notes
        return result

    @property
    def format_notes(self) -> list[str]:
        return self._format_notes.copy()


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
    subsumption: list[Subsumption] = []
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
    narrator_ids_used: list[str] | None = None
    # Structural consistency never certifies natural-language legal reasoning.
    reasoning_review_status: Literal["required"] = "required"
    reasoning_review_reasons: list[str] = ["自然语言主体指代及事实到法律判断的推理尚未经人工复核"]
    format_notes: list[str] = []
    elements: list[ElementResult] = []
    quantum_constraints: list[ElementResult] = []
    defenses: list[DefenseResult] = []
    non_defenses: list[NonDefenseResult] = []
    basis_norms: list[NormRef] = []
    summary: str = ""
    conclusion: str = ""  # integrated 初步法律结论: elements + defenses + quantum + non-defenses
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
    schema_version: str = "2"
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
