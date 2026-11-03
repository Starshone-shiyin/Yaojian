"""Retrieval metrics. Match on (normalized law_name, article_no), except that
sub-articles (第N条之X) only match when the expected item explicitly names the
sub-article label — a hit on 第二百五十三条之一 must not satisfy expected
article_no=253. Each expected item can be matched at most once."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


def normalize_law_name(name: str) -> str:
    name = re.sub(r"\s+", "", name)
    name = re.sub(r"GB.*$", "", name)
    return name


def _norm_label(label: str) -> str:
    return re.sub(r"\s+", "", label)


def result_key(law_name: str, article_no: int, article_label: str = "") -> set[tuple]:
    """Candidate keys a hit may satisfy. Sub-articles (label containing 之)
    get only the label key — never the plain article_no key."""
    ln = normalize_law_name(law_name)
    label = _norm_label(article_label)
    if "之" in label:
        return {(ln, "L", label)}
    keys = {(ln, "N", article_no)}
    if label:
        keys.add((ln, "L", label))
    return keys


def expected_key(item: dict) -> tuple[str, tuple]:
    ln = normalize_law_name(item.get("law_name", ""))
    if item.get("article_label"):
        return ln, ("L", _norm_label(item["article_label"]))
    return ln, ("N", item.get("article_no"))


@dataclass
class CaseMetrics:
    recall_at_5: float
    recall_at_10: float
    hit_at_5: float
    mrr_at_10: float


def case_metrics(expected: list[tuple[str, tuple]], hits: list[set[tuple]]) -> CaseMetrics:
    """expected: [(law_name, key)] from expected_key. hits: per-rank key sets
    from result_key, ordered by rank."""
    if not expected:
        return CaseMetrics(0.0, 0.0, 0.0, 0.0)

    top5 = hits[:5]
    top10 = hits[:10]

    union5: set = set().union(*top5) if top5 else set()
    union10: set = set().union(*top10) if top10 else set()

    matched5 = sum(1 for ln, k in expected if (ln, *k) in union5)
    matched10 = sum(1 for ln, k in expected if (ln, *k) in union10)
    hit5 = 1.0 if matched5 > 0 else 0.0

    expected_full = {(ln, *k) for ln, k in expected}
    mrr = 0.0
    seen_keys: set = set()
    for rank, keys in enumerate(top10, start=1):
        new = keys - seen_keys
        seen_keys |= keys
        if new & expected_full:
            mrr = 1.0 / rank
            break

    return CaseMetrics(
        recall_at_5=matched5 / len(expected),
        recall_at_10=matched10 / len(expected),
        hit_at_5=hit5,
        mrr_at_10=mrr,
    )


def acceptable_hit_at_10(expected: list[tuple[str, tuple]],
                         acceptable: list[tuple[str, tuple]],
                         hits: list[set[tuple]]) -> float:
    """1.0 if any expected OR acceptable item appears in top10."""
    union10: set = set().union(*hits[:10]) if hits else set()
    for ln, k in list(expected) + list(acceptable):
        if (ln, *k) in union10:
            return 1.0
    return 0.0


@dataclass
class AggregateMetrics:
    acceptable_hit_at_10: float = 0.0
    n_cases: int = 0
    recall_at_5: float = 0.0
    recall_at_10: float = 0.0
    hit_at_5: float = 0.0
    mrr_at_10: float = 0.0
    _sum: dict = field(default_factory=lambda: {"r5": 0.0, "r10": 0.0, "h5": 0.0, "mrr": 0.0, "ah10": 0.0})

    def add(self, m: CaseMetrics, acceptable_hit: float = 0.0) -> None:
        self.n_cases += 1
        self._sum["r5"] += m.recall_at_5
        self._sum["r10"] += m.recall_at_10
        self._sum["h5"] += m.hit_at_5
        self._sum["mrr"] += m.mrr_at_10
        self._sum["ah10"] += acceptable_hit
        if self.n_cases:
            self.recall_at_5 = self._sum["r5"] / self.n_cases
            self.recall_at_10 = self._sum["r10"] / self.n_cases
            self.hit_at_5 = self._sum["h5"] / self.n_cases
            self.mrr_at_10 = self._sum["mrr"] / self.n_cases
            self.acceptable_hit_at_10 = self._sum["ah10"] / self.n_cases
