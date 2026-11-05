"""Graph pipeline eval: run analyze() on gold cases and score statuses.

Metrics: claim_selection_accuracy (gold applies=null skipped),
element_accuracy (gold applies=true AND claim selected),
defense_raised_accuracy (all spec defenses; unlisted gold = [false]),
defense_element_accuracy (listed defenses only),
non_defense_accuracy (gold `non_defenses` listed, applies=true AND claim
selected), claim-selection confusion counts (tp/fp/fn/tn) so a skewed
positive/negative mix cannot hide behind accuracy,
fact_span_valid_rate, warnings count.

All counts are micro-averaged over labels. Element / defense-element /
non-defense metrics are reported twice: conditional (denominator = labels of
gold-positive cases the system selected) and `_fixed` (denominator = labels of
ALL gold-positive cases; an unselected positive scores 0 on its labels). A
case whose analysis raises (malformed LLM output after one repair, API
failure) is recorded in `errors` and scored as "claim not selected".
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from ..config import Settings, get_settings
from ..graph.pipeline import analyze
from ..graph.specs import ClaimSpec, load_claim_specs

METRICS = [
    "claim_selection_accuracy", "element_accuracy", "defense_raised_accuracy",
    "defense_element_accuracy", "fact_span_valid_rate", "warnings",
]


def _load_gold(path: Path) -> tuple[str, list[dict]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("claim_id", ""), data["cases"]


def _resolve_question(case: dict, heldout_cases: dict[str, dict] | None) -> str:
    if case.get("question"):
        return case["question"]
    if heldout_cases and case["id"] in heldout_cases:
        return heldout_cases[case["id"]]["question"]
    raise RuntimeError(f"no question for gold case {case['id']}")


def run_graph_eval(
    gold_file: Path,
    settings: Settings | None = None,
    reports_dir: Path = Path("reports/graph"),
    use_cache: bool = True,
    heldout_file: Path = Path("eval/cases/heldout_v1.json"),
    specs_dir: Path = Path("config/claims"),
) -> Path:
    settings = settings or get_settings()
    specs = load_claim_specs(specs_dir)
    claim_id, gold_cases = _load_gold(gold_file)
    if claim_id not in specs:
        raise RuntimeError(f"gold claim_id {claim_id!r} not in specs")
    spec = specs[claim_id]

    heldout_cases = None
    if heldout_file.exists():
        data = json.loads(heldout_file.read_text(encoding="utf-8"))
        heldout_cases = {c["id"]: c for c in (data["cases"] if isinstance(data, dict) else data)}

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    per_case = []
    n_sel = hit_sel = 0
    n_el = hit_el = 0
    n_dr = hit_dr = 0
    n_de = hit_de = 0
    n_nd = hit_nd = 0
    conf = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    span_valid_total = facts_total = 0
    warnings_total = 0

    # fixed-cohort denominators: every gold-positive case counts, whether or not
    # the system selected the claim (unselected -> all its labels wrong)
    n_el_fx = n_de_fx = n_nd_fx = 0
    errors = 0

    for gc in gold_cases:
        question = _resolve_question(gc, heldout_cases)
        try:
            analysis = analyze(question, use_cache=use_cache, settings=settings, specs=specs)
        except Exception as e:  # malformed LLM output after repair, API failure
            errors += 1
            analysis = SimpleNamespace(selected_claims=[], facts=[], warnings=[],
                                       error=f"{type(e).__name__}: {e}")
        pred = next((c for c in analysis.selected_claims if c.claim_id == claim_id), None)
        selected = pred is not None
        if gc.get("applies") is True:
            n_el_fx += len(gc.get("elements") or {})
            n_nd_fx += len(gc.get("non_defenses") or {})
            for gd in (gc.get("defenses") or {}).values():
                n_de_fx += len(gd.get("elements") or {}) + ("blocking_rule" in gd)

        detail: dict = {
            "id": gc["id"], "question": question,
            "gold_applies": gc.get("applies"),
            "pred_selected": selected,
            "selection_reasons": [
                {"claim_id": c.claim_id, "reason": c.selection_reason}
                for c in analysis.selected_claims
            ],
            "mismatches": [],
            "error": getattr(analysis, "error", None),
            "warnings": analysis.warnings,
            "non_defenses": [
                {"id": nd.non_defense_id, "triggered": nd.triggered}
                for ca in analysis.selected_claims
                for nd in getattr(ca, "non_defenses", [])
            ],
        }

        # claim selection
        if gc.get("applies") is not None:
            n_sel += 1
            ok = selected == gc["applies"]
            hit_sel += ok
            conf[("t" if ok else "f") + ("p" if selected else "n")] += 1
            if not ok:
                detail["mismatches"].append({
                    "kind": "claim_selection", "gold": gc["applies"], "pred": selected,
                    "rationale": pred.selection_reason if pred else "(not selected)",
                })

        # elements: only gold applies=true AND pred selected
        if gc.get("applies") is True and selected:
            # v2 spec: gold still lists e.g. foreseeability under `elements`;
            # look up across elements + quantum_constraints
            pred_elements = {e.element_id: e
                             for e in list(pred.elements) + list(pred.quantum_constraints)}
            for eid, gold_statuses in (gc.get("elements") or {}).items():
                n_el += 1
                pe = pred_elements.get(eid)
                pstatus = pe.status if pe else None
                if pstatus in gold_statuses:
                    hit_el += 1
                else:
                    detail["mismatches"].append({
                        "kind": "element", "id": eid, "gold": gold_statuses,
                        "pred": pstatus,
                        "rationale": pe.rationale if pe else "(element absent)",
                    })

        # non-defenses: only ids listed in gold; only when the claim was selected
        if gc.get("applies") is True and selected:
            pred_nd = {nd.non_defense_id: nd.triggered for nd in pred.non_defenses}
            for nid, gold_trig in (gc.get("non_defenses") or {}).items():
                n_nd += 1
                ptrig = pred_nd.get(nid)
                if ptrig in gold_trig:
                    hit_nd += 1
                else:
                    detail["mismatches"].append({
                        "kind": "non_defense", "id": nid, "gold": gold_trig, "pred": ptrig,
                        "rationale": next((nd.rationale for nd in pred.non_defenses
                                           if nd.non_defense_id == nid), "(absent)"),
                    })

        # defenses: all spec defenses scored per gold-applies-true case;
        # unlisted defense gold = [false]; missing claim -> raised=false
        if gc.get("applies") is True:
            pred_def = {d.defense_id: d for d in pred.defenses} if pred else {}
            for ds in spec.defenses:
                gold_def = (gc.get("defenses") or {}).get(ds.id)
                gold_raised = gold_def["raised"] if gold_def else [False]
                n_dr += 1
                dres = pred_def.get(ds.id)
                praised = dres.raised if dres else False
                if praised in gold_raised:
                    hit_dr += 1
                else:
                    detail["mismatches"].append({
                        "kind": "defense_raised", "id": ds.id,
                        "gold": gold_raised, "pred": praised, "rationale": "",
                    })
                # defense elements only for defenses listed in gold
                if not gold_def or not dres:
                    continue
                pred_de = {e.element_id: e
                           for e in list(dres.elements) + list(dres.obligations)}
                for eid, gold_statuses in (gold_def.get("elements") or {}).items():
                    n_de += 1
                    pe = pred_de.get(eid)
                    pstatus = pe.status if pe else None
                    if pstatus in gold_statuses:
                        hit_de += 1
                    else:
                        detail["mismatches"].append({
                            "kind": "defense_element", "defense": ds.id, "id": eid,
                            "gold": gold_statuses, "pred": pstatus,
                            "rationale": pe.rationale if pe else "(element absent)",
                        })
                if "blocking_rule" in gold_def:
                    n_de += 1
                    br = dres.blocking_rule
                    pstatus = br.status if br else None
                    gold_statuses = gold_def["blocking_rule"]
                    if pstatus in gold_statuses:
                        hit_de += 1
                    else:
                        detail["mismatches"].append({
                            "kind": "blocking_rule", "defense": ds.id,
                            "gold": gold_statuses, "pred": pstatus,
                            "rationale": br.rationale if br else "(absent)",
                        })

        facts_total += len(analysis.facts)
        span_valid_total += sum(1 for f in analysis.facts if f.span_valid)
        warnings_total += len(analysis.warnings)
        per_case.append(detail)

    def _r(h, n):
        return round(h / n, 4) if n else None

    metrics = {
        "claim_selection_accuracy": round(hit_sel / n_sel, 4) if n_sel else None,
        "element_accuracy": round(hit_el / n_el, 4) if n_el else None,
        "element_accuracy_fixed": _r(hit_el, n_el_fx),
        "defense_element_accuracy_fixed": _r(hit_de, n_de_fx),
        "non_defense_accuracy_fixed": _r(hit_nd, n_nd_fx),
        "errors": errors,
        "defense_raised_accuracy": round(hit_dr / n_dr, 4) if n_dr else None,
        "defense_element_accuracy": round(hit_de / n_de, 4) if n_de else None,
        "non_defense_accuracy": round(hit_nd / n_nd, 4) if n_nd else None,
        "fact_span_valid_rate": round(span_valid_total / facts_total, 4) if facts_total else None,
        "warnings": warnings_total,
        "claim_selection_confusion": conf,
        "counts": {"claim_selection": f"{hit_sel}/{n_sel}", "element": f"{hit_el}/{n_el}",
                   "defense_raised": f"{hit_dr}/{n_dr}", "defense_element": f"{hit_de}/{n_de}",
                   "non_defense": f"{hit_nd}/{n_nd}",
                   "element_fixed": f"{hit_el}/{n_el_fx}",
                   "defense_element_fixed": f"{hit_de}/{n_de_fx}",
                   "non_defense_fixed": f"{hit_nd}/{n_nd_fx}"},
    }

    report = {"gold_file": str(gold_file), "claim_id": claim_id, "started_at": stamp,
              "llm_model": settings.llm_model, "llm_temperature": settings.llm_temperature,
              "metrics": metrics, "cases": per_case}
    reports_dir.mkdir(parents=True, exist_ok=True)
    out = reports_dir / f"{stamp}_{gold_file.stem}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        f"# Graph eval {gold_file.name} — {stamp}",
        "",
        f"LLM: `{settings.llm_model}` (temperature {settings.llm_temperature})",
        "",
        "| metric | value | n |",
        "|---|---|---|",
        f"| claim_selection_accuracy | {metrics['claim_selection_accuracy']} | {hit_sel}/{n_sel} |",
        f"| element_accuracy | {metrics['element_accuracy']} | {hit_el}/{n_el} |",
        f"| defense_raised_accuracy | {metrics['defense_raised_accuracy']} | {hit_dr}/{n_dr} |",
        f"| defense_element_accuracy | {metrics['defense_element_accuracy']} | {hit_de}/{n_de} |",
        f"| non_defense_accuracy | {metrics['non_defense_accuracy']} | {hit_nd}/{n_nd} |",
        f"| claim_selection tp/fp/fn/tn | {conf['tp']}/{conf['fp']}/{conf['fn']}/{conf['tn']} | - |",
        f"| fact_span_valid_rate | {metrics['fact_span_valid_rate']} | {span_valid_total}/{facts_total} |",
        f"| element_accuracy (fixed cohort) | {metrics['element_accuracy_fixed']} | {hit_el}/{n_el_fx} |",
        f"| defense_element_accuracy (fixed cohort) | {metrics['defense_element_accuracy_fixed']} | {hit_de}/{n_de_fx} |",
        f"| non_defense_accuracy (fixed cohort) | {metrics['non_defense_accuracy_fixed']} | {hit_nd}/{n_nd_fx} |",
        f"| errors (case scored as not selected) | {errors} | - |",
        f"| warnings | {warnings_total} | - |",
        "", "## Mismatches", "",
    ]
    for c in per_case:
        if not c["mismatches"]:
            continue
        md.append(f"### {c['id']}")
        for m in c["mismatches"]:
            md.append(f"- **{m['kind']}** {m.get('id') or m.get('defense','')}: gold={m['gold']} pred={m['pred']} — {m['rationale']}")
        md.append("")
    out.with_suffix(".md").write_text("\n".join(md), encoding="utf-8")
    return out
