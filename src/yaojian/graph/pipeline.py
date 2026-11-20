"""要件图谱 pipeline: facts → claim selection → verified norms → element mapping →
deterministic summary → graph JSON + Mermaid. Plain Python, no agent framework.

v2 spec: claim `elements` are liability elements (all required);
`quantum_constraints` limit 赔偿范围 only; defense `obligations` are 附随义务,
not conjunctive elements of the defense.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from pathlib import Path

from qdrant_client import QdrantClient

from ..config import Settings, get_settings
from ..corpus.parser import int_to_chinese_numeral
from ..retrieve import search
from .llm import get_llm_client
from .perspective import (is_blocking, mapping_issues, prepare_participants, reasoning_review_reasons,
                          selection_issues)
from .schemas import (
    Analysis,
    BlockingRuleJudgment,
    ClaimAnalysis,
    ClaimSelection,
    DefenseJudgment,
    DefenseResult,
    ElementJudgment,
    ElementMapping,
    ElementResult,
    ExtractedFacts,
    Fact,
    GraphEdge,
    GraphNode,
    NonDefenseJudgment,
    NonDefenseResult,
    NormRef,
)
from .specs import BasisRef, ClaimSpec, enabled_from_settings, load_claim_specs

_PROMPTS = Path(__file__).parent / "prompts"

_NO_FACTS = "no_facts"
_EDGE_LABEL = {"supported": "支持", "contradicted": "反驳", "unclear": "存疑"}


def _prompt(name: str) -> str:
    return (_PROMPTS / name).read_text(encoding="utf-8")


def _ws_strip(s: str) -> str:
    return re.sub(r"\s+", "", s)


def _article_label(article_no: int, paragraph: int | None = None) -> str:
    label = f"第{int_to_chinese_numeral(article_no)}条"
    if paragraph is not None:
        label += f"第{int_to_chinese_numeral(paragraph)}款"
    return label


def _norm_point_id(law_name: str, article_no: int) -> str:
    from ..index import norm_point_id
    return norm_point_id(law_name, article_no)


def _fetch_norm(client: QdrantClient, collection: str, ref: BasisRef,
                payload_cache: dict[str, dict] | None = None) -> NormRef:
    """Read an exact configured article/paragraph; cache articles within one request."""
    pid = _norm_point_id(ref.law_name, ref.article_no)
    if payload_cache is None:
        payload_cache = {}
    if pid not in payload_cache:
        recs = client.retrieve(collection_name=collection, ids=[pid], with_payload=True)
        if not recs or str(recs[0].id) != pid:
            raise RuntimeError(
                f"claim spec basis article missing from index: 《{ref.law_name}》"
                f"第{ref.article_no}条 (point {pid}) — fix the claim config"
            )
        payload_cache[pid] = recs[0].payload or {}
    p = payload_cache[pid]
    text = p.get("text", "")
    if ref.paragraph is not None:
        paras = p.get("paragraphs")
        if not isinstance(paras, list) or not (1 <= ref.paragraph <= len(paras)):
            raise RuntimeError(
                f"claim spec basis paragraph out of range: 《{ref.law_name}》"
                f"第{ref.article_no}条第{ref.paragraph}款 "
                "— fix the claim config"
            )
        text = paras[ref.paragraph - 1]
    if not isinstance(text, str) or not text.strip():
        raise RuntimeError(
            f"claim spec basis text missing or empty: 《{ref.law_name}》"
            f"{_article_label(ref.article_no, ref.paragraph)} (point {pid})")
    return NormRef(
        law_name=ref.law_name,
        article_no=ref.article_no,
        article_label=_article_label(ref.article_no, ref.paragraph),
        text=text,
        role=ref.role,
        point_id=pid,
        paragraph=ref.paragraph,
    )


def _fill(template: str, **kwargs: str) -> str:
    out = template
    for k, v in kwargs.items():
        out = out.replace("{" + k + "}", v)
    return out


def _spec_for_llm(spec: ClaimSpec, resolve_norm: Callable[[BasisRef], NormRef]) -> str:
    """Bind every configured basis to verified text before calling the mapper.

    IDs distinguish whole articles from paragraphs; roles remain reference-local
    in the public results. Out-of-corpus authorities are not verified bases.
    """
    norms: dict[str, dict] = {}

    def norm_ids(refs: list[BasisRef]) -> list[str]:
        ids = []
        for ref in refs:
            norm = resolve_norm(ref)
            nid = _norm_id(ref)
            norms[nid] = {"norm_id": nid, **norm.model_dump(exclude={"role"})}
            if nid not in ids:
                ids.append(nid)
        return ids

    d = {
        "id": spec.id,
        "label": spec.label,
        "norm_ids": norm_ids(spec.basis),
        "guidance": spec.guidance,
        "elements": [
            {"id": e.id, "label": e.label, "meaning": e.meaning,
             "norm_ids": norm_ids(e.basis)}
            for e in spec.elements
        ],
        "quantum_constraints": [
            {"id": e.id, "label": e.label, "meaning": e.meaning,
             "norm_ids": norm_ids(e.basis)}
            for e in spec.quantum_constraints
        ],
        "defenses": [
            {
                "id": df.id, "label": df.label, "kind": df.kind,
                "norm_ids": norm_ids(df.basis),
                "elements": [{"id": de.id, "label": de.label,
                              "norm_ids": norm_ids(de.basis)} for de in df.elements],
                "obligations": [{"id": o.id, "label": o.label,
                                 "norm_ids": norm_ids(o.basis)} for o in df.obligations],
                **({"blocking_rule": {"id": df.blocking_rule.id, "label": df.blocking_rule.label,
                                      "norm_ids": norm_ids([df.blocking_rule.basis])}}
                   if df.blocking_rule else {}),
                "effect": df.effect,
            }
            for df in spec.defenses
        ],
        "non_defenses": [
            {"id": nd.id, "label": nd.label, "trigger_hint": nd.trigger_hint,
             "norm_ids": norm_ids([nd.basis])}
            for nd in spec.non_defenses
        ],
    }
    d["verified_norms"] = list(norms.values())
    return json.dumps(d, ensure_ascii=False, indent=1)


def _missing_items(mapping: ElementMapping, spec: ClaimSpec) -> list[str]:
    """Spec items absent from a parseable mapping. Ids placed in the wrong
    list count as present (_route_groups moves them); only sub-items of a
    defense with raised=true are required (raised=false forces no_facts)."""
    problems: list[str] = []
    top_judged = {j.element_id for j in mapping.elements + mapping.quantum_constraints}
    missing_el = [e.id for e in spec.elements if e.id not in top_judged]
    if missing_el:
        problems.append(f"elements: {', '.join(missing_el)}")
    missing_q = [e.id for e in spec.quantum_constraints if e.id not in top_judged]
    if missing_q:
        problems.append(f"quantum_constraints: {', '.join(missing_q)}")
    seen_defenses = {dj.defense_id for dj in mapping.defenses}
    missing_d = [d.id for d in spec.defenses if d.id not in seen_defenses]
    if missing_d:
        problems.append(f"defenses: {', '.join(missing_d)}")
    missing_nd = [n.id for n in spec.non_defenses
                  if n.id not in {j.non_defense_id for j in mapping.non_defenses}]
    if missing_nd:
        problems.append(f"non_defenses: {', '.join(missing_nd)}")
    judged = {dj.defense_id: dj for dj in mapping.defenses}
    for ds in spec.defenses:
        dj = judged.get(ds.id)
        if dj is None or not dj.raised:
            continue
        sub = {j.element_id for j in dj.elements + dj.obligations}
        missing_e = [e.id for e in ds.elements if e.id not in sub]
        if missing_e:
            problems.append(f"{ds.id}.elements: {', '.join(missing_e)}")
        missing_o = [o.id for o in ds.obligations if o.id not in sub]
        if missing_o:
            problems.append(f"{ds.id}.obligations: {', '.join(missing_o)}")
        if ds.blocking_rule and dj.blocking_rule is None:
            problems.append(f"{ds.id}.blocking_rule")
    return problems


def _norm_id(ref: BasisRef) -> str:
    """Stable id of a configured basis: whole article or one paragraph."""
    return f"{_norm_point_id(ref.law_name, ref.article_no)}:{ref.paragraph if ref.paragraph is not None else 'all'}"


def _allowed_norms(spec: ClaimSpec) -> dict[str, set[str]]:
    """Judged-item path -> norm_ids it may cite in subsumption. Paths match the
    warning prefixes used in _validate_mapping: `<element_id>` for claim-level
    items, `<defense_id>/<id>` for defense sub-items and blocking rules."""
    out = {e.id: {_norm_id(b) for b in e.basis} for e in spec.elements + spec.quantum_constraints}
    for d in spec.defenses:
        for e in d.elements + d.obligations:
            out[f"{d.id}/{e.id}"] = {_norm_id(b) for b in e.basis}
        if d.blocking_rule:
            out[f"{d.id}/blocking_rule"] = {_norm_id(d.blocking_rule.basis)}
    return out


def _fix_judgment(j: ElementJudgment, valid_fact_ids: set[str],
                  warnings: list[str], prefix: str,
                  allowed_norms: set[str] | None = None) -> ElementJudgment:
    bad = [f for f in j.fact_ids if f not in valid_fact_ids]
    if bad:
        j.fact_ids = [f for f in j.fact_ids if f in valid_fact_ids]
        warnings.append(f"{prefix}: removed unknown fact ids {bad}")
    bad_s = [s.fact_id for s in j.subsumption if s.fact_id not in valid_fact_ids]
    if bad_s:
        j.subsumption = [s for s in j.subsumption if s.fact_id in valid_fact_ids]
        warnings.append(f"{prefix}: removed subsumption for unknown fact ids {bad_s}")
    if allowed_norms is not None:
        for s in j.subsumption:
            if s.norm_id is not None and s.norm_id not in allowed_norms:
                warnings.append(f"{prefix}: subsumption norm_id {s.norm_id!r} not linked to this item -> null")
                s.norm_id = None
    # facts placed under the element are cited facts, even if fact_ids omitted them
    j.fact_ids += [fid for fid in dict.fromkeys(s.fact_id for s in j.subsumption)
                   if fid not in j.fact_ids]
    if j.status != _NO_FACTS and not j.fact_ids:
        warnings.append(f"{prefix}: {j.status} with no fact ids -> no_facts")
        j.status = _NO_FACTS
    if j.status == _NO_FACTS and j.fact_ids:
        warnings.append(f"{prefix}: no_facts with fact ids -> ids dropped")
        j.fact_ids, j.subsumption = [], []
    # advisory only: never rewrite status from derived signals
    effect = {"supported": "supports", "contradicted": "contradicts"}.get(j.status)
    if effect and j.subsumption and not any(s.effect == effect for s in j.subsumption):
        warnings.append(f"{prefix}: subsumption does not support status {j.status} -> review")
    return j


def _route_groups(lists: list[tuple[str, list[ElementJudgment]]],
                  groups: list[tuple[str, list[str]]],
                  valid_fact_ids: set[str], warnings: list[str],
                  prefix: str, allowed: dict[str, set[str]] | None = None,
                  path: str = "") -> dict[str, list[ElementJudgment]]:
    """Route pooled judgments to their spec group by id.

    `lists` = [(list_name, judgments)] as the LLM returned them;
    `groups` = [(group_name, [spec ids in order])]. A judgment in the wrong
    list is accepted into its correct group with a `misplaced` warning;
    unknown ids are dropped; spec ids the LLM omitted become no_facts with
    `missing_from_llm` + warning. Output preserves spec order.
    """
    id_to_group = {eid: gname for gname, ids in groups for eid in ids}
    out: dict[str, dict[str, ElementJudgment]] = {g: {} for g, _ in groups}
    for lname, items in lists:
        for j in items:
            g = id_to_group.get(j.element_id)
            if g is None:
                warnings.append(f"{prefix}: dropped unknown element_id {j.element_id!r}")
                continue
            if g != lname:
                warnings.append(f"{prefix}/{j.element_id}: misplaced in {lname} -> moved to {g}")
            j.missing_from_llm = "status" not in j.model_fields_set
            if j.missing_from_llm:
                warnings.append(f"{prefix}/{j.element_id}: status missing_from_llm -> no_facts")
            out[g][j.element_id] = _fix_judgment(
                j, valid_fact_ids, warnings, f"{prefix}/{j.element_id}",
                None if allowed is None else allowed.get(f"{path}{j.element_id}", set()))
    for gname, ids in groups:
        for eid in ids:
            if eid not in out[gname]:
                warnings.append(f"{prefix}/{eid}: missing_from_llm -> no_facts")
                out[gname][eid] = ElementJudgment(element_id=eid, status=_NO_FACTS,
                                                  missing_from_llm=True)
    return {g: [out[g][eid] for eid in ids] for g, ids in groups}


def _validate_mapping(mapping: ElementMapping, spec: ClaimSpec,
                      valid_fact_ids: set[str], warnings: list[str],
                      claim_id: str,
                      uncertain_fact_ids: set[str] = frozenset()) -> ElementMapping:
    """Post-validation of LLM element mapping; every fix recorded in warnings."""
    allowed = _allowed_norms(spec)
    routed = _route_groups(
        [("elements", mapping.elements), ("quantum_constraints", mapping.quantum_constraints)],
        [("elements", [e.id for e in spec.elements]),
         ("quantum_constraints", [e.id for e in spec.quantum_constraints])],
        valid_fact_ids, warnings, claim_id, allowed)
    mapping.elements = routed["elements"]
    mapping.quantum_constraints = routed["quantum_constraints"]

    spec_defenses = {d.id: d for d in spec.defenses}
    out_defenses: list[DefenseJudgment] = []
    seen_d: set[str] = set()
    for dj in mapping.defenses:
        if dj.defense_id not in spec_defenses:
            warnings.append(f"{claim_id}: dropped unknown defense_id {dj.defense_id!r}")
            continue
        dspec = spec_defenses[dj.defense_id]
        prefix = f"{claim_id}/{dj.defense_id}"
        dj.missing_from_llm = "raised" not in dj.model_fields_set
        if dj.missing_from_llm:
            warnings.append(f"{prefix}: raised missing_from_llm -> raised=false")
        routed = _route_groups(
            [("elements", dj.elements), ("obligations", dj.obligations)],
            [("elements", [e.id for e in dspec.elements]),
             ("obligations", [o.id for o in dspec.obligations])],
            valid_fact_ids, warnings, prefix, allowed, f"{dj.defense_id}/")
        dj.elements = routed["elements"]
        dj.obligations = routed["obligations"]
        if dj.blocking_rule is not None:
            br = dj.blocking_rule
            if dspec.blocking_rule is None:
                warnings.append(f"{prefix}: blocking_rule not in spec -> dropped")
                dj.blocking_rule = None
            else:
                if br.rule_id != dspec.blocking_rule.id:
                    warnings.append(
                        f"{prefix}: blocking_rule id {br.rule_id!r} "
                        f"!= spec {dspec.blocking_rule.id!r} -> corrected")
                    br.rule_id = dspec.blocking_rule.id
                br.missing_from_llm = "status" not in br.model_fields_set
                if br.missing_from_llm:
                    warnings.append(f"{prefix}/blocking_rule: status missing_from_llm -> no_facts")
                _fix_judgment(br, valid_fact_ids, warnings, f"{prefix}/blocking_rule",
                              allowed.get(f"{dj.defense_id}/blocking_rule", set()))
        elif dspec.blocking_rule is not None:
            warnings.append(f"{prefix}: blocking_rule missing_from_llm -> no_facts")
            dj.blocking_rule = BlockingRuleJudgment(rule_id=dspec.blocking_rule.id, status=_NO_FACTS,
                                                    missing_from_llm=True)
        if not dj.raised:
            # an explicit raised=false logically determines no_facts for every
            # sub-judgment: those are derived answers, not abstentions
            subs = dj.elements + dj.obligations + ([dj.blocking_rule] if dj.blocking_rule else [])
            for j in subs:
                if j.status != _NO_FACTS:
                    jid = getattr(j, "element_id", None) or "blocking_rule"
                    warnings.append(f"{prefix}/{jid}: raised=false -> forced no_facts")
                    j.status = _NO_FACTS
                    j.fact_ids, j.subsumption = [], []
                if not dj.missing_from_llm:
                    j.missing_from_llm = False
        seen_d.add(dj.defense_id)
        out_defenses.append(dj)
    for d in spec.defenses:
        if d.id not in seen_d:
            warnings.append(f"{claim_id}/{d.id}: defense missing from LLM output -> raised=false")
            dj = DefenseJudgment(
                defense_id=d.id, raised=False, missing_from_llm=True,
                elements=[ElementJudgment(element_id=e.id, status=_NO_FACTS, missing_from_llm=True)
                          for e in d.elements],
                obligations=[ElementJudgment(element_id=o.id, status=_NO_FACTS, missing_from_llm=True)
                             for o in d.obligations],
                blocking_rule=(BlockingRuleJudgment(rule_id=d.blocking_rule.id, status=_NO_FACTS,
                                                    missing_from_llm=True)
                               if d.blocking_rule else None),
            )
            out_defenses.append(dj)
    order_d = {d.id: i for i, d in enumerate(spec.defenses)}
    out_defenses.sort(key=lambda j: order_d[j.defense_id])
    mapping.defenses = out_defenses

    spec_nd = {nd.id for nd in spec.non_defenses}
    out_nd: list[NonDefenseJudgment] = []
    seen_nd: set[str] = set()
    for nj in mapping.non_defenses:
        if nj.non_defense_id not in spec_nd:
            warnings.append(f"{claim_id}: dropped unknown non_defense_id {nj.non_defense_id!r}")
            continue
        bad = [f for f in nj.fact_ids if f not in valid_fact_ids]
        if bad:
            nj.fact_ids = [f for f in nj.fact_ids if f in valid_fact_ids]
            warnings.append(f"{claim_id}/{nj.non_defense_id}: removed unknown fact ids {bad}")
        nj.missing_from_llm = "triggered" not in nj.model_fields_set
        if nj.missing_from_llm:
            warnings.append(f"{claim_id}/{nj.non_defense_id}: triggered missing_from_llm -> false")
        if nj.triggered and not nj.fact_ids:
            warnings.append(f"{claim_id}/{nj.non_defense_id}: triggered with no fact ids -> triggered=false")
            nj.triggered = False
        if nj.non_defense_id in seen_nd:
            warnings.append(f"{claim_id}: duplicate non_defense_id {nj.non_defense_id!r} -> first kept")
            continue
        seen_nd.add(nj.non_defense_id)
        out_nd.append(nj)
    for nd in spec.non_defenses:
        if nd.id not in seen_nd:
            warnings.append(f"{claim_id}/{nd.id}: non_defense missing_from_llm -> triggered=false")
            out_nd.append(NonDefenseJudgment(non_defense_id=nd.id, triggered=False,
                                             missing_from_llm=True))
    order_nd = {nd.id: i for i, nd in enumerate(spec.non_defenses)}
    out_nd.sort(key=lambda j: order_nd[j.non_defense_id])
    mapping.non_defenses = out_nd

    # --- non-defense guard: exact rule — a defense element listed in
    # cannot_support is downgraded only when it is supported AND every one of
    # its supporting fact_ids comes from the triggered non-defense's fact_ids
    # (i.e. the third-party fact alone). Independent supporting facts preserve
    # the element's status.
    nd_by_id = {nd.id: nd for nd in spec.non_defenses}
    for nj in mapping.non_defenses:
        if not nj.triggered:
            continue
        for cs in nd_by_id[nj.non_defense_id].cannot_support:
            dj = next((d for d in mapping.defenses if d.defense_id == cs.defense_id), None)
            if dj is None:
                continue
            for ej in dj.elements:
                if (ej.element_id in cs.element_ids and ej.status == "supported"
                        and set(ej.fact_ids) <= set(nj.fact_ids)):
                    ej.status = "unclear"
                    warnings.append(
                        f"{claim_id}/{dj.defense_id}/{ej.element_id}: non_defense "
                        f"{nj.non_defense_id} alone supports defense -> downgraded to unclear")

    # --- trigger-element rule: a raised defense whose spec trigger element was
    # judged one of the defense's `trigger_reset_statuses` has no triggering
    # fact -> raised=false. The statuses are per-defense: force_majeure resets
    # only on no_facts, so an invoked-but-refuted event stays raised with
    # fm_event contradicted. `unclear` never resets.
    for dj in mapping.defenses:
        dspec = spec_defenses[dj.defense_id]
        if not (dspec.trigger_element and dj.raised):
            continue
        te = next((e for e in dj.elements if e.element_id == dspec.trigger_element), None)
        if te is None or te.missing_from_llm or te.status not in dspec.trigger_reset_statuses:
            continue
        dj.raised = False
        warnings.append(f"{claim_id}/{dj.defense_id}: trigger element {te.element_id} "
                        f"{te.status} -> raised=false")
        for j in dj.elements + dj.obligations + ([dj.blocking_rule] if dj.blocking_rule else []):
            j.status, j.fact_ids, j.subsumption = _NO_FACTS, [], []

    # --- certainty check (advisory): a supported/contradicted judgment resting
    # only on uncertain facts (hearsay, the opposing party's bare assertion) is
    # flagged for human review. It does NOT change the status: extraction's
    # certainty labels proved unstable, and overriding the mapper turned
    # correct judgments into errors (heldout_v3 h06, dev v05); a cached-output
    # ablation on all dev sets showed no case it fixed.
    if uncertain_fact_ids:
        judged = [(claim_id, j) for j in mapping.elements + mapping.quantum_constraints]
        for dj in mapping.defenses:
            judged += [(f"{claim_id}/{dj.defense_id}", j) for j in dj.elements + dj.obligations]
            if dj.blocking_rule:
                judged.append((f"{claim_id}/{dj.defense_id}", dj.blocking_rule))
        for prefix, j in judged:
            if j.status in ("supported", "contradicted") and set(j.fact_ids) <= uncertain_fact_ids:
                jid = getattr(j, "element_id", None) or getattr(j, "rule_id", "")
                warnings.append(f"{prefix}/{jid}: {j.status} only by uncertain facts "
                                f"{j.fact_ids} -> review")
    return mapping


def _defense_summary(dj: DefenseResult) -> str:
    """Elements + blocking_rule only; obligations (附随义务) do not decide."""
    if not dj.raised:
        return "未触发"
    if dj.blocking_rule and dj.blocking_rule.status == "supported":
        return "被阻却"
    if dj.elements and all(e.status == "supported" for e in dj.elements):
        return "可能成立"
    return "待核实"


def _claim_summary(elements: list[ElementResult]) -> str:
    """All spec `elements` are required liability elements (v2: no
    limits_amount_only); quantum_constraints do not decide 成立."""
    if any(e.status == "contradicted" for e in elements):
        return "要件不满足"
    if elements and all(e.status == "supported" for e in elements):
        return "初步成立（待复核）"
    return "待补充事实"


def _claim_conclusion(ca: ClaimAnalysis) -> str:
    """Deterministic 初步法律结论 from already-validated statuses; adds no judgment."""
    if ca.perspective_status == "needs_review":
        return "待核查主体视角，暂不形成结论"
    if ca.summary == "要件不满足":
        bad = "、".join(e.label for e in ca.elements if e.status == "contradicted")
        return f"请求权不成立：{bad}不满足（待复核）"
    if ca.summary != "初步成立（待复核）":
        open_ = "、".join(e.label for e in ca.elements if e.status in ("unclear", _NO_FACTS))
        return f"尚不能得出结论：{open_}待补充或存在争点"
    parts = ["请求权初步成立"]
    for d in ca.defenses:
        if not d.raised:
            continue
        if d.summary == "可能成立":
            parts.append(f"{d.label}可能成立：{d.effect or '影响责任'}")
        elif d.summary == "被阻却":
            parts.append(f"{d.label}被阻却，不影响责任")
        else:
            parts.append(f"{d.label}待核实")
    for q in ca.quantum_constraints:
        if q.status == "contradicted":
            parts.append(f"{q.label}不满足，相应损失不应赔偿")
        elif q.status != "supported":
            parts.append(f"赔偿范围受「{q.label}」限制待定")
    parts += [f"{nd.label}不能免责" for nd in ca.non_defenses if nd.triggered]
    return "；".join(parts)


def _element_label(j: ElementResult, label: str | None = None) -> str:
    """Element label with its configured articles, e.g. 违约（第五百七十七条）."""
    arts = "、".join(dict.fromkeys(n.article_label for n in j.norms))
    return f"{label or j.label}（{arts}）" if arts else (label or j.label)


def _fact_edges(j: ElementResult) -> list[tuple[str, str]]:
    """(fact_id, label) edges: from subsumption when present, else status-based."""
    if j.subsumption:
        out = []
        for s in j.subsumption:
            aspect = s.aspect if len(s.aspect) <= 12 else s.aspect[:11] + "…"
            verb = "支持" if s.effect == "supports" else "否定"
            out.append((s.fact_id, f"{verb}：{aspect}" if aspect else verb))
        return out
    lbl = _EDGE_LABEL.get(j.status)
    return [(fid, lbl) for fid in j.fact_ids] if lbl else []


def _mermaid(analysis: Analysis) -> str:
    def esc(s: str) -> str:
        return (s.replace('"', "'").replace("[", "（").replace("]", "）")
                .replace("|", "／").replace("\n", " "))

    def trunc(s: str, n: int = 30) -> str:
        return s if len(s) <= n else s[: n - 1] + "…"

    def emit_status_node(nid: str, label: str, status: str) -> None:
        prefix = {"unclear": "争点：", "no_facts": "待证："}.get(status, "")
        lines.append(f'    {nid}["{prefix}{esc(label)}"]')
        cls[nid] = status

    def emit_element(nid: str, j: ElementResult, label: str | None = None) -> None:
        emit_status_node(nid, _element_label(j, label), j.status)
        for fid, edge in _fact_edges(j):
            lines.append(f"    {fid} -->|{esc(edge)}| {nid}")

    lines = [
        "flowchart TD",
        "    classDef supported fill:#c8f0c8,stroke:#2a7",
        "    classDef contradicted fill:#f8c8c8,stroke:#c33",
        "    classDef unclear fill:#fff0b8,stroke:#cc0",
        "    classDef no_facts fill:#e0e0e0,stroke:#999",
        "    classDef fact fill:#eef,stroke:#66c",
        "    classDef norm fill:#fde,stroke:#a6a",
        "    classDef non_defense fill:#ffd9b3,stroke:#e60",
        "    classDef conclusion fill:#dde8ff,stroke:#35a",
    ]
    cls: dict[str, str] = {}
    for f in analysis.facts:
        lines.append(f'    {f.id}["{esc(trunc(f.statement))}"]')
        cls[f.id] = "fact"
    for ca in analysis.selected_claims:
        cid = f"C_{ca.instance_id or ca.claim_id}"
        lines.append(f'    {cid}["{esc(ca.label)}\\n{ca.summary}"]')
        for n in ca.basis_norms:
            nid = f"N_{ca.instance_id or ca.claim_id}_{n.article_no}_{n.paragraph or 0}"
            lines.append(f'    {nid}["《{esc(n.law_name)}》{esc(n.article_label)}"]')
            cls[nid] = "norm"
            lines.append(f"    {cid} -->|依据| {nid}")
        for e in ca.elements:
            eid = f"E_{ca.instance_id or ca.claim_id}_{e.element_id}"
            emit_element(eid, e)
            lines.append(f"    {cid} -->|要件| {eid}")
        for e in ca.quantum_constraints:
            qid = f"Q_{ca.instance_id or ca.claim_id}_{e.element_id}"
            emit_element(qid, e)
            lines.append(f"    {cid} -->|赔偿范围限制| {qid}")
        for d in ca.defenses:
            did = f"D_{ca.instance_id or ca.claim_id}_{d.defense_id}"
            lines.append(f'    {did}["抗辩：{esc(d.label)}\\n{d.summary}"]')
            lines.append(f"    {did} -->|抗辩| {cid}")
            for e in d.elements:
                deid = f"DE_{ca.instance_id or ca.claim_id}_{d.defense_id}_{e.element_id}"
                emit_element(deid, e)
                lines.append(f"    {did} -->|要件| {deid}")
            for e in d.obligations:
                oid = f"O_{ca.instance_id or ca.claim_id}_{d.defense_id}_{e.element_id}"
                emit_element(oid, e)
                lines.append(f"    {did} -->|附随义务| {oid}")
            if d.blocking_rule:
                br = d.blocking_rule
                brid = f"BR_{ca.instance_id or ca.claim_id}_{d.defense_id}"
                emit_element(brid, br, f"阻却：{br.label}")
                lines.append(f"    {brid} -->|阻却| {did}")
        for nd in ca.non_defenses:
            if not nd.triggered:
                continue
            ndid = f"ND_{ca.instance_id or ca.claim_id}_{nd.non_defense_id}"
            lines.append(f'    {ndid}["不免责：{esc(nd.label)}"]')
            cls[ndid] = "non_defense"
            lines.append(f"    {ndid} -->|不免责| {cid}")
            for fid in nd.fact_ids:
                lines.append(f"    {fid} -->|触发| {ndid}")
        if ca.conclusion:
            rid = f"R_{ca.instance_id or ca.claim_id}"
            lines.append(f'    {rid}["初步结论：{esc(trunc(ca.conclusion, 60))}"]')
            cls[rid] = "conclusion"
            lines.append(f"    {cid} -->|结论| {rid}")
    by_cls: dict[str, list[str]] = {}
    for nid, c in cls.items():
        by_cls.setdefault(c, []).append(nid)
    for c, ids in by_cls.items():
        lines.append(f"    class {','.join(sorted(ids))} {c}")
    return "\n".join(lines) + "\n"


def _build_graph(analysis: Analysis) -> dict:
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []

    def add_status_edges(j: ElementResult, target: str) -> None:
        for fid, lbl in _fact_edges(j):
            edges.append(GraphEdge(source=fid, target=target, label=lbl))

    for f in analysis.facts:
        nodes.append(GraphNode(id=f.id, type="fact", label=f.statement))
    for ca in analysis.selected_claims:
        cid = f"C_{ca.instance_id or ca.claim_id}"
        nodes.append(GraphNode(id=cid, type="claim", label=ca.label, status=ca.summary,
                               norms=[n.point_id or "" for n in ca.basis_norms]))
        for n in ca.basis_norms:
            nid = f"N_{ca.instance_id or ca.claim_id}_{n.article_no}_{n.paragraph or 0}"
            nodes.append(GraphNode(id=nid, type="norm",
                                   label=f"《{n.law_name}》{n.article_label}", status=None))
            edges.append(GraphEdge(source=cid, target=nid, label="依据"))
        for e in ca.elements:
            eid = f"E_{ca.instance_id or ca.claim_id}_{e.element_id}"
            nodes.append(GraphNode(id=eid, type="element", label=e.label, status=e.status,
                                   norms=[n.point_id or "" for n in e.norms]))
            edges.append(GraphEdge(source=cid, target=eid, label="要件"))
            add_status_edges(e, eid)
        for e in ca.quantum_constraints:
            qid = f"Q_{ca.instance_id or ca.claim_id}_{e.element_id}"
            nodes.append(GraphNode(id=qid, type="quantum_constraint", label=e.label,
                                   status=e.status, norms=[n.point_id or "" for n in e.norms]))
            edges.append(GraphEdge(source=cid, target=qid, label="赔偿范围限制"))
            add_status_edges(e, qid)
        for d in ca.defenses:
            did = f"D_{ca.instance_id or ca.claim_id}_{d.defense_id}"
            nodes.append(GraphNode(id=did, type="defense", label=d.label, status=d.summary))
            edges.append(GraphEdge(source=did, target=cid, label="抗辩"))
            for e in d.elements:
                deid = f"DE_{ca.instance_id or ca.claim_id}_{d.defense_id}_{e.element_id}"
                nodes.append(GraphNode(id=deid, type="defense_element", label=e.label,
                                       status=e.status, norms=[n.point_id or "" for n in e.norms]))
                edges.append(GraphEdge(source=did, target=deid, label="要件"))
                add_status_edges(e, deid)
            for e in d.obligations:
                oid = f"O_{ca.instance_id or ca.claim_id}_{d.defense_id}_{e.element_id}"
                nodes.append(GraphNode(id=oid, type="obligation", label=e.label,
                                       status=e.status, norms=[n.point_id or "" for n in e.norms]))
                edges.append(GraphEdge(source=did, target=oid, label="附随义务"))
                add_status_edges(e, oid)
            if d.blocking_rule:
                br = d.blocking_rule
                brid = f"BR_{ca.instance_id or ca.claim_id}_{d.defense_id}"
                nodes.append(GraphNode(id=brid, type="blocking_rule", label=br.label,
                                       status=br.status, norms=[n.point_id or "" for n in br.norms]))
                edges.append(GraphEdge(source=brid, target=did, label="阻却"))
                add_status_edges(br, brid)
        for nd in ca.non_defenses:
            if not nd.triggered:
                continue
            ndid = f"ND_{ca.instance_id or ca.claim_id}_{nd.non_defense_id}"
            nodes.append(GraphNode(id=ndid, type="non_defense", label=f"不免责：{nd.label}",
                                   status="triggered", norms=[n.point_id or "" for n in nd.norms]))
            edges.append(GraphEdge(source=ndid, target=cid, label="不免责"))
            for fid in nd.fact_ids:
                edges.append(GraphEdge(source=fid, target=ndid, label="触发"))
        if ca.conclusion:
            rid = f"R_{ca.instance_id or ca.claim_id}"
            nodes.append(GraphNode(id=rid, type="conclusion", label=ca.conclusion))
            edges.append(GraphEdge(source=cid, target=rid, label="结论"))
    return {"nodes": [n.model_dump() for n in nodes], "edges": [e.model_dump() for e in edges]}


def analyze(question: str, use_cache: bool = True,
            settings: Settings | None = None, llm=None,
            client: QdrantClient | None = None, specs=None) -> Analysis:
    settings = settings or get_settings()
    llm = llm or get_llm_client(settings)
    client = client or QdrantClient(url=settings.qdrant_url)
    specs = specs or load_claim_specs(enabled=enabled_from_settings(settings))
    warnings: list[str] = []

    # --- a. extract facts ---
    extracted: ExtractedFacts = llm.complete_json(
        _fill(_prompt("extract_facts.md"), question=question), ExtractedFacts,
        use_cache=use_cache)
    if len({f.id for f in extracted.facts}) != len(extracted.facts):
        raise ValueError("duplicate extracted fact IDs: cannot establish unambiguous role sources")
    q_norm = _ws_strip(question)
    valid_facts: list[Fact] = []
    for f in extracted.facts:
        if _ws_strip(f.source_span) and _ws_strip(f.source_span) in q_norm:
            valid_facts.append(f)
        else:
            f.span_valid = False
            warnings.append(f"fact {f.id}: source_span not found verbatim in question -> excluded")
    valid_fact_ids = {f.id for f in valid_facts}
    identity_issues = prepare_participants(extracted, valid_facts, question)
    warnings.extend(f"perspective: {issue}" for issue in identity_issues)

    # --- b. select claims ---
    claims_json = json.dumps(
        [{"id": s.id, "label": s.label, "applies_when": s.applies_when} for s in specs.values()],
        ensure_ascii=False, indent=1)
    facts_json = json.dumps(
        {"facts": [f.model_dump(exclude={"span_valid"}) for f in valid_facts],
         "requests": extracted.requests,
         "participants": [p.model_dump() for p in extracted.participants],
         "narrator_ids": extracted.narrator_ids},
        ensure_ascii=False, indent=1)
    selection: ClaimSelection = llm.complete_json(
        _fill(_prompt("select_claims.md"), claims_json=claims_json, facts_json=facts_json),
        ClaimSelection, use_cache=use_cache)
    chosen: list = []
    for sc in selection.selected:
        if sc.claim_id not in specs:
            warnings.append(f"selection: unknown claim id {sc.claim_id!r} dropped")
            continue
        bad = [fid for fid in sc.fact_ids if fid not in valid_fact_ids]
        if bad:
            sc.fact_ids = [fid for fid in sc.fact_ids if fid in valid_fact_ids]
            warnings.append(f"selection/{sc.claim_id}: removed unknown fact ids {bad}")
        chosen.append(sc)

    # Identity is scoped to this invocation, not the claim type or narrator.
    # Keep legacy graph IDs for a single instance; separate repeated directions.
    for index, sc in enumerate(chosen, 1):
        sc.instance_id = (sc.claim_id if sum(c.claim_id == sc.claim_id for c in chosen) == 1
                          else f"{sc.claim_id}_{index}")

    # --- c. verify ALL selected claims' configured norms before any mapping ---
    # Request-local article cache is shared across claims, paragraphs and report
    # assembly. No global cache: a later request must recheck the current corpus.
    norm_payloads: dict[str, dict] = {}

    def resolve_norm(ref: BasisRef) -> NormRef:
        return _fetch_norm(client, settings.collection, ref, norm_payloads)

    grounded_specs = {
        sc.claim_id: _spec_for_llm(specs[sc.claim_id], resolve_norm) for sc in chosen
    }

    # --- d. map elements using verified norms, definitions and facts ---
    analyses: list[ClaimAnalysis] = []
    for sc in chosen:
        spec = specs[sc.claim_id]
        # Request-level identity issues are shown to the mapper and kept as
        # warnings, but only this claim's own issues gate its conclusion (an
        # excluded participant it references is caught by selection_issues).
        # Advisory issues (see perspective._ADVISORY) are warnings only and are
        # not shown to the mapper, so it does not echo them back as conflicts.
        role_issues = selection_issues(sc, extracted, valid_facts)
        mapping: ElementMapping = llm.complete_json(
            _fill(_prompt("map_elements.md"),
                  claim_json=grounded_specs[sc.claim_id], facts_json=facts_json,
                  selection_json=sc.model_dump_json(),
                  perspective_issues=json.dumps(
                      identity_issues + [i for i in role_issues if is_blocking(i)], ensure_ascii=False)),
            ElementMapping, use_cache=use_cache,
            check=lambda m: _missing_items(m, spec))
        role_issues = list(dict.fromkeys(role_issues + mapping_issues(sc, mapping, extracted, valid_facts)))
        warnings.extend(f"perspective/{sc.instance_id}: {issue}" for issue in role_issues)
        role_issues = [i for i in role_issues if is_blocking(i)]
        warnings.extend(f"format/{sc.instance_id}: {note}" for note in mapping.format_notes)
        mapping = _validate_mapping(
            mapping, spec, valid_fact_ids, warnings, sc.claim_id,
            uncertain_fact_ids={f.id for f in valid_facts if f.certainty == "uncertain"})

        # Reuse the same verified corpus payloads in the unchanged output schema.
        spec_ej = {j.element_id: j for j in mapping.elements}
        elements = [
            ElementResult(
                element_id=es.id, label=es.label, status=spec_ej[es.id].status,
                fact_ids=spec_ej[es.id].fact_ids, subsumption=spec_ej[es.id].subsumption,
                rationale=spec_ej[es.id].rationale,
                norms=[resolve_norm(b) for b in es.basis],
                burden=es.burden, missing_from_llm=spec_ej[es.id].missing_from_llm,
            )
            for es in spec.elements
        ]
        spec_qj = {j.element_id: j for j in mapping.quantum_constraints}
        quantum = [
            ElementResult(
                element_id=es.id, label=es.label, status=spec_qj[es.id].status,
                fact_ids=spec_qj[es.id].fact_ids, subsumption=spec_qj[es.id].subsumption,
                rationale=spec_qj[es.id].rationale,
                norms=[resolve_norm(b) for b in es.basis],
                burden=es.burden, missing_from_llm=spec_qj[es.id].missing_from_llm,
            )
            for es in spec.quantum_constraints
        ]
        dmap = {dj.defense_id: dj for dj in mapping.defenses}
        defenses: list[DefenseResult] = []
        for ds in spec.defenses:
            dj = dmap[ds.id]
            dej = {j.element_id: j for j in dj.elements}
            de_results = [
                ElementResult(
                    element_id=de.id, label=de.label, status=dej[de.id].status,
                    fact_ids=dej[de.id].fact_ids, subsumption=dej[de.id].subsumption,
                    rationale=dej[de.id].rationale,
                    norms=[resolve_norm(b) for b in de.basis],
                    burden=de.burden, missing_from_llm=dej[de.id].missing_from_llm,
                )
                for de in ds.elements
            ]
            obj = {j.element_id: j for j in dj.obligations}
            ob_results = [
                ElementResult(
                    element_id=o.id, label=o.label, status=obj[o.id].status,
                    fact_ids=obj[o.id].fact_ids, subsumption=obj[o.id].subsumption,
                    rationale=obj[o.id].rationale,
                    norms=[resolve_norm(b) for b in o.basis],
                    burden=o.burden, effect_if_unmet=o.effect_if_unmet,
                    missing_from_llm=obj[o.id].missing_from_llm,
                )
                for o in ds.obligations
            ]
            br_result = None
            if ds.blocking_rule:
                brj = dj.blocking_rule or BlockingRuleJudgment(
                    rule_id=ds.blocking_rule.id, status=_NO_FACTS)
                br_result = ElementResult(
                    element_id=ds.blocking_rule.id, label=ds.blocking_rule.label,
                    status=brj.status, fact_ids=brj.fact_ids, subsumption=brj.subsumption,
                    rationale=brj.rationale,
                    norms=[resolve_norm(ds.blocking_rule.basis)],
                    burden=ds.blocking_rule.burden, missing_from_llm=brj.missing_from_llm,
                )
            dres = DefenseResult(
                defense_id=ds.id, label=ds.label, kind=ds.kind, raised=dj.raised,
                elements=de_results, obligations=ob_results,
                blocking_rule=br_result, effect=ds.effect,
                missing_from_llm=dj.missing_from_llm,
            )
            dres.summary = _defense_summary(dres)
            defenses.append(dres)
        ndmap = {nj.non_defense_id: nj for nj in mapping.non_defenses}
        nd_results = []
        for nd in spec.non_defenses:
            nj = ndmap[nd.id]
            nd_results.append(NonDefenseResult(
                non_defense_id=nd.id, label=nd.label, triggered=nj.triggered,
                fact_ids=nj.fact_ids, rationale=nj.rationale, note=nd.note,
                norms=[resolve_norm(nd.basis)] if nj.triggered else [],
                missing_from_llm=nj.missing_from_llm,
            ))
        ca = ClaimAnalysis(
            claim_id=spec.id, label=spec.label,
            selection_reason=sc.reason, selection_fact_ids=sc.fact_ids,
            instance_id=sc.instance_id, perspectives=sc.perspectives,
            perspective_used=mapping.perspective_used,
            perspective_status="needs_review" if role_issues else "consistent",
            perspective_issues=role_issues,
            narrator_ids_used=mapping.narrator_ids_used,
            reasoning_review_reasons=reasoning_review_reasons(mapping, valid_facts),
            format_notes=mapping.format_notes,
            elements=elements, quantum_constraints=quantum, defenses=defenses,
            non_defenses=nd_results,
            basis_norms=[resolve_norm(b) for b in spec.basis],
            open_questions=mapping.open_questions,
        )
        ca.summary = _claim_summary(ca.elements)
        if role_issues:
            # Gate both positive and negative aggregate conclusions. Raw legal
            # labels remain available to the unchanged scorer and human review.
            ca.summary = "待核查主体视角"
            ca.open_questions = list(dict.fromkeys(ca.open_questions + role_issues))
            for defense in ca.defenses:
                defense.summary = "待核查主体视角"
        ca.conclusion = _claim_conclusion(ca)
        ca.potential_issues = (
            [e.label for e in ca.elements + ca.quantum_constraints if e.status == "unclear"]
            + [f"{d.label}：{e.label}" for d in ca.defenses
               for e in d.elements + d.obligations if e.status == "unclear"]
            + [f"{nd.label}：不构成抗辩" for nd in ca.non_defenses if nd.triggered])
        ca.needs_evidence = (
            [e.label for e in ca.elements + ca.quantum_constraints if e.status == _NO_FACTS]
            + [f"{d.label}：{e.label}" for d in ca.defenses
               for e in d.elements + d.obligations if e.status == _NO_FACTS])
        analyses.append(ca)

    # --- e. related norms ---
    related = [
        NormRef(law_name=r.law_name, article_no=r.article_no,
                article_label=r.article_label, text=r.text, point_id=r.point_id)
        for r in search(question, top_k=5, settings=settings, client=client)
    ]

    analysis = Analysis(
        question=question,
        facts=valid_facts + [f for f in extracted.facts if not f.span_valid],
        participants=extracted.participants, narrator_ids=extracted.narrator_ids,
        requests=extracted.requests,
        selected_claims=analyses,
        uncovered_requests=selection.uncovered_requests,
        related_norms=related,
        warnings=warnings,
    )
    analysis.graph = _build_graph(analysis)
    analysis.mermaid = _mermaid(analysis)
    return analysis
