"""Pure, offline validation. Findings never contain source excerpts."""
from __future__ import annotations

import re
from collections import Counter

ENUMS = {
    'role': {'定义', '构成要件', '判断标准', '例外', '法律效果', '学说争议', '概念区分', '司法解释规则', '自测'},
    'source_type': {'教材', '教材脚注', '编者', '司法解释'},
    'stance': {'法条明文', '通说', '教材观点', '有争议'},
}
RELATIONS = {'区别于', '上位概念', '下位概念', '例外于', '依据', '竞合'}
CALLOUT = re.compile(r'^>\s*\[!(note|example|question|quote|success)\][+-]?\s*(.*)$')


def claim_id_sets(specs):
    """Recursively collect every id in resolved model dumps, except the claim id."""
    def collect(value):
        if isinstance(value, dict):
            return {value['id']} if set(value) == {'id'} else (
                ({value['id']} if 'id' in value else set()) |
                set().union(*(collect(v) for v in value.values())))
        if isinstance(value, list):
            return set().union(*(collect(v) for v in value))
        return set()
    return {key: collect(spec.model_dump()) - {spec.id} for key, spec in specs.items()}


def parse_note(text):
    sections, stack = [], []
    for line in text.splitlines():
        match = re.match(r'^(#{1,6})\s+(.+?)\s*#*$', line)
        if match:
            depth, title = len(match[1]), match[2]
            while stack and stack[-1][0] >= depth:
                stack.pop()
            stack.append((depth, title))
            sections.append({'path': [x[1] for x in stack], 'lines': []})
        elif sections:
            sections[-1]['lines'].append(line)
    for section in sections:
        section['paragraphs'] = [(i, line) for i, line in enumerate(section['lines'])
                                 if line.strip() and not line.lstrip().startswith('>')]
        boxes = []
        for i, line in enumerate(section['lines']):
            match = CALLOUT.match(line)
            if match:
                boxes.append({'kind': match[1], 'title': match[2], 'start': i, 'body': []})
            elif line.startswith('>') and boxes:
                if all(x.startswith('>') for x in section['lines'][boxes[-1]['start']:i]):
                    body = re.sub(r'^>\s?', '', line)
                    if body.strip():
                        boxes[-1]['body'].append(body)
        section['boxes'] = boxes
    return sections


def _path_matches(parts, path):
    parts = [x for x in parts if x not in {'…', '...'}]
    if not parts or parts[-1] != path[-1]:
        return False
    pos = 0
    for part in parts[:-1]:
        try:
            pos = path[:-1].index(part, pos) + 1
        except ValueError:
            return False
    return True


def resolve_anchor(sections, anchor, self_test=False):
    parts = [p.strip() for p in anchor.split('>')]
    match = re.fullmatch(r'第(\d+)段', parts[-1])
    if not match:
        return None
    n = int(match[1]) - 1
    if n < 0:
        return None
    titles, candidates = parts[:-1], []
    for si, section in enumerate(sections):
        if not self_test and _path_matches(titles, section['path']):
            if n < len(section['paragraphs']):
                li, text = section['paragraphs'][n]
                candidates.append((si, li, text))
        for bi, box in enumerate(section['boxes']):
            if not titles or titles[-1] != box['title']:
                continue
            if len(titles) > 1 and not _path_matches(titles[:-1], section['path']):
                continue
            target = box
            if self_test:
                if box['kind'] != 'question' or bi + 1 >= len(section['boxes']):
                    continue
                target = section['boxes'][bi + 1]
                if target['kind'] != 'success':
                    continue
                between = section['lines'][box['start'] + 1:target['start']]
                if any(s.strip() and not s.startswith('>') for s in between):
                    continue
            if n < len(target['body']):
                candidates.append((si, target['start'], target['body'][n]))
    return candidates[0] if len(candidates) == 1 else None


def extract_pages(text):
    pages = set()
    for start, end in re.findall(r'\|第(\d+)(?:[—–-](\d+))?页\]\]', text):
        pages.update(range(int(start), int(end or start) + 1))
    return pages


def longest_common_substring(a, b):
    previous, best = [0] * (len(b) + 1), 0
    for char in a:
        current = [0] * (len(b) + 1)
        for j, other in enumerate(b, 1):
            if char == other:
                current[j] = previous[j - 1] + 1
                best = max(best, current[j])
        previous = current
    return best


def audit(note_text: str, tags: dict, claim_ids: dict[str, set[str]]) -> list[dict]:
    findings = []
    def add(code, bid='', msg='', level='error'):
        findings.append(dict(level=level, code=code, block_id=bid, msg=msg or code))
    if not isinstance(tags, dict):
        add('structure', msg='标签须为对象')
        return findings
    source = tags.get('source')
    if not isinstance(source, dict) or any(not isinstance(source.get(k), str) or not source[k]
                                            for k in ('book', 'chapter', 'note_file')):
        add('structure', msg='source 缺少 book/chapter/note_file 字符串')
    if not isinstance(tags.get('blocks'), list):
        add('structure', msg='blocks 须为数组')
        return findings
    sections = parse_note(note_text)
    seen, covered, cores = set(), set(), Counter()
    all_ids = set().union(*claim_ids.values())
    self_count = 0
    for block in tags['blocks']:
        if not isinstance(block, dict):
            add('structure', msg='块须为对象')
            continue
        bid = block.get('id') if isinstance(block.get('id'), str) else ''
        valid = True
        for key in ('id', 'anchor', 'role', 'card', 'source_type', 'stance'):
            if not isinstance(block.get(key), str) or not block[key]:
                add('structure', bid, f'{key} 须为非空字符串'); valid = False
        for key in ('pages', 'concepts', 'articles', 'elements', 'claims', 'relations'):
            value = block.get(key)
            item_type = int if key in {'pages', 'articles'} else str
            if key == 'relations':
                item_type = dict
            if not isinstance(value, list) or any(type(x) is not item_type for x in value):
                add('structure', bid, f'{key} 数组类型错误'); valid = False
            elif key in {'pages', 'articles'} and any(x <= 0 for x in value):
                add('structure', bid, f'{key} 须为正整数'); valid = False
        for key in ('core', 'pages_inferred'):
            if (key == 'core' or key in block) and type(block.get(key)) is not bool:
                add('structure', bid, f'{key} 须为 bool'); valid = False
        if bid in seen:
            add('duplicate_id', bid)
        seen.add(bid)
        if not valid:
            continue
        for key, values in ENUMS.items():
            if block[key] not in values:
                add('enum', bid, f'{key} 取值无效')
        if len(block['card']) > 80:
            add('card_length', bid, 'card 超过80字')
        relations = set()
        for relation in block['relations']:
            if any(not isinstance(relation.get(k), str) or not relation[k] for k in ('from', 'type', 'to', 'basis')):
                add('relation_structure', bid); continue
            if relation['type'] not in RELATIONS:
                add('relation_type', bid)
            if len(relation['basis']) > 30:
                add('basis_length', bid)
            if relation['from'] == relation['to']:
                add('relation_self', bid)
            edge = tuple(relation[k] for k in ('from', 'type', 'to'))
            if edge in relations:
                add('relation_duplicate', bid)
            relations.add(edge)
        for claim in block['claims']:
            if claim not in claim_ids:
                add('unknown_claim', bid, claim)
        if block['elements'] and not block['claims']:
            add('missing_claim', bid)
        for element in set(block['elements']):
            if element not in all_ids:
                add('unknown_element', bid, element)
            if not any(element in claim_ids.get(c, set()) for c in block['claims']):
                add('element_claim', bid, element)
            if block['core']:
                cores[element] += 1
        if block['core'] and not block['elements']:
            add('core_without_element', bid, level='warn')
        self_count += block['role'] == '自测'
        resolved = resolve_anchor(sections, block['anchor'], block['role'] == '自测')
        if resolved is None:
            add('anchor', bid, '无法唯一解析标题或段号越界'); continue
        si, li, original = resolved
        covered.add((si, li))
        if not block.get('pages_inferred', False) and not set(block['pages']) <= extract_pages(original):
            add('pages', bid, 'pages 不是原文链接页码的子集')
        if block['source_type'] in {'编者', '司法解释'} and block['pages']:
            add('nontextbook_pages', bid, level='warn')
        length = longest_common_substring(block['card'], original)
        if length >= 12:
            add('copy', bid, f'最长公共连续子串为{length}字',
                'error' if block['source_type'] in {'教材', '教材脚注'} else 'warn')
        section_text = '\n'.join(sections[si]['lines'])
        for article in block['articles']:
            if not re.search(rf'(?<!\d){article}(?!\d)', section_text):
                add('article_absent', bid, f'标题区段未见条文号{article}', 'warn')
    for element, count in sorted(cores.items()):
        if count > 5:
            add('core_limit', msg=f'{element}: {count}块 core（上限5）')
    questions = sum(b['kind'] == 'question' for s in sections for b in s['boxes'])
    if questions != self_count:
        add('self_test_count', msg=f'question={questions}, 自测={self_count}', level='warn')
    for si, section in enumerate(sections):
        if any('复习整理' in p or '来源与核验' in p for p in section['path']):
            continue
        for n, (li, _) in enumerate(section['paragraphs'], 1):
            if (si, li) not in covered:
                add('uncovered', msg=' > '.join(section['path']) + f' > 第{n}段', level='warn')
    return findings
