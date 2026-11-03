"""Run eval cases across all modes; write JSON report + markdown summary.

Only `expected_evidence` is scored; `acceptable_evidence` feeds the secondary
acceptable_hit@10 metric. Extra fields (claim, review_notes,
out_of_corpus_authorities, ...) are ignored.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ..config import Settings, get_settings
from ..index import doctor
from ..retrieve import search
from .metrics import (
    AggregateMetrics,
    acceptable_hit_at_10,
    case_metrics,
    expected_key,
    result_key,
)

MODES = ["dense", "sparse", "hybrid", "hybrid_rerank", "union_rerank"]


def load_cases(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["cases"] if isinstance(data, dict) else data


def _expectations(case: dict, field: str) -> list[tuple[str, tuple]]:
    return [expected_key(e) for e in case.get(field) or []
            if e.get("article_no") is not None or e.get("article_label")]


def _agg_row(agg: AggregateMetrics) -> dict:
    return {
        "n_cases": agg.n_cases,
        "recall_at_5": round(agg.recall_at_5, 4),
        "recall_at_10": round(agg.recall_at_10, 4),
        "hit_at_5": round(agg.hit_at_5, 4),
        "mrr_at_10": round(agg.mrr_at_10, 4),
        "acceptable_hit_at_10": round(agg.acceptable_hit_at_10, 4),
    }


def _breakdown_key(case: dict, dim: str) -> str | None:
    if dim == "track":
        return case.get("track")
    if dim == "perturbation_type":
        return case.get("perturbation_type") or (case.get("metadata") or {}).get("perturbation_type")
    return None


def run_eval(
    case_file: Path,
    settings: Settings | None = None,
    reports_dir: Path = Path("reports"),
) -> Path:
    settings = settings or get_settings()
    doctor(settings)  # refuse to eval against a suspect index

    cases = load_cases(case_file)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # breakdown dimensions present in this case file
    dims = [d for d in ("track", "perturbation_type")
            if any(_breakdown_key(c, d) for c in cases)]

    report: dict = {
        "case_file": str(case_file),
        "collection": settings.collection,
        "embed_model": settings.embedding_model,
        "started_at": stamp,
        "modes": {},
        "breakdowns": {},
    }

    for mode in MODES:
        agg = AggregateMetrics()
        groups: dict[str, dict[str, AggregateMetrics]] = {d: {} for d in dims}
        per_case = []
        for case in cases:
            expected = _expectations(case, "expected_evidence")
            acceptable = _expectations(case, "acceptable_evidence")
            results = search(case["question"], top_k=10, mode=mode, settings=settings)
            hits = [result_key(r.law_name, r.article_no, r.article_label) for r in results]
            m = case_metrics(expected, hits)
            ah = acceptable_hit_at_10(expected, acceptable, hits)
            agg.add(m, ah)
            for d in dims:
                gk = _breakdown_key(case, d)
                if gk is not None:
                    groups[d].setdefault(gk, AggregateMetrics()).add(m, ah)
            per_case.append({
                "id": case["id"],
                "question": case["question"],
                "expected": [
                    {"law_name": ln, ("article_label" if k[0] == "L" else "article_no"): k[1]}
                    for ln, k in expected
                ],
                "acceptable": [
                    {"law_name": ln, ("article_label" if k[0] == "L" else "article_no"): k[1]}
                    for ln, k in acceptable
                ],
                "top10": [
                    {
                        "rank": r.rank,
                        "law_name": r.law_name,
                        "article_no": r.article_no,
                        "article_label": r.article_label,
                        "score": r.score,
                        "point_id": r.point_id,
                        "dense_rank": r.dense_rank,
                        "sparse_rank": r.sparse_rank,
                    }
                    for r in results
                ],
                "metrics": {
                    "recall_at_5": m.recall_at_5,
                    "recall_at_10": m.recall_at_10,
                    "hit_at_5": m.hit_at_5,
                    "mrr_at_10": m.mrr_at_10,
                    "acceptable_hit_at_10": ah,
                },
            })
        report["modes"][mode] = {
            "aggregate": _agg_row(agg),
            "cases": per_case,
        }
        for d in dims:
            report["breakdowns"].setdefault(d, {})[mode] = {
                gk: _agg_row(g) for gk, g in sorted(groups[d].items())
            }

    reports_dir.mkdir(parents=True, exist_ok=True)
    out = reports_dir / f"{stamp}_{case_file.stem}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        f"# Eval {case_file.name} — {stamp}",
        "",
        "| mode | n | recall@5 | recall@10 | hit@5 | MRR@10 | acc_hit@10 |",
        "|---|---|---|---|---|---|---|",
    ]
    for mode in MODES:
        a = report["modes"][mode]["aggregate"]
        md.append(
            f"| {mode} | {a['n_cases']} | {a['recall_at_5']:.4f} | {a['recall_at_10']:.4f} "
            f"| {a['hit_at_5']:.4f} | {a['mrr_at_10']:.4f} | {a['acceptable_hit_at_10']:.4f} |"
        )
    for d in dims:
        md += ["", f"## By {d}", "",
               "| group | mode | n | recall@5 | recall@10 | hit@5 | MRR@10 | acc_hit@10 |",
               "|---|---|---|---|---|---|---|---|"]
        all_groups = sorted({gk for m in report["breakdowns"][d].values() for gk in m})
        for gk in all_groups:
            for mode in MODES:
                row = report["breakdowns"][d].get(mode, {}).get(gk)
                if not row:
                    continue
                md.append(
                    f"| {gk} | {mode} | {row['n_cases']} | {row['recall_at_5']:.4f} "
                    f"| {row['recall_at_10']:.4f} | {row['hit_at_5']:.4f} "
                    f"| {row['mrr_at_10']:.4f} | {row['acceptable_hit_at_10']:.4f} |"
                )
    md.append("")
    md_path = out.with_suffix(".md")
    md_path.write_text("\n".join(md), encoding="utf-8")
    return out
