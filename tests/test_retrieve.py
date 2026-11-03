from types import SimpleNamespace

import httpx
import pytest

from yaojian.retrieve import RRF_K, SearchResult, _rerank, fuse_rrf


def pt(pid, law="法A", no=1, label="第一条"):
    return SimpleNamespace(
        id=pid, score=0.9,
        payload={"law_name": law, "article_no": no, "article_label": label,
                 "chapter_path": "", "text": "t"},
    )


def test_fusion_score_math():
    dense = [pt("a"), pt("b")]
    sparse = [pt("b"), pt("c")]
    fused = fuse_rrf(dense, sparse)
    by_id = {r.point_id: r for r in fused}
    # b: dense rank2 + sparse rank1
    assert by_id["b"].score == pytest.approx(1/(RRF_K+2) + 1/(RRF_K+1))
    assert by_id["a"].score == pytest.approx(1/(RRF_K+1))
    assert by_id["c"].score == pytest.approx(1/(RRF_K+2))
    # b first (two lists), then a (dense rank1) before c
    assert [r.point_id for r in fused] == ["b", "a", "c"]


def test_tie_break_deterministic_regardless_of_input_order():
    # Cross-list tie: a@dense rank2 vs c@sparse rank2 -> equal score and equal
    # best rank; dense rank (2 vs inf) decides, independent of input order.
    def build():
        return fuse_rrf([pt("x"), pt("a")], [pt("y"), pt("c")])

    f1 = build()
    f2 = build()
    assert [r.point_id for r in f1] == [r.point_id for r in f2]
    ids = [r.point_id for r in f1]
    assert ids.index("a") < ids.index("c")

    # Fully tied (same score, same best rank, same dense rank=inf) is only
    # possible for sparse-only docs at different sparse ranks — which differ
    # in score, so in practice point_id is the last resort; verify ordering
    # is purely key-driven by repeating with extra duplicate input points.
    f3 = fuse_rrf([pt("x"), pt("a"), pt("a")], [pt("y"), pt("c"), pt("c")])
    assert [r.point_id for r in f3] == ids


def test_sparse_only_doc_has_dense_rank_none():
    fused = fuse_rrf([pt("a")], [pt("s")])
    by_id = {r.point_id: r for r in fused}
    assert by_id["s"].dense_rank is None
    assert by_id["s"].sparse_rank == 1
    assert by_id["a"].sparse_rank is None
    assert by_id["a"].dense_rank == 1


def test_rerank_tie_break_by_fused_rank(monkeypatch):
    results = [
        SearchResult(law_name="法", article_no=1, article_label="第一条",
                     chapter_path="", text="t1", score=0.0, rank=1, point_id="p1"),
        SearchResult(law_name="法", article_no=2, article_label="第二条",
                     chapter_path="", text="t2", score=0.0, rank=2, point_id="p2"),
    ]

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            # same relevance_score, API returns index 1 first
            return {"results": [
                {"index": 1, "relevance_score": 0.5},
                {"index": 0, "relevance_score": 0.5},
            ]}

    monkeypatch.setattr(httpx, "post", lambda *a, **kw: FakeResp())
    settings = SimpleNamespace(siliconflow_base_url="https://x/v1",
                               siliconflow_api_key="k", rerank_model="m")
    out = _rerank(settings, "q", results, top_k=2)
    # tie -> fused order preserved (index 0 first)
    assert [r.point_id for r in out] == ["p1", "p2"]
    assert [r.rank for r in out] == [1, 2]
