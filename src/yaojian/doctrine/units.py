"""Local note segmentation; source excerpts must never be committed or logged."""
from __future__ import annotations

import re

from .audit import extract_pages, parse_note, resolve_anchor


def chapter_number(title: str) -> int:
    match = re.match(r'第([一二三四五六七八九十百\d]+)章', title)
    if not match:
        raise ValueError('note must start with a numbered chapter heading')
    value = match[1]
    if value.isdigit():
        return int(value)
    digits = {c: n for n, c in enumerate('零一二三四五六七八九')}
    total = current = 0
    for char in value:
        if char in digits:
            current = digits[char]
        else:
            total += (current or 1) * {'十': 10, '百': 100}[char]
            current = 0
    return total + current


def extract_units(note_text: str) -> list[dict]:
    """Return one unit per body paragraph, editorial callout or self-test.

    Statutory quote boxes and review-summary tables are not textbook paragraphs.
    Question units refer to the immediately following success box as in audit().
    The returned original/context fields are local working data, not tag fields.
    """
    sections = parse_note(note_text)
    if not sections:
        raise ValueError('note has no headings')
    chapter = chapter_number(sections[0]['path'][0])
    units = []

    def append(anchor, text, source_type, *, role=None, context=None):
        resolved = resolve_anchor(sections, anchor, role == '自测')
        if resolved is None:
            raise ValueError(f'chapter {chapter}: ambiguous or invalid anchor')
        if resolved[2] != text:
            raise ValueError(f'chapter {chapter}: anchor round-trip mismatch')
        units.append({'id': f'hsy-{chapter:02}-u-{len(units) + 1:04}',
                      'anchor': anchor, 'original': text, 'context': context or text,
                      'pages': sorted(extract_pages(text)), 'source_type_hint': source_type,
                      'role_hint': role})

    for section in sections:
        path = ' > '.join(section['path'])
        excluded = any('复习整理' in p or '来源与核验' in p for p in section['path'])
        if not excluded:
            for n, (_, paragraph) in enumerate(section['paragraphs'], 1):
                append(f'{path} > 第{n}段', paragraph,
                       '教材' if extract_pages(paragraph) else None)
        for i, box in enumerate(section['boxes']):
            if box['kind'] == 'question':
                if i + 1 >= len(section['boxes']) or section['boxes'][i + 1]['kind'] != 'success':
                    raise ValueError(f'chapter {chapter}: question without success box')
                answer = section['boxes'][i + 1]
                if not answer['body']:
                    raise ValueError(f'chapter {chapter}: empty success box')
                append(f"{path} > {box['title']} > 第1段", answer['body'][0], '编者',
                       role='自测', context='\n'.join([box['title'], *box['body'], *answer['body']]))
            elif not excluded and box['kind'] in {'note', 'example'}:
                for n, paragraph in enumerate(box['body'], 1):
                    source_type = '教材' if '教材案例' in box['title'] else '编者'
                    if box['title'].startswith('教材脚注'):
                        source_type = '教材脚注'
                    append(f"{path} > {box['title']} > 第{n}段", paragraph, source_type)
    return units
