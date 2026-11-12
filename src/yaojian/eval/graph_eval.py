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
ALL gold-positive cases; an unselected positive scores 0 on its labels).

A case whose analysis raises (malformed LLM output after one repair, API
failure) is recorded in `errors`: it earns no tp/fp/fn/tn credit (selection
accuracy is reported on valid outputs and, conservatively, with every errored
case counted wrong), and its defense-raised labels count but never score.
A judgment the LLM did not emit (pipeline `missing_from_llm`) is scored as
`missing`, never as the default `no_facts`/false it was filled with. Sub-
judgments of a defense with an explicit raised=false are derived no_facts and
score normally. Per-case `unscored_defenses` are excluded entirely. Raised
labels with a single-valued gold also feed a per-defense confusion matrix and
the positive-defense recall.

Unscored diagnostics: subsumption_coverage, perspective_review (rate and
confusion vs per-case gold `expect_perspective_review`), and instance_split
(per-case gold `expect_min_instances`: a selected, non-errored applies=true
case hits when at least that many selected_claims carry the file's claim_id).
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
MISSING = "missing"
ACCEPTANCE_KEYS = {
    "element_single_fixed_hit", "element_single_nonsupported_fixed_hit",
    "defense_raised_positive_tp", "defense_raised_fp",
    "claim_selection_conservative_hit", "errors", "perspective_review_fp",
}
ACCEPTANCE_DENOM_KEYS = {
    "element_single_fixed", "element_single_nonsupported_fixed",
    "defense_raised_positive", "claim_selection_conservative",
}


def _load_gold(path: Path) -> tuple[str, list[dict], dict, dict, list]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return (data.get("claim_id", ""), data["cases"],
            data.get("acceptance") or {}, data.get("acceptance_denominators") or {},
            data.get("acceptance_groups") or [])


_GROUP_KINDS = ("element", "non_defense", "defense_raised", "defense_element",
                "blocking_rule")


def _validate_groups(groups: list, gold_cases: list[dict], spec: ClaimSpec) -> None:
    """Validate acceptance_groups against gold/spec before any case runs."""
    by_id = {c["id"]: c for c in gold_cases}
    spec_defense_ids = {d.id for d in spec.defenses}
    for g in groups:
        name = g.get("name", "?")
        if not (isinstance(g.get("max_wrong"), int)
                and not isinstance(g["max_wrong"], bool) and g["max_wrong"] >= 0):
            raise ValueError(f"acceptance group {name!r}: max_wrong must be a non-negative int")
        labels = g.get("labels")
        if not labels:
            raise ValueError(f"acceptance group {name!r}: empty labels")
        for ref in labels:
            case = by_id.get(ref.get("case"))
            if case is None:
                raise ValueError(f"acceptance group {name!r}: unknown case {ref.get('case')!r}")
            if case.get("applies") is not True:
                raise ValueError(f"acceptance group {name!r}: case {case['id']!r} applies is not true")
            kind = ref.get("kind")
            if kind not in _GROUP_KINDS:
                raise ValueError(f"acceptance group {name!r}: unknown kind {kind!r}")
            unscored = set(case.get("unscored_defenses") or [])
            gold_defs = case.get("defenses") or {}
            if kind == "element":
                if ref.get("id") not in (case.get("elements") or {}):
                    raise ValueError(f"acceptance group {name!r}: element {ref.get('id')!r} "
                                     f"not in gold of {case['id']!r}")
            elif kind == "non_defense":
                if ref.get("id") not in (case.get("non_defenses") or {}):
                    raise ValueError(f"acceptance group {name!r}: non_defense {ref.get('id')!r} "
                                     f"not in gold of {case['id']!r}")
            elif kind == "defense_raised":
                if ref.get("defense") not in spec_defense_ids or ref["defense"] in unscored:
                    raise ValueError(f"acceptance group {name!r}: defense {ref.get('defense')!r} "
                                     f"not scorable in {case['id']!r}")
            elif kind == "defense_element":
                gd = gold_defs.get(ref.get("defense")) or {}
                if ref.get("id") not in (gd.get("elements") or {}):
                    raise ValueError(f"acceptance group {name!r}: defense element "
                                     f"{ref.get('defense')!r}/{ref.get('id')!r} not in gold of {case['id']!r}")
            elif kind == "blocking_rule":
                gd = gold_defs.get(ref.get("defense")) or {}
                if "blocking_rule" not in gd:
                    raise ValueError(f"acceptance group {name!r}: blocking_rule of "
                                     f"{ref.get('defense')!r} not in gold of {case['id']!r}")


def _label_key(ref: dict) -> tuple:
    return (ref["case"], ref["kind"], ref.get("defense"), ref.get("id"))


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
    heldout_file: Path | None = None,
    specs_dir: Path = Path("config/claims"),
) -> Path:
    """`heldout_file` is read only when given explicitly (gold files without
    inline questions); self-contained gold files never touch a held-out set."""
    settings = settings or get_settings()
    specs = load_claim_specs(specs_dir)
    claim_id, gold_cases, acceptance, acc_denoms, acc_groups = _load_gold(gold_file)
    if claim_id not in specs:
        raise RuntimeError(f"gold claim_id {claim_id!r} not in specs")
    spec = specs[claim_id]

    # acceptance gate: validate keys and gold-only denominators BEFORE any case
    # runs so a malformed gate aborts without burning model calls
    unknown_acc = set(acceptance) - ACCEPTANCE_KEYS
    if unknown_acc:
        raise ValueError(f"unknown acceptance keys: {sorted(unknown_acc)}")
    bad_rules = {k: r for k, r in acceptance.items()
                 if not (isinstance(r, str) and r[:2] in (">=", "<=") and r[2:].isdigit())}
    if bad_rules:
        raise ValueError(f"acceptance rules must be '>=N' or '<=N': {bad_rules}")
    unknown_den = set(acc_denoms) - ACCEPTANCE_DENOM_KEYS
    if unknown_den:
        raise ValueError(f"unknown acceptance_denominators keys: {sorted(unknown_den)}")
    if acc_denoms:
        gold_denoms = dict.fromkeys(ACCEPTANCE_DENOM_KEYS, 0)
        for gc in gold_cases:
            if gc.get("applies") is not None:
                gold_denoms["claim_selection_conservative"] += 1
            if gc.get("applies") is not True:
                continue
            unscored0 = set(gc.get("unscored_defenses") or [])
            for gs in (gc.get("elements") or {}).values():
                if len(gs) == 1:
                    gold_denoms["element_single_fixed"] += 1
                    if gs[0] != "supported":
                        gold_denoms["element_single_nonsupported_fixed"] += 1
            for ds in spec.defenses:
                if ds.id in unscored0:
                    continue
                gd = (gc.get("defenses") or {}).get(ds.id)
                if (gd["raised"] if gd else [False]) == [True]:
                    gold_denoms["defense_raised_positive"] += 1
        for k, expected in acc_denoms.items():
            if gold_denoms[k] != expected:
                raise ValueError(
                    f"acceptance_denominators[{k}]: expected {expected}, "
                    f"computed {gold_denoms[k]} from gold")
    if acc_groups:
        _validate_groups(acc_groups, gold_cases, spec)

    heldout_cases = None
    if heldout_file is not None and heldout_file.exists():
        data = json.loads(heldout_file.read_text(encoding="utf-8"))
        heldout_cases = {c["id"]: c for c in (data["cases"] if isinstance(data, dict) else data)}

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    per_case = []
    n_sel = hit_sel = 0
    n_el = hit_el = 0
    n_dr = hit_dr = 0
    n_de = hit_de = 0
    n_nd = hit_nd = 0
    # conditional splits by gold multiplicity (same scope as element_accuracy /
    # defense_element_accuracy; single = gold list len 1, multi = len >= 2)
    n_el_s = hit_el_s = n_el_m = hit_el_m = 0
    n_de_s = hit_de_s = n_de_m = hit_de_m = 0
    hit_el_ns = 0  # hits on single-valued labels whose gold != "supported"
    el_by_gold: dict[str, list[int]] = {}  # single-valued element gold -> [hit, n]
    el_by_id: dict[str, list[int]] = {}  # element id -> [hit, n] (fixed cohort)
    # trivial baselines from gold only (fixed cohort); independent of predictions
    tb_el = tb_de = tb_dr = tb_nd = 0
    conf = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    span_valid_total = facts_total = 0
    warnings_total = 0
    # diagnostics only (not scored): subsumption coverage, perspective gate rate
    n_judged = n_subsumed = 0
    n_claims = n_review = 0
    # per-case gold `expect_perspective_review` (selected, non-errored cases only)
    pr_conf = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    # per-case gold `expect_min_instances` (applies=true, selected, non-errored)
    n_inst = hit_inst = 0
    # per-label scoring outcome for acceptance_groups; absent key = wrong
    # (unselected / errored cases never record element/non_defense/defense_element/
    # blocking_rule labels, so they count as wrong)
    label_out: dict[tuple, bool] = {}

    # fixed-cohort denominators: every gold-positive case counts, whether or not
    # the system selected the claim (unselected / errored -> all its labels wrong)
    n_el_fx = n_de_fx = n_nd_fx = 0
    n_el_s_fx = n_el_ns_fx = 0  # single-valued, and single-valued non-"supported"
    errors = 0
    n_sel_err = 0  # errored cases with scorable applies: no confusion credit
    # per-defense raised confusion over single-valued gold labels only
    def_conf = {d.id: {"tp": 0, "fp": 0, "fn": 0, "tn": 0} for d in spec.defenses}

    def _status(obj, attr="status"):
        """Prediction value, or MISSING when absent or not emitted by the LLM."""
        if obj is None or getattr(obj, "missing_from_llm", False):
            return MISSING
        return getattr(obj, attr)

    for gc in gold_cases:
        question = _resolve_question(gc, heldout_cases)
        try:
            analysis = analyze(question, use_cache=use_cache, settings=settings, specs=specs)
            error = None
        except Exception as e:  # malformed LLM output after repair, API failure
            errors += 1
            error = f"{type(e).__name__}: {e}"
            analysis = SimpleNamespace(selected_claims=[], facts=[], warnings=[])
        pred = next((c for c in analysis.selected_claims if c.claim_id == claim_id), None)
        selected = pred is not None
        unscored = set(gc.get("unscored_defenses") or [])
        if gc.get("applies") is True:
            gold_els = gc.get("elements") or {}
            n_el_fx += len(gold_els)
            tb_el += sum(1 for gs in gold_els.values() if "supported" in gs)
            n_el_s_fx += sum(1 for gs in gold_els.values() if len(gs) == 1)
            n_el_ns_fx += sum(1 for gs in gold_els.values()
                              if len(gs) == 1 and gs[0] != "supported")
            for eid in gold_els:
                el_by_id.setdefault(eid, [0, 0])[1] += 1
            gold_nds = gc.get("non_defenses") or {}
            n_nd_fx += len(gold_nds)
            tb_nd += sum(1 for gt in gold_nds.values() if False in gt)
            for did, gd in (gc.get("defenses") or {}).items():
                if did not in unscored:
                    n_de_fx += len(gd.get("elements") or {}) + ("blocking_rule" in gd)
                    tb_de += sum(1 for gs in (gd.get("elements") or {}).values()
                                 if "supported" in gs)
                    tb_de += "supported" in (gd.get("blocking_rule") or [])

        detail: dict = {
            "id": gc["id"], "question": question,
            "gold_applies": gc.get("applies"),
            "pred_selected": None if error else selected,
            "selection_reasons": [
                {"claim_id": c.claim_id, "reason": c.selection_reason}
                for c in analysis.selected_claims
            ],
            "mismatches": [],
            "error": error,
            "warnings": analysis.warnings,
            "non_defenses": [
                {"id": nd.non_defense_id, "triggered": nd.triggered}
                for ca in analysis.selected_claims
                for nd in getattr(ca, "non_defenses", [])
            ],
        }

        # claim selection: errored cases earn no tp/fp/fn/tn credit
        if gc.get("applies") is not None:
            if error:
                n_sel_err += 1
                detail["mismatches"].append({
                    "kind": "claim_selection", "gold": gc["applies"], "pred": "error",
                    "rationale": error,
                })
            else:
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
                pstatus = _status(pe)
                ok = pstatus in gold_statuses
                label_out[(gc["id"], "element", None, eid)] = ok
                if ok:
                    hit_el += 1
                    el_by_id[eid][0] += 1
                if len(gold_statuses) == 1:
                    n_el_s += 1
                    hit_el_s += ok
                    hit_el_ns += ok and gold_statuses[0] != "supported"
                    slot = el_by_gold.setdefault(gold_statuses[0], [0, 0])
                    slot[1] += 1
                    slot[0] += ok
                else:
                    n_el_m += 1
                    hit_el_m += ok
                if not ok:
                    detail["mismatches"].append({
                        "kind": "element", "id": eid, "gold": gold_statuses,
                        "pred": pstatus,
                        "rationale": pe.rationale if pe else "(element absent)",
                    })

        # non-defenses: only ids listed in gold; only when the claim was selected
        if gc.get("applies") is True and selected:
            pred_nd = {nd.non_defense_id: nd for nd in pred.non_defenses}
            for nid, gold_trig in (gc.get("non_defenses") or {}).items():
                n_nd += 1
                nd = pred_nd.get(nid)
                ptrig = _status(nd, "triggered")
                label_out[(gc["id"], "non_defense", None, nid)] = ptrig in gold_trig
                if ptrig in gold_trig:
                    hit_nd += 1
                else:
                    detail["mismatches"].append({
                        "kind": "non_defense", "id": nid, "gold": gold_trig, "pred": ptrig,
                        "rationale": nd.rationale if nd else "(absent)",
                    })

        # defenses: every spec defense not in `unscored_defenses`, per
        # gold-applies-true case; unlisted gold = [false]. Unselected claim ->
        # raised=false; errored case -> counted, never credited.
        if gc.get("applies") is True:
            pred_def = {d.defense_id: d for d in pred.defenses} if pred else {}
            for ds in spec.defenses:
                if ds.id in unscored:
                    continue
                gold_def = (gc.get("defenses") or {}).get(ds.id)
                gold_raised = gold_def["raised"] if gold_def else [False]
                n_dr += 1
                dres = pred_def.get(ds.id)
                if error:
                    praised = "error"
                elif dres is None:
                    praised = False  # claim not selected
                else:
                    praised = _status(dres, "raised")
                tb_dr += False in gold_raised
                label_out[(gc["id"], "defense_raised", ds.id, None)] = praised in gold_raised
                if praised in gold_raised:
                    hit_dr += 1
                else:
                    detail["mismatches"].append({
                        "kind": "defense_raised", "id": ds.id,
                        "gold": gold_raised, "pred": praised, "rationale": "",
                    })
                if len(gold_raised) == 1:
                    g = gold_raised[0]
                    p = praised is True
                    def_conf[ds.id][("t" if p == g else "f") + ("p" if p else "n")] += 1
                # defense elements only for defenses listed in gold
                if not gold_def or not dres:
                    continue
                pred_de = {e.element_id: e
                           for e in list(dres.elements) + list(dres.obligations)}
                for eid, gold_statuses in (gold_def.get("elements") or {}).items():
                    n_de += 1
                    pe = pred_de.get(eid)
                    pstatus = _status(pe)
                    ok = pstatus in gold_statuses
                    label_out[(gc["id"], "defense_element", ds.id, eid)] = ok
                    if len(gold_statuses) == 1:
                        n_de_s += 1
                        hit_de_s += ok
                    else:
                        n_de_m += 1
                        hit_de_m += ok
                    if ok:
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
                    pstatus = _status(br)
                    gold_statuses = gold_def["blocking_rule"]
                    ok = pstatus in gold_statuses
                    label_out[(gc["id"], "blocking_rule", ds.id, None)] = ok
                    if len(gold_statuses) == 1:
                        n_de_s += 1
                        hit_de_s += ok
                    else:
                        n_de_m += 1
                        hit_de_m += ok
                    if ok:
                        hit_de += 1
                    else:
                        detail["mismatches"].append({
                            "kind": "blocking_rule", "defense": ds.id,
                            "gold": gold_statuses, "pred": pstatus,
                            "rationale": br.rationale if br else "(absent)",
                        })

        if "expect_perspective_review" in gc and selected and not error:
            got = getattr(pred, "perspective_status", None) == "needs_review"
            want = bool(gc["expect_perspective_review"])
            pr_conf[("t" if got == want else "f") + ("p" if got else "n")] += 1
            if got != want:
                detail["mismatches"].append({
                    "kind": "perspective_review", "gold": want, "pred": got,
                    "rationale": "; ".join(getattr(pred, "perspective_issues", []))})
        if ("expect_min_instances" in gc and gc.get("applies") is True
                and selected and not error):
            k = gc["expect_min_instances"]
            n_same = sum(1 for c in analysis.selected_claims
                         if c.claim_id == claim_id)
            n_inst += 1
            if n_same >= k:
                hit_inst += 1
            else:
                detail["mismatches"].append({
                    "kind": "instance_count", "gold": f">={k}", "pred": n_same,
                    "rationale": ""})
        for ca in analysis.selected_claims:
            n_claims += 1
            n_review += getattr(ca, "perspective_status", None) == "needs_review"
            judged = list(getattr(ca, "elements", [])) + list(getattr(ca, "quantum_constraints", []))
            for d in getattr(ca, "defenses", []):
                br = getattr(d, "blocking_rule", None)
                judged += list(getattr(d, "elements", [])) + list(getattr(d, "obligations", [])) + ([br] if br else [])
            judged = [j for j in judged if getattr(j, "status", "no_facts") != "no_facts"]
            n_judged += len(judged)
            n_subsumed += sum(1 for j in judged if getattr(j, "subsumption", None))
        facts_total += len(analysis.facts)
        span_valid_total += sum(1 for f in analysis.facts if f.span_valid)
        warnings_total += len(analysis.warnings)
        per_case.append(detail)

    def _r(h, n):
        return round(h / n, 4) if n else None

    tp_pos = sum(c["tp"] for c in def_conf.values())
    fn_pos = sum(c["fn"] for c in def_conf.values())
    metrics = {
        "claim_selection_accuracy": round(hit_sel / n_sel, 4) if n_sel else None,
        "claim_selection_accuracy_conservative": _r(hit_sel, n_sel + n_sel_err),
        "defense_raised_positive_recall": _r(tp_pos, tp_pos + fn_pos),
        "defense_raised_confusion": def_conf,
        "element_accuracy": round(hit_el / n_el, 4) if n_el else None,
        "element_accuracy_fixed": _r(hit_el, n_el_fx),
        "defense_element_accuracy_fixed": _r(hit_de, n_de_fx),
        "non_defense_accuracy_fixed": _r(hit_nd, n_nd_fx),
        "errors": errors,
        "defense_raised_accuracy": round(hit_dr / n_dr, 4) if n_dr else None,
        "defense_element_accuracy": round(hit_de / n_de, 4) if n_de else None,
        "non_defense_accuracy": round(hit_nd / n_nd, 4) if n_nd else None,
        "element_accuracy_single": _r(hit_el_s, n_el_s),
        "element_accuracy_multi": _r(hit_el_m, n_el_m),
        "element_accuracy_single_fixed": _r(hit_el_s, n_el_s_fx),
        "element_accuracy_single_nonsupported_fixed": _r(hit_el_ns, n_el_ns_fx),
        "defense_element_accuracy_single": _r(hit_de_s, n_de_s),
        "defense_element_accuracy_multi": _r(hit_de_m, n_de_m),
        "element_accuracy_by_gold_status": {
            s: {"hit": h, "n": n, "rate": _r(h, n)}
            for s, (h, n) in sorted(el_by_gold.items())},
        "element_accuracy_fixed_by_id": {
            e: {"hit": h, "n": n, "rate": _r(h, n)} for e, (h, n) in el_by_id.items()},
        "trivial_baselines": {
            "all_supported_element": {"hit": tb_el, "n": n_el_fx, "rate": _r(tb_el, n_el_fx)},
            "all_supported_defense_element": {"hit": tb_de, "n": n_de_fx, "rate": _r(tb_de, n_de_fx)},
            "all_false_raised": {"hit": tb_dr, "n": n_dr, "rate": _r(tb_dr, n_dr)},
            "all_false_non_defense": {"hit": tb_nd, "n": n_nd_fx, "rate": _r(tb_nd, n_nd_fx)},
        },
        "fact_span_valid_rate": round(span_valid_total / facts_total, 4) if facts_total else None,
        "warnings": warnings_total,
        "claim_selection_confusion": conf,
        "subsumption_coverage": _r(n_subsumed, n_judged),
        "perspective_review_rate": _r(n_review, n_claims),
        "perspective_review_confusion": pr_conf,
        "instance_split_diagnostic": {"hit": hit_inst, "n": n_inst},
        "counts": {"claim_selection": f"{hit_sel}/{n_sel}", "element": f"{hit_el}/{n_el}",
                   "defense_raised": f"{hit_dr}/{n_dr}", "defense_element": f"{hit_de}/{n_de}",
                   "non_defense": f"{hit_nd}/{n_nd}",
                   "element_fixed": f"{hit_el}/{n_el_fx}",
                   "defense_element_fixed": f"{hit_de}/{n_de_fx}",
                   "non_defense_fixed": f"{hit_nd}/{n_nd_fx}",
                   "claim_selection_conservative": f"{hit_sel}/{n_sel + n_sel_err}",
                   "defense_raised_positive": f"{tp_pos}/{tp_pos + fn_pos}",
                   "subsumption_coverage": f"{n_subsumed}/{n_judged}",
                   "perspective_review": f"{n_review}/{n_claims}",
                   "instance_split": f"{hit_inst}/{n_inst}",
                   "element_single": f"{hit_el_s}/{n_el_s}",
                   "element_multi": f"{hit_el_m}/{n_el_m}",
                   "element_single_fixed": f"{hit_el_s}/{n_el_s_fx}",
                   "element_single_nonsupported_fixed": f"{hit_el_ns}/{n_el_ns_fx}",
                   "defense_element_single": f"{hit_de_s}/{n_de_s}",
                   "defense_element_multi": f"{hit_de_m}/{n_de_m}",
                   **{f"element_gold_{s}": f"{h}/{n}"
                      for s, (h, n) in sorted(el_by_gold.items())},
                   "trivial_all_supported_element": f"{tb_el}/{n_el_fx}",
                   "trivial_all_supported_defense_element": f"{tb_de}/{n_de_fx}",
                   "trivial_all_false_raised": f"{tb_dr}/{n_dr}",
                   "trivial_all_false_non_defense": f"{tb_nd}/{n_nd_fx}"},
    }

    if acceptance or acc_groups:
        acc_values = {
            "element_single_fixed_hit": hit_el_s,
            "element_single_nonsupported_fixed_hit": hit_el_ns,
            "defense_raised_positive_tp": tp_pos,
            "defense_raised_fp": sum(c["fp"] for c in def_conf.values()),
            "claim_selection_conservative_hit": hit_sel,
            "errors": errors,
            "perspective_review_fp": pr_conf["fp"],
        }
        criteria = {}
        for key, rule in acceptance.items():
            op, num = rule[0:2], int(rule[2:])
            v = acc_values[key]
            criteria[key] = {"value": v, "rule": rule,
                             "pass": v >= num if op == ">=" else v <= num}
        group_results = []
        for g in acc_groups:
            wrong_labels = [ref for ref in g["labels"]
                            if not label_out.get(_label_key(ref), False)]
            group_results.append({
                "name": g["name"], "max_wrong": g["max_wrong"],
                "wrong": len(wrong_labels), "wrong_labels": wrong_labels,
                "pass": len(wrong_labels) <= g["max_wrong"],
            })
        metrics["acceptance"] = {
            "criteria": criteria,
            "groups": group_results,
            "accepted": (all(c["pass"] for c in criteria.values())
                         and all(gr["pass"] for gr in group_results)),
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
        f"| claim_selection_accuracy (conservative, errors wrong) | {metrics['claim_selection_accuracy_conservative']} | {hit_sel}/{n_sel + n_sel_err} |",
        f"| element_accuracy (single-valued gold) | {metrics['element_accuracy_single']} | {hit_el_s}/{n_el_s} |",
        f"| element_accuracy multi-valued gold (ambiguity acceptance) | {metrics['element_accuracy_multi']} | {hit_el_m}/{n_el_m} |",
        f"| defense_element_accuracy (single-valued gold) | {metrics['defense_element_accuracy_single']} | {hit_de_s}/{n_de_s} |",
        f"| defense_element_accuracy multi-valued gold (ambiguity acceptance) | {metrics['defense_element_accuracy_multi']} | {hit_de_m}/{n_de_m} |",
        f"| element_accuracy_single (fixed cohort) | {metrics['element_accuracy_single_fixed']} | {hit_el_s}/{n_el_s_fx} |",
        f"| element_accuracy_single_nonsupported (fixed cohort) | {metrics['element_accuracy_single_nonsupported_fixed']} | {hit_el_ns}/{n_el_ns_fx} |",
        *[f"| element_accuracy gold={s} | {_r(h, n)} | {h}/{n} |"
          for s, (h, n) in sorted(el_by_gold.items())],
        *[f"| element_accuracy id={e} (fixed cohort) | {_r(h, n)} | {h}/{n} |"
          for e, (h, n) in el_by_id.items()],
        f"| trivial baseline all-supported (element, fixed) | {_r(tb_el, n_el_fx)} | {tb_el}/{n_el_fx} |",
        f"| trivial baseline all-supported (defense element, fixed) | {_r(tb_de, n_de_fx)} | {tb_de}/{n_de_fx} |",
        f"| trivial baseline all-false (defense raised, fixed) | {_r(tb_dr, n_dr)} | {tb_dr}/{n_dr} |",
        f"| trivial baseline all-false (non-defense, fixed) | {_r(tb_nd, n_nd_fx)} | {tb_nd}/{n_nd_fx} |",
        f"| defense_raised_positive_recall | {metrics['defense_raised_positive_recall']} | {tp_pos}/{tp_pos + fn_pos} |",
        *[f"| raised {d} tp/fp/fn/tn | {c['tp']}/{c['fp']}/{c['fn']}/{c['tn']} | - |"
          for d, c in def_conf.items()],
        f"| errors (no selection credit) | {errors} | - |",
        f"| warnings | {warnings_total} | - |",
        f"| subsumption_coverage (diagnostic) | {metrics['subsumption_coverage']} | {n_subsumed}/{n_judged} |",
        f"| perspective_review_rate (diagnostic) | {metrics['perspective_review_rate']} | {n_review}/{n_claims} |",
        f"| perspective_review vs gold tp/fp/fn/tn (diagnostic) | {pr_conf['tp']}/{pr_conf['fp']}/{pr_conf['fn']}/{pr_conf['tn']} | - |",
        f"| instance_split (diagnostic) | {_r(hit_inst, n_inst)} | {hit_inst}/{n_inst} |",
        "", "## Mismatches", "",
    ]
    for c in per_case:
        if not c["mismatches"]:
            continue
        md.append(f"### {c['id']}")
        for m in c["mismatches"]:
            md.append(f"- **{m['kind']}** {m.get('id') or m.get('defense','')}: gold={m['gold']} pred={m['pred']} — {m['rationale']}")
        md.append("")
    if acceptance or acc_groups:
        acc = metrics["acceptance"]
        md += ["", "## Acceptance", "",
               "| criterion | value | rule | pass |", "|---|---|---|---|"]
        md += [f"| {k} | {c['value']} | {c['rule']} | {'✓' if c['pass'] else '✗'} |"
               for k, c in acc["criteria"].items()]
        if acc["groups"]:
            md += ["", "| group | wrong/total | max_wrong | pass |", "|---|---|---|---|"]
            for g, gr in zip(acc_groups, acc["groups"]):
                md.append(f"| {gr['name']} | {gr['wrong']}/{len(g['labels'])} | "
                          f"{gr['max_wrong']} | {'✓' if gr['pass'] else '✗'} |")
            for gr in acc["groups"]:
                for ref in gr["wrong_labels"]:
                    md.append(f"- {gr['name']} wrong: {ref}")
        md += ["", f"**{'ACCEPTED' if acc['accepted'] else 'NOT ACCEPTED'}**", ""]
    out.with_suffix(".md").write_text("\n".join(md), encoding="utf-8")
    return out
