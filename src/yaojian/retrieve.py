"""Search modes: dense, sparse, hybrid (deterministic client-side RRF), hybrid_rerank,
union_rerank (default: dense top30 + unseen sparse top10 -> rerank; best on dev in the
2026-11-03 fusion experiment, see reports/*_fusion_*.md)."""

from __future__ import annotations

import httpx
from pydantic import BaseModel
from qdrant_client import QdrantClient
from qdrant_client.http import models as qm

from .config import Settings, get_settings
from .embeddings.factory import get_embedding_provider
from .index import DENSE_NAME, SPARSE_NAME
from .sparse import lexical_sparse_vector

# Standard RRF constant. Qdrant's built-in FusionQuery(RRF) uses a much
# smaller effective k, which produces many exact score ties with
# nondeterministic server-side tie order — hence client-side fusion.
RRF_K = 60
PREFETCH_LIMIT = 50
RERANK_CANDIDATES = 30


class SearchResult(BaseModel):
    law_name: str
    article_no: int
    article_label: str
    chapter_path: str
    text: str
    score: float
    rank: int
    point_id: str
    dense_rank: int | None = None
    sparse_rank: int | None = None


def _to_result(point: qm.ScoredPoint, rank: int, score: float | None = None,
               dense_rank: int | None = None, sparse_rank: int | None = None) -> SearchResult:
    p = point.payload or {}
    return SearchResult(
        law_name=p.get("law_name", ""),
        article_no=p.get("article_no", 0),
        article_label=p.get("article_label", ""),
        chapter_path=p.get("chapter_path", ""),
        text=p.get("text", ""),
        score=float(score if score is not None else point.score),
        rank=rank,
        point_id=str(point.id),
        dense_rank=dense_rank,
        sparse_rank=sparse_rank,
    )


def _dense_query(client: QdrantClient, collection: str, vector: list[float], limit: int):
    return client.query_points(
        collection_name=collection,
        query=vector,
        using=DENSE_NAME,
        limit=limit,
        with_payload=True,
    ).points


def _sparse_query(client: QdrantClient, collection: str, query: str, limit: int):
    sv = lexical_sparse_vector(query)
    return client.query_points(
        collection_name=collection,
        query=qm.SparseVector(indices=sv["indices"], values=sv["values"]),
        using=SPARSE_NAME,
        limit=limit,
        with_payload=True,
    ).points


def fuse_rrf(dense_points: list, sparse_points: list,
             dense_weight: float = 1.0, sparse_weight: float = 1.0) -> list[SearchResult]:
    """Deterministic client-side weighted RRF:
    score = dense_weight/(RRF_K+rd) + sparse_weight/(RRF_K+rs).

    Tie-break: best rank across lists, then dense rank (missing = inf),
    then str(point_id) — fully deterministic regardless of input order.
    """
    dense_rank: dict[str, int] = {}
    for i, p in enumerate(dense_points, start=1):
        dense_rank.setdefault(str(p.id), i)
    sparse_rank: dict[str, int] = {}
    for i, p in enumerate(sparse_points, start=1):
        sparse_rank.setdefault(str(p.id), i)
    by_id: dict[str, qm.ScoredPoint] = {}
    for p in list(dense_points) + list(sparse_points):
        by_id.setdefault(str(p.id), p)

    def score(pid: str) -> float:
        s = 0.0
        if pid in dense_rank:
            s += dense_weight / (RRF_K + dense_rank[pid])
        if pid in sparse_rank:
            s += sparse_weight / (RRF_K + sparse_rank[pid])
        return s

    def sort_key(pid: str):
        best = min(dense_rank.get(pid, float("inf")), sparse_rank.get(pid, float("inf")))
        return (-score(pid), best, dense_rank.get(pid, float("inf")), pid)

    ordered = sorted(by_id, key=sort_key)
    return [
        _to_result(by_id[pid], rank=i, score=score(pid),
                   dense_rank=dense_rank.get(pid), sparse_rank=sparse_rank.get(pid))
        for i, pid in enumerate(ordered, start=1)
    ]


def union_pool(dense_points: list, sparse_points: list,
               n_dense: int = 30, n_sparse: int = 10) -> list[SearchResult]:
    """Candidate pool: dense top n_dense (dense order), then sparse top
    n_sparse not already present (sparse order). Deduped by point id."""
    seen: set[str] = set()
    pool: list[SearchResult] = []
    for i, p in enumerate(dense_points[:n_dense], start=1):
        seen.add(str(p.id))
        pool.append(_to_result(p, rank=len(pool) + 1, score=0.0,
                               dense_rank=i, sparse_rank=None))
    for i, p in enumerate(sparse_points[:n_sparse], start=1):
        pid = str(p.id)
        if pid in seen:
            continue
        seen.add(pid)
        pool.append(_to_result(p, rank=len(pool) + 1, score=0.0,
                               dense_rank=None, sparse_rank=i))
    # fill dense_rank/sparse_rank where a doc appears in both lists
    sparse_rank = {str(p.id): i for i, p in enumerate(sparse_points, start=1)}
    dense_rank = {str(p.id): i for i, p in enumerate(dense_points, start=1)}
    for r in pool:
        r.dense_rank = dense_rank.get(r.point_id)
        r.sparse_rank = sparse_rank.get(r.point_id)
    return pool


def _rerank(settings: Settings, query: str, results: list[SearchResult], top_k: int) -> list[SearchResult]:
    """SiliconFlow /rerank. Raises on failure — no silent fallback.
    Equal relevance_score keeps the fused order (stable sort)."""
    docs = [f"《{r.law_name}》{r.chapter_path} {r.article_label}\n{r.text}" for r in results]
    resp = httpx.post(
        f"{settings.siliconflow_base_url.rstrip('/')}/rerank",
        headers={"Authorization": f"Bearer {settings.siliconflow_api_key}"},
        json={
            "model": settings.rerank_model,
            "query": query,
            "documents": docs,
            "top_n": top_k,
            "return_documents": False,
        },
        timeout=60.0,
    )
    resp.raise_for_status()
    # tie-break by fused rank: item["index"] is the doc position = fused rank
    ranked = sorted(resp.json()["results"], key=lambda d: (-d["relevance_score"], d["index"]))
    out = []
    for rank, item in enumerate(ranked[:top_k], start=1):
        r = results[item["index"]].model_copy()
        r.score = float(item["relevance_score"])
        r.rank = rank
        out.append(r)
    return out


def search(
    query: str,
    top_k: int = 10,
    mode: str = "union_rerank",
    settings: Settings | None = None,
    client: QdrantClient | None = None,
    provider=None,
) -> list[SearchResult]:
    settings = settings or get_settings()
    client = client or QdrantClient(url=settings.qdrant_url)
    provider = provider or get_embedding_provider(settings)

    if mode == "dense":
        pts = _dense_query(client, settings.collection, provider.embed_query(query), top_k)
        return [_to_result(pt, i, dense_rank=i) for i, pt in enumerate(pts, start=1)]

    if mode == "sparse":
        pts = _sparse_query(client, settings.collection, query, top_k)
        return [_to_result(pt, i, sparse_rank=i) for i, pt in enumerate(pts, start=1)]

    if mode in ("hybrid", "hybrid_rerank"):
        dense_pts = _dense_query(client, settings.collection, provider.embed_query(query), PREFETCH_LIMIT)
        sparse_pts = _sparse_query(client, settings.collection, query, PREFETCH_LIMIT)
        fused = fuse_rrf(dense_pts, sparse_pts)
        if mode == "hybrid":
            return fused[:top_k]
        return _rerank(settings, query, fused[:RERANK_CANDIDATES], top_k)

    if mode == "union_rerank":
        dense_pts = _dense_query(client, settings.collection, provider.embed_query(query), PREFETCH_LIMIT)
        sparse_pts = _sparse_query(client, settings.collection, query, PREFETCH_LIMIT)
        return _rerank(settings, query, union_pool(dense_pts, sparse_pts, n_dense=RERANK_CANDIDATES), top_k)

    raise ValueError(f"unknown search mode: {mode!r}")
