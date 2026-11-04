"""Citation parsing/resolution shared by MCP verify_citation and tests.
No network calls."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .corpus.parser import chinese_numeral_to_int, int_to_chinese_numeral

_ARTICLE_RE = re.compile(
    r"^(?:第)?([一二三四五六七八九十百千万零〇\d]+)条?(之[一二三四五六七八九十]+)?$")


def parse_article_label(article: str) -> tuple[int | None, str | None]:
    """'584' | '第五百八十四条' | '五百八十四' | '第一百三十四条之一' ->
    (article_no, label 第N条/第N条之X)."""
    m = _ARTICLE_RE.match(article.strip())
    if not m:
        return None, None
    no = chinese_numeral_to_int(m.group(1))
    if no is None:
        return None, None
    label = f"第{int_to_chinese_numeral(no)}条{m.group(2) or ''}"
    return no, label


def normalize_law_input(name: str) -> str:
    return re.sub(r"\s+", "", name).strip("《》〈〉\"' ")


def corpus_law_names(manifest_path: Path = Path("data/index_manifest.json"),
                     corpus_dir: Path = Path("data/corpus")) -> list[str]:
    if manifest_path.exists():
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        names = sorted({Path(f["path"]).stem for f in data.get("corpus_files", [])})
        if names:
            return names
    if corpus_dir.exists():
        return sorted(p.stem for p in corpus_dir.rglob("*.txt"))
    return []


def resolve_law_name(raw: str, law_names: list[str]) -> tuple[str | None, list[str]]:
    """Exact -> unique substring match. Returns (resolved|None, candidates)."""
    q = normalize_law_input(raw)
    if not q:
        return None, []
    if q in law_names:
        return q, []
    hits = [n for n in law_names if q in n]
    if len(hits) == 1:
        return hits[0], []
    return None, hits[:5]
