"""要件图谱 v1 pipeline: facts → claim selection → element mapping → norms →
deterministic summary → graph JSON + Mermaid. Plain Python, no agent framework."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

from qdrant_client import QdrantClient

from ..config import Settings, get_settings
from ..corpus.parser import int_to_chinese_numeral
from ..retrieve import search
from .llm import get_llm_client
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
    NormRef,
)
from .specs import BasisRef, ClaimSpec, load_claim_specs

_PROMPTS = Path(__file__).parent / "prompts"

_NO_FACTS = "no_facts"
_EDGE_LABEL = {"supported": "支持", "contradicted": "反驳", "unclear": "存疑"}


def _prompt(name: str) -> str:
    return (_PROMPTS / name).read_text(encoding="utf-8")


def _ws_strip(s: str) -> str:
    return re.sub(r"\s+", "", s)


def _article_label(article_no: int) -> str:
    return f"第{int_to_chinese_numeral(article_no)}条"


def _norm_point_id(law_name: str, article_no: int) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{law_name}|{_article_label(article_no)}"))


def _fetch_norm(client: QdrantClient, collection: str, ref: BasisRef) -> NormRef:
    pid = _norm_point_id(ref.law_name, ref.article_no)
    recs = client.retrieve(collection_name=collection, ids=[pid], with_payload=True)
    if not recs:
        raise RuntimeError(
            f"claim spec basis article missing from index: 《{ref.law_name}》"
            f"第{ref.article_no}条 (point {pid}) — fix the claim config"
        )
    p = recs[0].payload or {}
    return NormRef(
        law_name=ref.law_name,
        article_no=ref.article_no,
        article_label=p.get("article_label", _article_label(ref.article_no)),
        text=p.get("text", ""),
        role=ref.role,
        point_id=pid,
    )


def _fill(template: str, **kwargs: str) -> str:
    out = template
    for k, v in kwargs.items():
        out = out.replace("{" + k + "}", v)
    return out


def _spec_for_llm(spec: ClaimSpec) -> str:
    d = {
        "id": spec.id,
        "label": spec.label,
        "elements": [
            {
                "id": e.id, "label": e.label, "meaning": e.meaning,
                **({"limits_amount_only": True} if e.limits_amount_only else {}),
            }
            for e in spec.elements
        ],
        "defenses": [
            {
                "id": df.id, "label": df.label, "kind": df.kind,
                "elements": [{"id": de.id, "label": de.label} for de in df.elements],
                **({"blocking_rule": {"id": df.blocking_rule.id, "label": df.blocking_rule.label}}
                   if df.blocking_rule else {}),
                "effect": df.effect,
            }
            for df in spec.defenses
        ],
    }
    return json.dumps(d, ensure_ascii=False, indent=1)


def _validate_mapping(mapping: ElementMapping, spec: ClaimSpec,
                      valid_fact_ids: set[str], warnings: list[str],
                      claim_id: str) -> ElementMapping:
    """Post-validation of LLM element mapping; every fix recorded in warnings."""
    spec_elements = {e.id for e in spec.elements}
    out_elements: list[ElementJudgment] = []
    seen: set[str] = set()
    for j in mapping.elements:
        if j.element_id not in spec_elements:
            warnings.append(f"{claim_id}: dropped unknown element_id {j.element_id!r}")
            continue
        bad = [f for f in j.fact_ids if f not in valid_fact_ids]
        if bad:
            j.fact_ids = [f for f in j.fact_ids if f in valid_fact_ids]
            warnings.append(f"{claim_id}/{j.element_id}: removed unknown fact ids {bad}")
        if j.status != _NO_FACTS and not j.fact_ids:
            warnings.append(f"{claim_id}/{j.element_id}: {j.status} with no fact ids -> no_facts")
            j.status = _NO_FACTS
        if j.status == _NO_FACTS and j.fact_ids:
            warnings.append(f"{claim_id}/{j.element_id}: no_facts with fact ids -> ids dropped")
            j.fact_ids = []
        seen.add(j.element_id)
        out_elements.append(j)
    for e in spec.elements:
        if e.id not in seen:
            warnings.append(f"{claim_id}/{e.id}: missing_from_llm -> no_facts")
            out_elements.append(ElementJudgment(element_id=e.id, status=_NO_FACTS,
                                                missing_from_llm=True))
    # restore spec order
    order = {e.id: i for i, e in enumerate(spec.elements)}
    out_elements.sort(key=lambda j: order[j.element_id])
    mapping.elements = out_elements

    spec_defenses = {d.id: d for d in spec.defenses}
    out_defenses: list[DefenseJudgment] = []
    seen_d: set[str] = set()
    for dj in mapping.defenses:
        if dj.defense_id not in spec_defenses:
            warnings.append(f"{claim_id}: dropped unknown defense_id {dj.defense_id!r}")
            continue
        dspec = spec_defenses[dj.defense_id]
        spec_de = {e.id for e in dspec.elements}
        fixed_e: list[ElementJudgment] = []
        seen_de: set[str] = set()
        for j in dj.elements:
            if j.element_id not in spec_de:
                warnings.append(f"{claim_id}/{dj.defense_id}: dropped unknown element {j.element_id!r}")
                continue
            bad = [f for f in j.fact_ids if f not in valid_fact_ids]
            if bad:
                j.fact_ids = [f for f in j.fact_ids if f in valid_fact_ids]
                warnings.append(f"{claim_id}/{dj.defense_id}/{j.element_id}: removed unknown fact ids {bad}")
            if j.status != _NO_FACTS and not j.fact_ids:
                warnings.append(f"{claim_id}/{dj.defense_id}/{j.element_id}: {j.status} with no facts -> no_facts")
                j.status = _NO_FACTS
            if j.status == _NO_FACTS and j.fact_ids:
                warnings.append(f"{claim_id}/{dj.defense_id}/{j.element_id}: no_facts with fact ids -> dropped")
                j.fact_ids = []
            seen_de.add(j.element_id)
            fixed_e.append(j)
        for e in dspec.elements:
            if e.id not in seen_de:
                warnings.append(f"{claim_id}/{dj.defense_id}/{e.id}: missing_from_llm -> no_facts")
                fixed_e.append(ElementJudgment(element_id=e.id, status=_NO_FACTS,
                                               missing_from_llm=True))
        order_de = {e.id: i for i, e in enumerate(dspec.elements)}
        fixed_e.sort(key=lambda j: order_de[j.element_id])
        dj.elements = fixed_e
        if dj.blocking_rule is not None:
            br = dj.blocking_rule
            if dspec.blocking_rule is None:
                warnings.append(f"{claim_id}/{dj.defense_id}: blocking_rule not in spec -> dropped")
                dj.blocking_rule = None
            else:
                if br.rule_id != dspec.blocking_rule.id:
                    warnings.append(
                        f"{claim_id}/{dj.defense_id}: blocking_rule id {br.rule_id!r} "
                        f"!= spec {dspec.blocking_rule.id!r} -> corrected")
                    br.rule_id = dspec.blocking_rule.id
                bad = [f for f in br.fact_ids if f not in valid_fact_ids]
                if bad:
                    br.fact_ids = [f for f in br.fact_ids if f in valid_fact_ids]
                    warnings.append(f"{claim_id}/{dj.defense_id}/blocking_rule: removed unknown fact ids {bad}")
                if br.status != _NO_FACTS and not br.fact_ids:
                    warnings.append(f"{claim_id}/{dj.defense_id}/blocking_rule: {br.status} with no facts -> no_facts")
                    br.status = _NO_FACTS
                if br.status == _NO_FACTS and br.fact_ids:
                    warnings.append(f"{claim_id}/{dj.defense_id}/blocking_rule: no_facts with fact ids -> dropped")
                    br.fact_ids = []
        elif dspec.blocking_rule is not None:
            warnings.append(f"{claim_id}/{dj.defense_id}: blocking_rule missing_from_llm -> no_facts")
            dj.blocking_rule = BlockingRuleJudgment(rule_id=dspec.blocking_rule.id, status=_NO_FACTS)
        if not dj.raised:
            for j in dj.elements:
                if j.status != _NO_FACTS:
                    warnings.append(f"{claim_id}/{dj.defense_id}/{j.element_id}: raised=false -> forced no_facts")
                    j.status = _NO_FACTS
                    j.fact_ids = []
            if dj.blocking_rule and dj.blocking_rule.status != _NO_FACTS:
                warnings.append(f"{claim_id}/{dj.defense_id}/blocking_rule: raised=false -> forced no_facts")
                dj.blocking_rule.status = _NO_FACTS
                dj.blocking_rule.fact_ids = []
        seen_d.add(dj.defense_id)
        out_defenses.append(dj)
    for d in spec.defenses:
        if d.id not in seen_d:
            warnings.append(f"{claim_id}/{d.id}: defense missing from LLM output -> raised=false")
            dj = DefenseJudgment(
                defense_id=d.id, raised=False,
                elements=[ElementJudgment(element_id=e.id, status=_NO_FACTS) for e in d.elements],
                blocking_rule=(BlockingRuleJudgment(rule_id=d.blocking_rule.id, status=_NO_FACTS)
                               if d.blocking_rule else None),
            )
            out_defenses.append(dj)
    order_d = {d.id: i for i, d in enumerate(spec.defenses)}
    out_defenses.sort(key=lambda j: order_d[j.defense_id])
    mapping.defenses = out_defenses
    return mapping


def _defense_summary(dj: DefenseResult) -> str:
    if not dj.raised:
        return "未触发"
    if dj.blocking_rule and dj.blocking_rule.status == "supported":
        return "被阻却"
    if dj.elements and all(e.status == "supported" for e in dj.elements):
        return "可能成立"
    return "待核实"


def _claim_summary(elements: list[ElementResult]) -> str:
    required = [e for e in elements if not e.limits_amount_only]
    if any(e.status == "contradicted" for e in required):
        return "要件不满足"
    if required and all(e.status == "supported" for e in required):
        return "初步成立（待复核）"
    return "待补充事实"


def _mermaid(analysis: Analysis) -> str:
    def esc(s: str) -> str:
        return s.replace('"', "'").replace("[", "（").replace("]", "）")

    def trunc(s: str, n: int = 30) -> str:
        return s if len(s) <= n else s[: n - 1] + "…"

    lines = [
        "flowchart TD",
        "    classDef supported fill:#c8f0c8,stroke:#2a7",
        "    classDef contradicted fill:#f8c8c8,stroke:#c33",
        "    classDef unclear fill:#fff0b8,stroke:#cc0",
        "    classDef no_facts fill:#e0e0e0,stroke:#999",
        "    classDef fact fill:#eef,stroke:#66c",
        "    classDef norm fill:#fde,stroke:#a6a",
    ]
    cls: dict[str, str] = {}
    for f in analysis.facts:
        lines.append(f'    {f.id}["{esc(trunc(f.statement))}"]')
        cls[f.id] = "fact"
    for ca in analysis.selected_claims:
        cid = f"C_{ca.claim_id}"
        lines.append(f'    {cid}["{esc(ca.label)}\\n{ca.summary}"]')
        for n in ca.basis_norms:
            nid = f"N_{ca.claim_id}_{n.article_no}"
            lines.append(f'    {nid}["《{esc(n.law_name)}》{esc(n.article_label)}"]')
            cls[nid] = "norm"
            lines.append(f"    {cid} -->|依据| {nid}")
        for e in ca.elements:
            eid = f"E_{ca.claim_id}_{e.element_id}"
            prefix = {"unclear": "争点：", "no_facts": "待证："}.get(e.status, "")
            lines.append(f'    {eid}["{prefix}{esc(e.label)}"]')
            cls[eid] = e.status
            lines.append(f"    {cid} -->|要件| {eid}")
            label = _EDGE_LABEL.get(e.status)
            if label:
                for fid in e.fact_ids:
                    lines.append(f"    {fid} -->|{label}| {eid}")
        for d in ca.defenses:
            did = f"D_{ca.claim_id}_{d.defense_id}"
            lines.append(f'    {did}["抗辩：{esc(d.label)}\\n{d.summary}"]')
            lines.append(f"    {did} -->|抗辩| {cid}")
            for e in d.elements:
                deid = f"DE_{ca.claim_id}_{d.defense_id}_{e.element_id}"
                prefix = {"unclear": "争点：", "no_facts": "待证："}.get(e.status, "")
                lines.append(f'    {deid}["{prefix}{esc(e.label)}"]')
                cls[deid] = e.status
                lines.append(f"    {did} -->|要件| {deid}")
                label = _EDGE_LABEL.get(e.status)
                if label:
                    for fid in e.fact_ids:
                        lines.append(f"    {fid} -->|{label}| {deid}")
            if d.blocking_rule:
                br = d.blocking_rule
                brid = f"BR_{ca.claim_id}_{d.defense_id}"
                prefix = {"unclear": "争点：", "no_facts": "待证："}.get(br.status, "")
                lines.append(f'    {brid}["{prefix}阻却：{esc(br.label)}"]')
                cls[brid] = br.status
                lines.append(f"    {brid} -->|阻却| {did}")
                label = _EDGE_LABEL.get(br.status)
                if label:
                    for fid in br.fact_ids:
                        lines.append(f"    {fid} -->|{label}| {brid}")
    by_cls: dict[str, list[str]] = {}
    for nid, c in cls.items():
        by_cls.setdefault(c, []).append(nid)
    for c, ids in by_cls.items():
        lines.append(f"    class {','.join(sorted(ids))} {c}")
    return "\n".join(lines) + "\n"


def _build_graph(analysis: Analysis) -> dict:
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    for f in analysis.facts:
        nodes.append(GraphNode(id=f.id, type="fact", label=f.statement))
    for ca in analysis.selected_claims:
        cid = f"C_{ca.claim_id}"
        nodes.append(GraphNode(id=cid, type="claim", label=ca.label, status=ca.summary,
                               norms=[n.point_id or "" for n in ca.basis_norms]))
        for n in ca.basis_norms:
            nid = f"N_{ca.claim_id}_{n.article_no}"
            nodes.append(GraphNode(id=nid, type="norm",
                                   label=f"《{n.law_name}》{n.article_label}", status=None))
            edges.append(GraphEdge(source=cid, target=nid, label="依据"))
        for e in ca.elements:
            eid = f"E_{ca.claim_id}_{e.element_id}"
            nodes.append(GraphNode(id=eid, type="element", label=e.label, status=e.status,
                                   norms=[n.point_id or "" for n in e.norms]))
            edges.append(GraphEdge(source=cid, target=eid, label="要件"))
            lbl = _EDGE_LABEL.get(e.status)
            if lbl:
                for fid in e.fact_ids:
                    edges.append(GraphEdge(source=fid, target=eid, label=lbl))
        for d in ca.defenses:
            did = f"D_{ca.claim_id}_{d.defense_id}"
            nodes.append(GraphNode(id=did, type="defense", label=d.label, status=d.summary,
                                   norms=[n.point_id or "" for de in d.elements for n in de.norms]))
            edges.append(GraphEdge(source=did, target=cid, label="抗辩"))
            for e in d.elements:
                deid = f"DE_{ca.claim_id}_{d.defense_id}_{e.element_id}"
                nodes.append(GraphNode(id=deid, type="defense_element", label=e.label,
                                       status=e.status, norms=[n.point_id or "" for n in e.norms]))
                edges.append(GraphEdge(source=did, target=deid, label="要件"))
                lbl = _EDGE_LABEL.get(e.status)
                if lbl:
                    for fid in e.fact_ids:
                        edges.append(GraphEdge(source=fid, target=deid, label=lbl))
            if d.blocking_rule:
                br = d.blocking_rule
                brid = f"BR_{ca.claim_id}_{d.defense_id}"
                nodes.append(GraphNode(id=brid, type="blocking_rule", label=br.label,
                                       status=br.status, norms=[n.point_id or "" for n in br.norms]))
                edges.append(GraphEdge(source=brid, target=did, label="阻却"))
                lbl = _EDGE_LABEL.get(br.status)
                if lbl:
                    for fid in br.fact_ids:
                        edges.append(GraphEdge(source=fid, target=brid, label=lbl))
    return {"nodes": [n.model_dump() for n in nodes], "edges": [e.model_dump() for e in edges]}


def analyze(question: str, use_cache: bool = True,
            settings: Settings | None = None, llm=None,
            client: QdrantClient | None = None, specs=None) -> Analysis:
    settings = settings or get_settings()
    llm = llm or get_llm_client(settings)
    client = client or QdrantClient(url=settings.qdrant_url)
    specs = specs or load_claim_specs()
    warnings: list[str] = []

    # --- a. extract facts ---
    extracted: ExtractedFacts = llm.complete_json(
        _fill(_prompt("extract_facts.md"), question=question), ExtractedFacts,
        use_cache=use_cache)
    q_norm = _ws_strip(question)
    valid_facts: list[Fact] = []
    for f in extracted.facts:
        if _ws_strip(f.source_span) and _ws_strip(f.source_span) in q_norm:
            valid_facts.append(f)
        else:
            f.span_valid = False
            warnings.append(f"fact {f.id}: source_span not found verbatim in question -> excluded")
    valid_fact_ids = {f.id for f in valid_facts}

    # --- b. select claims ---
    claims_json = json.dumps(
        [{"id": s.id, "label": s.label, "applies_when": s.applies_when} for s in specs.values()],
        ensure_ascii=False, indent=1)
    facts_json = json.dumps(
        {"facts": [f.model_dump(exclude={"span_valid"}) for f in valid_facts],
         "requests": extracted.requests},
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

    # --- c. map elements per claim ---
    analyses: list[ClaimAnalysis] = []
    for sc in chosen:
        spec = specs[sc.claim_id]
        mapping: ElementMapping = llm.complete_json(
            _fill(_prompt("map_elements.md"), claim_json=_spec_for_llm(spec), facts_json=facts_json),
            ElementMapping, use_cache=use_cache)
        mapping = _validate_mapping(mapping, spec, valid_fact_ids, warnings, sc.claim_id)

        # --- d. norms ---
        spec_ej = {j.element_id: j for j in mapping.elements}
        elements: list[ElementResult] = []
        for es in spec.elements:
            j = spec_ej[es.id]
            elements.append(ElementResult(
                element_id=es.id, label=es.label, status=j.status,
                fact_ids=j.fact_ids, rationale=j.rationale,
                norms=[_fetch_norm(client, settings.collection, b) for b in es.basis],
                limits_amount_only=es.limits_amount_only,
                missing_from_llm=j.missing_from_llm,
            ))
        dmap = {dj.defense_id: dj for dj in mapping.defenses}
        defenses: list[DefenseResult] = []
        for ds in spec.defenses:
            dj = dmap[ds.id]
            dej = {j.element_id: j for j in dj.elements}
            de_results = [
                ElementResult(
                    element_id=de.id, label=de.label, status=dej[de.id].status,
                    fact_ids=dej[de.id].fact_ids, rationale=dej[de.id].rationale,
                    norms=[_fetch_norm(client, settings.collection, b) for b in de.basis],
                )
                for de in ds.elements
            ]
            br_result = None
            if ds.blocking_rule:
                brj = dj.blocking_rule or BlockingRuleJudgment(
                    rule_id=ds.blocking_rule.id, status=_NO_FACTS)
                br_result = ElementResult(
                    element_id=ds.blocking_rule.id, label=ds.blocking_rule.label,
                    status=brj.status, fact_ids=brj.fact_ids, rationale=brj.rationale,
                    norms=[_fetch_norm(client, settings.collection, ds.blocking_rule.basis)],
                )
            dres = DefenseResult(
                defense_id=ds.id, label=ds.label, kind=ds.kind, raised=dj.raised,
                elements=de_results, blocking_rule=br_result, effect=ds.effect,
            )
            dres.summary = _defense_summary(dres)
            defenses.append(dres)
        ca = ClaimAnalysis(
            claim_id=spec.id, label=spec.label,
            selection_reason=sc.reason, selection_fact_ids=sc.fact_ids,
            elements=elements, defenses=defenses,
            basis_norms=[_fetch_norm(client, settings.collection, b) for b in spec.basis],
            open_questions=mapping.open_questions,
        )
        ca.summary = _claim_summary(ca.elements)
        ca.potential_issues = [e.label for e in ca.elements if e.status == "unclear"] + [
            f"{d.label}：{e.label}" for d in ca.defenses for e in d.elements if e.status == "unclear"]
        ca.needs_evidence = [e.label for e in ca.elements if e.status == _NO_FACTS] + [
            f"{d.label}：{e.label}" for d in ca.defenses for e in d.elements if e.status == _NO_FACTS]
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
        requests=extracted.requests,
        selected_claims=analyses,
        uncovered_requests=selection.uncovered_requests,
        related_norms=related,
        warnings=warnings,
    )
    analysis.graph = _build_graph(analysis)
    analysis.mermaid = _mermaid(analysis)
    return analysis
