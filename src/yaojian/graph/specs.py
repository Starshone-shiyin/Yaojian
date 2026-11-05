"""Claim spec models (mirrors config/claims/*.json, v2 schema)."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, model_validator


class BasisRef(BaseModel):
    law_name: str
    article_no: int
    paragraph: int | None = None  # 1-based
    role: str | None = None


class ElementSpec(BaseModel):
    id: str
    label: str
    meaning: str | None = None
    basis: list[BasisRef] = []
    burden: str  # required — no inheritance from raised_by
    fact_hints: list[str] = []


class DefenseElementSpec(BaseModel):
    id: str
    label: str
    burden: str
    basis: list[BasisRef] = []


class ObligationSpec(BaseModel):
    """附随义务 — NOT a conjunctive element of the defense."""
    id: str
    label: str
    burden: str
    basis: list[BasisRef] = []
    effect_if_unmet: str | None = None


class BlockingRuleSpec(BaseModel):
    id: str
    label: str
    burden: str
    basis: BasisRef


class DefenseSpec(BaseModel):
    id: str
    label: str
    kind: str | None = None
    raised_by: str | None = None
    basis: list[BasisRef] = []
    elements: list[DefenseElementSpec] = []
    obligations: list[ObligationSpec] = []
    blocking_rule: BlockingRuleSpec | None = None
    effect: str | None = None
    # Element whose explicit `contradicted` means no fact in the narrative can
    # trigger the defense: post-validation then sets raised=false.
    trigger_element: str | None = None

    @model_validator(mode="after")
    def _trigger_element_known(self) -> "DefenseSpec":
        if self.trigger_element and self.trigger_element not in {e.id for e in self.elements}:
            raise ValueError(f"{self.id}: trigger_element {self.trigger_element!r} "
                             "is not one of its elements")
        return self


class CannotSupport(BaseModel):
    defense_id: str
    element_ids: list[str] = []


class NonDefense(BaseModel):
    id: str
    label: str
    basis: BasisRef
    note: str | None = None
    trigger_hint: str | None = None
    cannot_support: list[CannotSupport] = []


class ClaimSpec(BaseModel):
    id: str
    version: str | None = None
    status: str | None = None
    label: str
    request_template: str | None = None
    applies_when: str
    basis: list[BasisRef] = []
    elements: list[ElementSpec] = []
    quantum_constraints: list[ElementSpec] = []
    defenses: list[DefenseSpec] = []
    non_defenses: list[NonDefense] = []
    notes: list[str] = []
    out_of_corpus_authorities: list[dict] = []


def load_claim_specs(dir: str | Path = "config/claims") -> dict[str, ClaimSpec]:
    specs: dict[str, ClaimSpec] = {}
    for path in sorted(Path(dir).glob("*.json")):
        spec = ClaimSpec.model_validate(json.loads(path.read_text(encoding="utf-8")))
        specs[spec.id] = spec
    if not specs:
        raise RuntimeError(f"no claim specs found in {dir}")
    return specs
