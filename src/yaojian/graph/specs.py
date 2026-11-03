"""Claim spec models (mirrors config/claims/*.json)."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel


class BasisRef(BaseModel):
    law_name: str
    article_no: int
    role: str | None = None


class ElementSpec(BaseModel):
    id: str
    label: str
    meaning: str | None = None
    basis: list[BasisRef] = []
    burden: str | None = None
    limits_amount_only: bool = False
    fact_hints: list[str] = []


class DefenseElementSpec(BaseModel):
    id: str
    label: str
    basis: list[BasisRef] = []


class BlockingRuleSpec(BaseModel):
    id: str
    label: str
    basis: BasisRef


class DefenseSpec(BaseModel):
    id: str
    label: str
    kind: str | None = None
    raised_by: str | None = None
    basis: list[BasisRef] = []
    elements: list[DefenseElementSpec] = []
    blocking_rule: BlockingRuleSpec | None = None
    effect: str | None = None


class NonDefense(BaseModel):
    label: str
    basis: BasisRef
    note: str | None = None


class ClaimSpec(BaseModel):
    id: str
    version: str | None = None
    status: str | None = None
    label: str
    request_template: str | None = None
    applies_when: str
    basis: list[BasisRef] = []
    elements: list[ElementSpec] = []
    defenses: list[DefenseSpec] = []
    non_defenses: list[NonDefense] = []
    out_of_corpus_authorities: list[dict] = []


def load_claim_specs(dir: str | Path = "config/claims") -> dict[str, ClaimSpec]:
    specs: dict[str, ClaimSpec] = {}
    for path in sorted(Path(dir).glob("*.json")):
        spec = ClaimSpec.model_validate(json.loads(path.read_text(encoding="utf-8")))
        specs[spec.id] = spec
    if not specs:
        raise RuntimeError(f"no claim specs found in {dir}")
    return specs
