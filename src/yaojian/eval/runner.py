"""Run eval cases across all 4 modes; write JSON report + markdown summary."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ..config import Settings, get_settings
from ..index import doctor
from ..retrieve import search
from .metrics import AggregateMetrics, case_metrics, expected_key, result_key

MODES = ["dense", "sparse", "hybrid", "hybrid_rerank", "union_rerank"]


def load_cases(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["cases"] if isinstance(data, dict) else data


def run_eval(
    case_file: Path,
    settings: Settings | None = None,
    reports_dir: Path = Path("reports"),
) -> Path:
    settings = settings or get_settings()
    doctor(settings)  # refuse to eval against a suspect index

    cases = load_cases(case_file)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report: dict = {
        "case_file": str(case_file),
        "collection": settings.collection,
        "embed_model": settings.embedding_model,
        "started_at": stamp,
        "modes": {},
    }

    md_tables: dict[str, str] = {}
    for mode in MODES:
        agg = AggregateMetrics()
        per_case = []
        for case in cases:
            expected = [expected_key(e) for e in case["expected_evidence"]
                        if e.get("article_no") is not None or e.get("article_label")]
            results = search(case["question"], top_k=10, mode=mode, settings=settings)
            hits = [result_key(r.law_name, r.article_no, r.article_label) for r in results]
            m = case_metrics(expected, hits)
            agg.add(m)
            per_case.append({
                "id": case["id"],
                "question": case["question"],
                "expected": [
                    {"law_name": ln, ("article_label" if k[0] == "L" else "article_no"): k[1]}
                    for ln, k in expected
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
                },
            })
        report["modes"][mode] = {
            "aggregate": {
                "n_cases": agg.n_cases,
                "recall_at_5": round(agg.recall_at_5, 4),
                "recall_at_10": round(agg.recall_at_10, 4),
                "hit_at_5": round(agg.hit_at_5, 4),
                "mrr_at_10": round(agg.mrr_at_10, 4),
            },
            "cases": per_case,
        }
        a = report["modes"][mode]["aggregate"]
        md_tables[mode] = (
            f"| {mode} | {a['n_cases']} | {a['recall_at_5']:.4f} | "
            f"{a['recall_at_10']:.4f} | {a['hit_at_5']:.4f} | {a['mrr_at_10']:.4f} |"
        )

    reports_dir.mkdir(parents=True, exist_ok=True)
    out = reports_dir / f"{stamp}_{case_file.stem}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        f"# Eval {case_file.name} — {stamp}",
        "",
        "| mode | n | recall@5 | recall@10 | hit@5 | MRR@10 |",
        "|---|---|---|---|---|---|",
        *[md_tables[m] for m in MODES],
        "",
    ]
    md_path = out.with_suffix(".md")
    md_path.write_text("\n".join(md), encoding="utf-8")
    return out
