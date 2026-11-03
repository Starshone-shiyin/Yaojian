"""Parse statute .txt files into Article records.

Source format: lines indented with full-width spaces (U+3000), a leading
目录 (table of contents) block that must be skipped, structural headings
编/分编/章/节/附则, and articles starting with 第N条 where N is a Chinese
numeral (possibly > 1000, e.g. 第一千二百六十条).
"""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel

ARTICLE_PATTERN = re.compile(r"^第([一二三四五六七八九十百千万零〇\d]+)条(之[一二三四五六七八九十]+)?")
HEADING_PATTERN = re.compile(r"^第([一二三四五六七八九十百千万零〇\d]+)(分编|编|章|节)\s*(.*)$")
FUZE_PATTERN = re.compile(r"^附[　\s]*则$")
APPENDIX_PATTERN = re.compile(r"^附[表录]")
LEADER_PAGE_PATTERN = re.compile(r"\s*[.．。·…\-—_]{2,}\s*\d+\s*$")
PAGE_NUMBER_PATTERN = re.compile(r"^\d+$")

CHINESE_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
CHINESE_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}

_LEVEL_ORDER = {"编": 0, "分编": 1, "章": 2, "节": 3, "附则": 0}


class Article(BaseModel):
    law_name: str
    category: str
    article_no: int
    article_label: str
    chapter_path: str
    text: str
    paragraphs: list[str]


def chinese_numeral_to_int(text: str) -> int | None:
    """Convert a Chinese numeral (incl. 十/百/千/万/零) to int; None on failure."""
    if text.isdigit():
        return int(text)
    total = 0
    section = 0
    number = 0
    for char in text:
        if char in CHINESE_DIGITS:
            number = CHINESE_DIGITS[char]
        elif char in CHINESE_UNITS:
            unit = CHINESE_UNITS[char]
            if unit == 10000:
                section = (section + number) * unit
                total += section
                section = 0
            else:
                section += (number or 1) * unit
            number = 0
        else:
            return None
    return total + section + number


def int_to_chinese_numeral(value: int) -> str:
    if value <= 0:
        return str(value)
    if value < 10:
        return "零一二三四五六七八九"[value]
    if value < 20:
        return "十" + (int_to_chinese_numeral(value % 10) if value % 10 else "")
    if value < 100:
        tens, ones = divmod(value, 10)
        return int_to_chinese_numeral(tens) + "十" + (int_to_chinese_numeral(ones) if ones else "")
    if value < 1000:
        hundreds, rest = divmod(value, 100)
        inner = int_to_chinese_numeral(rest)
        if rest and rest < 10:
            inner = "零" + inner
        return int_to_chinese_numeral(hundreds) + "百" + (inner if rest else "")
    thousands, rest = divmod(value, 1000)
    inner = int_to_chinese_numeral(rest)
    if rest and rest < 100:
        inner = "零" + inner
    return int_to_chinese_numeral(thousands) + "千" + (inner if rest else "")


def clean_line(line: str) -> str:
    cleaned = line.strip().replace("　", " ")
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = LEADER_PAGE_PATTERN.sub("", cleaned).strip()
    return cleaned


def strip_toc(lines: list[str]) -> list[str]:
    """Drop the 目录 block: from a line that is exactly 目录 until two
    consecutive blank lines follow at least one TOC entry."""
    out: list[str] = []
    in_toc = False
    saw_entry = False
    blank_count = 0
    for raw in lines:
        cleaned = clean_line(raw)
        compact = re.sub(r"\s+", "", cleaned)
        if not in_toc and compact == "目录":
            in_toc = True
            saw_entry = False
            blank_count = 0
            continue
        if in_toc:
            if cleaned:
                saw_entry = True
                blank_count = 0
                continue
            if saw_entry:
                blank_count += 1
                if blank_count >= 2:
                    in_toc = False
                continue
            continue
        out.append(raw)
    return lines if in_toc else out


def parse_file(path: Path, category: str) -> list[Article]:
    text = path.read_text(encoding="utf-8")
    return parse_text(text, law_name=path.stem, category=category)


def parse_text(text: str, law_name: str, category: str) -> list[Article]:
    lines = strip_toc(text.splitlines())

    articles: list[Article] = []
    # hierarchy state: level index -> heading title
    hierarchy: dict[int, str] = {}
    cur_label: str | None = None
    cur_no: int | None = None
    cur_paras: list[str] = []
    cur_para: list[str] = []

    def chapter_path() -> str:
        return " / ".join(hierarchy[k] for k in sorted(hierarchy))

    def flush_para() -> None:
        nonlocal cur_para
        joined = " ".join(cur_para).strip()
        if joined:
            cur_paras.append(joined)
        cur_para = []

    def flush_article() -> None:
        nonlocal cur_label, cur_no, cur_paras
        flush_para()
        if cur_label is not None and cur_no is not None and cur_paras:
            articles.append(Article(
                law_name=law_name,
                category=category,
                article_no=cur_no,
                article_label=cur_label,
                chapter_path=chapter_path(),
                text="\n".join(cur_paras),
                paragraphs=list(cur_paras),
            ))
        cur_label = None
        cur_no = None
        cur_paras = []

    for raw in lines:
        line = clean_line(raw)
        if PAGE_NUMBER_PATTERN.match(line):
            continue
        if not line:
            flush_para()
            continue

        m = HEADING_PATTERN.match(line)
        if m:
            flush_article()
            num, unit, title = m.groups()
            heading = f"第{num}{unit}" + (f" {title.strip()}" if title.strip() else "")
            level = _LEVEL_ORDER[unit]
            hierarchy[level] = heading
            for k in [k for k in hierarchy if k > level]:
                del hierarchy[k]
            continue
        if FUZE_PATTERN.match(line):
            flush_article()
            level = _LEVEL_ORDER["附则"]
            hierarchy[level] = "附则"
            for k in [k for k in hierarchy if k > level]:
                del hierarchy[k]
            continue
        m = ARTICLE_PATTERN.match(line)
        if m:
            flush_article()
            no = chinese_numeral_to_int(m.group(1))
            cur_label = f"第{m.group(1)}条{m.group(2) or ''}"
            cur_no = no
            rest = line[m.end():].strip()
            cur_para = [rest] if rest else []
            continue
        if APPENDIX_PATTERN.match(line):
            flush_article()
            continue

        # continuation line inside current article (or preamble — dropped)
        if cur_label is not None:
            cur_para.append(line)

    flush_article()
    return articles


def parse_corpus(corpus_dir: Path) -> list[Article]:
    articles: list[Article] = []
    for path in sorted(corpus_dir.rglob("*.txt")):
        category = path.parent.relative_to(corpus_dir).as_posix()
        articles.extend(parse_file(path, category))
    return articles


def numbering_anomalies(articles: list[Article]) -> dict[str, list[str]]:
    """Per law: duplicate article numbers and gaps in the sequence."""
    by_law: dict[str, list[int]] = {}
    for a in articles:
        by_law.setdefault(a.law_name, []).append(a.article_no)
    report: dict[str, list[str]] = {}
    for law, nos in by_law.items():
        issues: list[str] = []
        seen: dict[int, int] = {}
        for n in nos:
            seen[n] = seen.get(n, 0) + 1
        dups = sorted(n for n, c in seen.items() if c > 1)
        if dups:
            issues.append(f"duplicate article_no: {dups}")
        uniq = sorted(seen)
        if uniq:
            missing = [n for n in range(uniq[0], uniq[-1] + 1) if n not in seen]
            if missing:
                issues.append(f"gaps (missing article_no): {missing}")
        if issues:
            report[law] = issues
    return report
