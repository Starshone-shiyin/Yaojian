"""Yaojian MCP server (stdio). Tools: search_statutes, verify_citation,
analyze_claim. Started via `python -m yaojian mcp`."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from mcp.server import MCPServer

_REPO_ROOT = Path(__file__).resolve().parents[2]
os.chdir(_REPO_ROOT)  # .env / config/claims / prompts / .cache are cwd-relative

from .citations import (  # noqa: E402
    corpus_law_names,
    parse_article_label,
    resolve_law_name,
)
from .config import get_settings  # noqa: E402
from .index import article_point_id  # noqa: E402

server = MCPServer(name="yaojian", instructions="中国法条检索与要件图谱分析服务")


@server.tool(structured_output=False)
def search_statutes(query: str, top_k: int = 10, mode: str | None = None) -> list[dict]:
    """在中国法律法规库中检索相关条文。返回按相关度排序的条文列表，
    每项含 rank/law_name/article_label/chapter_path/text/score/point_id。
    mode 可选：dense（语义向量）、sparse（词法）、hybrid（RRF 融合）、
    hybrid_rerank、union_rerank（默认，检索质量最好）。"""
    from .retrieve import search
    top_k = max(1, min(30, int(top_k)))
    kwargs = {"mode": mode} if mode else {}
    results = search(query, top_k=top_k, **kwargs)
    return [
        {
            "rank": r.rank, "law_name": r.law_name, "article_label": r.article_label,
            "chapter_path": r.chapter_path, "text": r.text, "score": r.score,
            "point_id": r.point_id,
        }
        for r in results
    ]


@server.tool(structured_output=False)
def verify_citation(law_name: str, article: str, paragraph: int | None = None) -> dict:
    """核验一条法律引用是否真实存在于已索引的法条库中（不做语义检索、
    不调用 LLM）。law_name 可用全称或简称（如“民法典”“个人信息保护法”）；
    article 支持 “584”“第五百八十四条”“五百八十四”“第一百三十四条之一”。
    paragraph 为款序号（1 起）。exists=false 只表示该条文不在本索引语料库中，
    不代表它在法律上不存在。exists=false 时返回候选法律名。"""
    from qdrant_client import QdrantClient
    settings = get_settings()
    names = corpus_law_names()
    resolved, candidates = resolve_law_name(law_name, names)
    if resolved is None:
        return {"exists": False, "law_name": law_name, "candidates": candidates}
    no, label = parse_article_label(article)
    if no is None:
        return {"exists": False, "law_name": resolved, "resolved_from": law_name,
                "error": f"无法解析条文编号: {article!r}"}
    pid = article_point_id(resolved, label)
    recs = QdrantClient(url=settings.qdrant_url).retrieve(
        collection_name=settings.collection, ids=[pid], with_payload=True)
    if not recs:
        return {"exists": False, "law_name": resolved, "resolved_from": law_name,
                "article_label": label, "point_id": pid}
    p = recs[0].payload or {}
    paras = p.get("paragraphs") or []
    paragraph_exists = None
    text = p.get("text", "")
    error = None
    if paragraph is not None:
        paragraph_exists = 1 <= paragraph <= len(paras)
        if paragraph_exists:
            text = paras[paragraph - 1]
        else:
            text = ""
            error = (f"该款不存在：《{resolved}》{p.get('article_label', label)} "
                     f"共 {len(paras)} 款，第 {paragraph} 款超出范围")
    return {
        "exists": True, "law_name": resolved, "resolved_from": law_name,
        "article_label": p.get("article_label", label),
        "paragraph": paragraph, "paragraph_exists": paragraph_exists,
        "paragraph_count": len(paras), "text": text,
        "chapter_path": p.get("chapter_path", ""), "point_id": pid,
        **({"error": error} if error else {}),
    }


@server.tool(structured_output=False)
def analyze_claim(narrative: str, use_cache: bool = True) -> dict:
    """对一段案情叙述做要件图谱初步分析：抽取事实、匹配请求权、
    逐要件/抗辩判定状态并附规范条文。返回完整 Analysis JSON（含 Mermaid）。
    结果为初步要件分析，不构成法律意见，需人工复核。"""
    from .graph.pipeline import analyze
    a = analyze(narrative, use_cache=use_cache)
    out = a.model_dump()
    out["disclaimer"] = "初步要件分析，不构成法律意见，需人工复核"
    return out


def main() -> None:
    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":
    main()
