"""Claim spec models (v2 schema) + declarative package/component loader.

Packages live in `config/claims/<claim_id>/claim.json` (optional
`guidance.md`). Shared judgment components live in
`config/components/<id>/component.json` (`{"id", "kind", "spec"}`, optional
`guidance.md`); a claim references one with `{"ref": "<id>"}` inside
`elements` / `quantum_constraints` (kind `element`), `defenses` (kind
`defense`) or `non_defenses` (kind `non_defense`). Refs are resolved at load
time; there are no code plugins.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Literal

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
    # Trigger-element statuses that reset raised -> false. Per-defense:
    # force_majeure resets only on no_facts, so an invoked-but-refuted event
    # keeps raised=true with the trigger element contradicted.
    trigger_reset_statuses: list[Literal["contradicted", "no_facts"]] = [
        "contradicted", "no_facts"]

    @model_validator(mode="after")
    def _trigger_element_known(self) -> "DefenseSpec":
        if self.trigger_element and self.trigger_element not in {e.id for e in self.elements}:
            raise ValueError(f"{self.id}: trigger_element {self.trigger_element!r} "
                             "is not one of its elements")
        if not self.trigger_reset_statuses:
            raise ValueError(f"{self.id}: trigger_reset_statuses must not be empty")
        if len(set(self.trigger_reset_statuses)) != len(self.trigger_reset_statuses):
            raise ValueError(f"{self.id}: trigger_reset_statuses has duplicates")
        if (self.trigger_element is None
                and self.trigger_reset_statuses != ["contradicted", "no_facts"]):
            raise ValueError(f"{self.id}: trigger_reset_statuses without trigger_element")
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
    # Loader-computed (never read from claim.json):
    guidance: str = ""        # claim guidance.md + referenced components', once each
    components: list[str] = []  # component ids, first-reference order
    package_dir: str | None = None


_REF_GROUPS = {"elements": "element", "quantum_constraints": "element",
               "defenses": "defense", "non_defenses": "non_defense"}
_BACKTICK_ID = re.compile(r"`([a-z][a-z0-9_]*)`")
GUIDANCE_VOCAB = {
    "supported", "contradicted", "unclear", "no_facts", "raised", "triggered",
    "blocking_rule", "obligations", "open_questions", "certainty", "uncertain",
    "stated", "elements", "quantum_constraints", "defenses", "non_defenses",
    "rationale", "subsumption", "fact_ids",
}


def enabled_from_settings(settings) -> list[str] | None:
    """Parse Settings.claims (comma-separated) into an `enabled` list."""
    raw = getattr(settings, "claims", "") or ""
    return [s.strip() for s in raw.split(",") if s.strip()] or None


def _claim_ids(spec: ClaimSpec) -> list[str]:
    ids = [e.id for e in spec.elements] + [e.id for e in spec.quantum_constraints]
    for d in spec.defenses:
        ids.append(d.id)
        ids += [e.id for e in d.elements] + [o.id for o in d.obligations]
        if d.blocking_rule:
            ids.append(d.blocking_rule.id)
    ids += [nd.id for nd in spec.non_defenses]
    return ids


def _resolve_package(raw: dict, pkg_dir: Path,
                     components: dict[str, tuple[str, dict, Path]]) -> ClaimSpec:
    name = pkg_dir.name
    used: list[str] = []
    raw = copy.deepcopy(raw)
    for key, kind in _REF_GROUPS.items():
        for i, item in enumerate(raw.get(key) or []):
            if "ref" not in item:
                continue
            if set(item) != {"ref"}:
                raise ValueError(f"{name}: {key} ref {item.get('ref')!r} has extra keys "
                                 f"{sorted(set(item) - {'ref'})} (overrides not allowed)")
            cid = item["ref"]
            if cid not in components:
                raise ValueError(f"{name}: unknown component ref {cid!r} in {key}")
            ckind, cspec, _cdir = components[cid]
            if ckind != kind:
                raise ValueError(f"{name}: ref {cid!r} is kind {ckind!r}, "
                                 f"cannot be used in {key} (needs {kind!r})")
            raw[key][i] = copy.deepcopy(cspec)
            if cid not in used:
                used.append(cid)
    spec = ClaimSpec.model_validate(raw)

    ids = _claim_ids(spec)
    dup = sorted({x for x in ids if ids.count(x) > 1})
    if dup:
        raise ValueError(f"{name}: duplicate ids within claim: {dup}")
    defense_elements = {d.id: {e.id for e in d.elements} for d in spec.defenses}
    for nd in spec.non_defenses:
        for cs in nd.cannot_support:
            if cs.defense_id not in defense_elements:
                raise ValueError(f"{name}: {nd.id}.cannot_support references "
                                 f"unknown defense {cs.defense_id!r}")
            bad = [e for e in cs.element_ids if e not in defense_elements[cs.defense_id]]
            if bad:
                raise ValueError(f"{name}: {nd.id}.cannot_support element ids {bad} "
                                 f"not in defense {cs.defense_id!r}")

    texts = []
    claim_guide = pkg_dir / "guidance.md"
    if claim_guide.exists():
        texts.append(claim_guide.read_text(encoding="utf-8"))
    for cid in used:
        guide = components[cid][2] / "guidance.md"
        if guide.exists():
            texts.append(guide.read_text(encoding="utf-8"))
    spec.guidance = "\n".join(t.strip() for t in texts if t.strip()).strip()
    known = set(ids) | GUIDANCE_VOCAB
    foreign = sorted(t for t in _BACKTICK_ID.findall(spec.guidance) if t not in known)
    if foreign:
        raise ValueError(f"{name}: guidance references unknown ids {foreign}")
    spec.components = used
    spec.package_dir = str(pkg_dir)
    return spec


def load_claim_specs(dir: str | Path = "config/claims",
                     components_dir: str | Path = "config/components",
                     enabled: list[str] | None = None) -> dict[str, ClaimSpec]:
    dir, components_dir = Path(dir), Path(components_dir)
    flat = sorted(dir.glob("*.json"))
    if flat:
        raise ValueError(f"flat claim spec json files are not supported: "
                         f"{[p.name for p in flat]} — use a <id>/claim.json package")

    components: dict[str, tuple[str, dict, Path]] = {}
    if components_dir.exists():
        for cpath in sorted(components_dir.glob("*/component.json")):
            c = json.loads(cpath.read_text(encoding="utf-8"))
            cid = c["id"]
            if cid in components:
                raise ValueError(f"duplicate component id {cid!r}: {cpath}")
            if (c.get("spec") or {}).get("id") != cid:
                raise ValueError(f"component {cid!r}: spec id {(c.get('spec') or {}).get('id')!r} "
                                 "must equal the component id")
            if c.get("kind") not in set(_REF_GROUPS.values()):
                raise ValueError(f"component {cid!r}: unknown kind {c.get('kind')!r}")
            components[cid] = (c["kind"], c["spec"], cpath.parent)

    specs: dict[str, ClaimSpec] = {}
    for pkg in sorted(p for p in dir.iterdir() if p.is_dir()):
        if not (pkg / "claim.json").exists():
            continue
        raw = json.loads((pkg / "claim.json").read_text(encoding="utf-8"))
        spec = _resolve_package(raw, pkg, components)
        if spec.id in specs:
            raise ValueError(f"duplicate claim id {spec.id!r}: {pkg}")
        specs[spec.id] = spec
    if not specs:
        raise RuntimeError(f"no claim specs found in {dir}")
    if enabled is not None:
        unknown = sorted(set(enabled) - set(specs))
        if unknown:
            raise ValueError(f"unknown enabled claim ids {unknown}; "
                             f"available: {sorted(specs)}")
        specs = {i: s for i, s in specs.items() if i in enabled}
    return specs
