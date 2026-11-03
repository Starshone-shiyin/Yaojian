"""Fusion strategy experiment.

Per case, dense top50 and sparse top50 are fetched ONCE (one embedding call)
and every variant is derived from those same two lists — variants differ only
by fusion/rerank, eliminating embedding jitter between variants.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from qdrant_client import QdrantClient

from ..config import Settings, get_settings
from ..embeddings.factory import get_embedding_provider
from ..index import doctor
from ..retrieve import (
    RERANK_CANDIDATES,
    PREFETCH_LIMIT,
    SearchResult,
    _dense_query,
    _rerank,
    _sparse_query,
    _to_result,
    fuse_rrf,
    union_pool,
)
from .metrics import AggregateMetrics, case_metrics, expected_key, result_key
from .runner import load_cases

VARIANTS = [
    "dense", "rrf_w1", "rrf_w2", "rrf_w3",
    "dense_rerank", "rrf_w1_rerank", "rrf_w2_rerank", "union_rerank",
]
RERANK_VARIANTS = {"dense_rerank", "rrf_w1_rerank", "rrf_w2_rerank", "union_rerank"}


def _point_key_set(point) -> set[tuple]:
    p = point.payload or {}
    return result_key(p.get("law_name", ""), p.get("article_no", 0), p.get("article_label", ""))


def _result_key_set(r: SearchResult) -> set[tuple]:
    return result_key(r.law_name, r.article_no, r.article_label)


def _pool_key_union(pool: list[SearchResult]) -> set[tuple]:
    out: set[tuple] = set()
    for r in pool:
        out |= _result_key_set(r)
    return out


def _to_json(results: list[SearchResult]) -> list[dict]:
    return [
        {
            "rank": r.rank, "law_name": r.law_name, "article_no": r.article_no,
            "article_label": r.article_label, "score": r.score,
            "point_id": r.point_id, "dense_rank": r.dense_rank,
            "sparse_rank": r.sparse_rank,
        }
        for r in results
    ]


def run_experiment(case_file: Path, settings: Settings | None = None,
                   reports_dir: Path = Path("reports")) -> Path:
    settings = settings or get_settings()
    doctor(settings)
    client = QdrantClient(url=settings.qdrant_url)
    provider = get_embedding_provider(settings)

    cases = load_cases(case_file)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    aggs = {v: AggregateMetrics() for v in VARIANTS}
    pool_recall_sum = {v: 0.0 for v in RERANK_VARIANTS}
    vs_dense = {v: {"better": 0, "worse": 0, "same": 0} for v in VARIANTS}
    report_cases = []

    for case in cases:
        q = case["question"]
        dense_pts = _dense_query(client, settings.collection,
                                 provider.embed_query(q), PREFETCH_LIMIT)
        sparse_pts = _sparse_query(client, settings.collection, q, PREFETCH_LIMIT)

        expected = [expected_key(e) for e in case["expected_evidence"]
                    if e.get("article_no") is not None or e.get("article_label")]
        expected_full = {(ln, *k) for ln, k in expected}

        fused = {w: fuse_rrf(dense_pts, sparse_pts, dense_weight=w) for w in (1, 2, 3)}
        dense_list = [_to_result(p, i, dense_rank=i) for i, p in enumerate(dense_pts, start=1)]
        pool = union_pool(dense_pts, sparse_pts, n_dense=RERANK_CANDIDATES, n_sparse=10)

        pools: dict[str, list[SearchResult]] = {
            "dense_rerank": dense_list[:RERANK_CANDIDATES],
            "rrf_w1_rerank": fused[1][:RERANK_CANDIDATES],
            "rrf_w2_rerank": fused[2][:RERANK_CANDIDATES],
            "union_rerank": pool,
        }

        variant_results: dict[str, list[SearchResult]] = {
            "dense": dense_list[:10],
            "rrf_w1": fused[1][:10],
            "rrf_w2": fused[2][:10],
            "rrf_w3": fused[3][:10],
        }
        for name, cand in pools.items():
            variant_results[name] = _rerank(settings, q, cand, top_k=10)

        per_case: dict = {
            "id": case["id"], "question": q,
            "expected": [
                {"law_name": ln, ("article_label" if k[0] == "L" else "article_no"): k[1]}
                for ln, k in expected
            ],
            "variants": {},
        }
        dense_r10 = None
        for v in VARIANTS:
            res = variant_results[v]
            hits = [_result_key_set(r) for r in res]
            m = case_metrics(expected, hits)
            aggs[v].add(m)
            entry: dict = {
                "top10": _to_json(res),
                "metrics": {
                    "recall_at_5": m.recall_at_5, "recall_at_10": m.recall_at_10,
                    "hit_at_5": m.hit_at_5, "mrr_at_10": m.mrr_at_10,
                },
            }
            if v in RERANK_VARIANTS:
                pool_keys = _pool_key_union(pools[v])
                pr = (sum(1 for e in expected_full if e in pool_keys) / len(expected_full)
                      if expected_full else 0.0)
                pool_recall_sum[v] += pr
                entry["pool_recall"] = pr
                entry["pool_size"] = len(pools[v])
            per_case["variants"][v] = entry
            if v == "dense":
                dense_r10 = m.recall_at_10

        for v in VARIANTS:
            if v == "dense":
                continue
            r10 = per_case["variants"][v]["metrics"]["recall_at_10"]
            if r10 > dense_r10:
                vs_dense[v]["better"] += 1
            elif r10 < dense_r10:
                vs_dense[v]["worse"] += 1
            else:
                vs_dense[v]["same"] += 1

        report_cases.append(per_case)

    n = len(report_cases)
    summary = {}
    for v in VARIANTS:
        a = aggs[v]
        row = {
            "n_cases": a.n_cases,
            "recall_at_5": round(a.recall_at_5, 4),
            "recall_at_10": round(a.recall_at_10, 4),
            "hit_at_5": round(a.hit_at_5, 4),
            "mrr_at_10": round(a.mrr_at_10, 4),
        }
        if v in RERANK_VARIANTS:
            row["pool_recall"] = round(pool_recall_sum[v] / n, 4) if n else 0.0
        row["vs_dense_recall10"] = vs_dense[v] if v != "dense" else None
        summary[v] = row

    report = {
        "case_file": str(case_file), "collection": settings.collection,
        "embed_model": settings.embedding_model, "started_at": stamp,
        "summary": summary, "cases": report_cases,
    }
    reports_dir.mkdir(parents=True, exist_ok=True)
    out = reports_dir / f"{stamp}_fusion_{case_file.stem}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        f"# Fusion experiment {case_file.name} — {stamp}",
        "",
        "| variant | n | recall@5 | recall@10 | hit@5 | MRR@10 | pool_recall | vs dense (better/worse/same) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for v in VARIANTS:
        s = summary[v]
        pr = f"{s['pool_recall']:.4f}" if "pool_recall" in s else "-"
        vd = s["vs_dense_recall10"]
        vd_s = f"{vd['better']}/{vd['worse']}/{vd['same']}" if vd else "-"
        md.append(f"| {v} | {s['n_cases']} | {s['recall_at_5']:.4f} | {s['recall_at_10']:.4f} "
                  f"| {s['hit_at_5']:.4f} | {s['mrr_at_10']:.4f} | {pr} | {vd_s} |")
    md.append("")
    out.with_suffix(".md").write_text("\n".join(md), encoding="utf-8")
    return out
