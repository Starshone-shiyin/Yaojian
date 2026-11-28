"""Local-only textbook MCQ experiment; no question text is shipped with code."""
from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from ..graph.llm import get_llm_client

CONDITIONS = ('A', 'B', 'C')


def select_cards(question: dict, blocks: list[dict], condition: str) -> list[dict]:
    """Deterministic literal concept matching; no gold answer is consulted."""
    if condition not in CONDITIONS:
        raise ValueError(condition)
    if condition == 'A':
        return []
    text = question['stem'] + '\n' + '\n'.join(o['text'] for o in question['options'])
    def hits(block):
        return sum(bool(c) and c in text for c in set(block['concepts']))
    matched = sorted((b for b in blocks if hits(b)),
                     key=lambda b: (not b['core'], -hits(b), b['id']))[:8]
    if condition == 'B':
        return matched
    combined = {b['id']: b for b in blocks if b['role'] != '自测' and b['core']}
    combined.update({b['id']: b for b in matched})
    return [combined[key] for key in sorted(combined)]


def score_answer(answer, gold):
    """Exact set score and no-false-positive partial credit."""
    if answer is None:
        return {'exact': 0, 'partial': 0.0}
    predicted, expected = set(answer), set(gold)
    return {'exact': int(predicted == expected),
            'partial': len(predicted & expected) / len(expected)
            if expected and predicted <= expected else 0.0}


def parse_answer(raw, option_ids):
    value = json.loads(raw)
    if not isinstance(value, dict) or not isinstance(value.get('reason'), str):
        raise ValueError('invalid response object/reason')
    answer = value.get('answer')
    if (not isinstance(answer, list) or not answer
            or any(not isinstance(x, str) or x not in option_ids for x in answer)
            or len(set(answer)) != len(answer)):
        raise ValueError('invalid answer option ids')
    return sorted(answer), value['reason']


def majority_answer(samples):
    """Vote on complete answer sets; no strict majority (including invalid) fails."""
    votes = Counter(tuple(s['answer']) for s in samples if s['answer'] is not None)
    if not votes:
        return None
    answer, count = votes.most_common(1)[0]
    return list(answer) if count > len(samples) / 2 else None


def sample_flips(rows):
    """Paired sampling-index diagnostics, separate from majority-vote review."""
    result = {'C_right_A_wrong': [], 'A_right_B_or_C_wrong': []}
    for row in rows:
        for i in range(3):
            a, b, c = (row['conditions'][k]['samples'][i]['exact'] for k in CONDITIONS)
            if c and not a:
                result['C_right_A_wrong'].append({'id': row['id'], 'sample': i + 1})
            if a and (not b or not c):
                result['A_right_B_or_C_wrong'].append({
                    'id': row['id'], 'sample': i + 1,
                    'wrong_conditions': [k for k, correct in [('B', b), ('C', c)] if not correct]})
    return result


def read_question_records(path: Path):
    if path.suffix.lower() == '.json':
        data = json.loads(path.read_text(encoding='utf-8'))
        return data['questions'] if isinstance(data, dict) else data
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def load_questions(bank_dir: Path, questions_file: Path | None = None):
    path = questions_file or bank_dir / 'law-21c-001/contract-ch09/questions.jsonl'
    questions, excluded = [], []
    seen = set()
    for q in read_question_records(path):
        if q['id'] in seen:
            raise ValueError(f"duplicate question id: {q['id']}")
        seen.add(q['id'])
        if q['type'] not in {'single_choice', 'multiple_choice', 'indeterminate_choice'}:
            continue
        gold = q.get('answer', {}).get('source', {}).get('selected_option_ids')
        if q.get('review', {}).get('issues') or not gold:
            excluded.append(q['id'])
            continue
        ids = {o['id'] for o in q['options']}
        if (not isinstance(gold, list) or any(x not in ids for x in gold)
                or len(set(gold)) != len(gold)
                or (q['type'] == 'single_choice' and len(gold) != 1)):
            raise ValueError(f"invalid standard answer: {q['id']}")
        questions.append(q)
    if not questions:
        raise ValueError('no eligible questions')
    return questions, excluded


def make_messages(question, cards, source, condition, sample):
    context = [{'card': b['card'], 'source': {
        'book': source['book'], 'pages': b['pages'], 'stance': b['stance']}}
               for b in cards]
    # Sample and condition are deliberately included in the existing cache key.
    system = (f'选择题流程验证 v1；条件{condition}；采样序号{sample}。'
              '根据题干和选项作答。学理卡仅供参考，须判断适用条件。'
              '只输出 JSON {"answer": ["A", ...], "reason": "..."}，'
              'answer 为选择的选项编号；不要输出 Markdown。')
    payload = {'type': question['type'], 'stem': question['stem'], 'options': question['options']}
    if cards:
        payload['cards'] = context
    return [{'role': 'system', 'content': system},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]


def evaluate(questions, tags, client, progress=None):
    def run_question(q):
        row = {'id': q['id'], 'type': q['type'],
               'gold': sorted(q['answer']['source']['selected_option_ids']), 'conditions': {}}
        row['assessment'] = q.get('assessment', {})
        row['source_review'] = q.get('review', {})
        for condition in CONDITIONS:
            cards = select_cards(q, tags['blocks'], condition)
            samples = []
            for sample in range(1, 4):
                messages = make_messages(q, cards, tags['source'], condition, sample)
                result = {'sample': sample, 'answer': None, 'reason': '', 'error': None}
                try:
                    raw = client.complete(messages)
                except Exception as exc:
                    # Avoid exception text which may contain provider URLs or secrets.
                    result['error'] = 'call:' + type(exc).__name__
                else:
                    try:
                        result['answer'], result['reason'] = parse_answer(raw, {o['id'] for o in q['options']})
                    except (ValueError, TypeError):
                        result['error'] = 'parse'
                result.update(score_answer(result['answer'], row['gold']))
                samples.append(result)
            majority = majority_answer(samples)
            row['conditions'][condition] = {
                'card_ids': [b['id'] for b in cards], 'samples': samples,
                'majority_answer': majority, 'majority_exact': score_answer(majority, row['gold'])['exact']}
        if progress:
            progress(q['id'])
        return row
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(run_question, questions))
    summary = {}
    for condition in CONDITIONS:
        rates = [sum(r['conditions'][condition]['samples'][i]['exact'] for r in rows) / len(rows)
                 for i in range(3)]
        multi = [r for r in rows if r['type'] == 'multiple_choice']
        indeterminate = [r for r in rows if r['type'] == 'indeterminate_choice']
        summary[condition] = {
            'errors': sum(s['error'] is not None for r in rows for s in r['conditions'][condition]['samples']),
            'sample_accuracies': rates, 'mean': sum(rates) / 3, 'min': min(rates), 'max': max(rates),
            'majority_accuracy': sum(r['conditions'][condition]['majority_exact'] for r in rows) / len(rows),
            'multiple_choice_partial': sum(s['partial'] for r in multi
                                           for s in r['conditions'][condition]['samples']) / (3 * len(multi)) if multi else None,
            'indeterminate_choice_partial': sum(s['partial'] for r in indeterminate
                                           for s in r['conditions'][condition]['samples']) / (3 * len(indeterminate)) if indeterminate else None}
    review = {'C_right_A_wrong': [], 'A_right_B_or_C_wrong': []}
    for r in rows:
        a, b, c = (r['conditions'][k]['majority_exact'] for k in CONDITIONS)
        if c and not a:
            review['C_right_A_wrong'].append(r['id'])
        if a and (not b or not c):
            review['A_right_B_or_C_wrong'].append(r['id'])
    return {'summary': summary, 'review': review, 'sample_review': sample_flips(rows), 'questions': rows}


def render_markdown(report):
    lines = ['# 学说选择题流程验证', '',
             f"题数：{len(report['questions'])}；每题每条件3次。样本太小，只能作为流程验证和方向信号，不能当结论。",
             '多数票按完整答案集合；无严格多数（含解析失败）计错。复核列表按多数票计算。', '',
             '|条件|平均正确率|最小|最大|多数票|多选部分分|不定项部分分|', '|---|---:|---:|---:|---:|---:|---:|']
    for k, s in report['summary'].items():
        partial = s['multiple_choice_partial']
        ic = s.get('indeterminate_choice_partial')
        lines.append(f"|{k}|{s['mean']:.2%}|{s['min']:.2%}|{s['max']:.2%}|{s['majority_accuracy']:.2%}|{partial if partial is not None else 'N/A'}|{ic if ic is not None else 'N/A'}|")
    lines += ['', '|题号|标准答案|A 三次 / 多数票|B 三次 / 多数票|C 三次 / 多数票|B卡编号|',
              '|---|---|---|---|---|---|']
    for r in report['questions']:
        values = []
        for k in CONDITIONS:
            arm = r['conditions'][k]
            values.append(', '.join(''.join(s['answer'] or []) or '失败' for s in arm['samples'])
                          + ' / ' + (''.join(arm['majority_answer'] or []) or '无多数'))
        lines.append('|'+ '|'.join([r['id'], ''.join(r['gold']), *values,
                                   ', '.join(r['conditions']['B']['card_ids'])]) + '|')
    lines += ['', '排除题：' + json.dumps(report.get('excluded_reasons', {}), ensure_ascii=False)]
    lines += ['', '按采样序号配对的翻转诊断：' + json.dumps(report.get('sample_review', {}), ensure_ascii=False)]
    lines += ['', 'C正确但A错误：' + (', '.join(report['review']['C_right_A_wrong']) or '无'),
              'A正确但B/C错误：' + (', '.join(report['review']['A_right_B_or_C_wrong']) or '无'),
              '', 'B卡是否误导须人工复核：JSON 保存每题卡编号、三次理由和错误；字面命中不保证适用性。']
    return '\n'.join(lines) + '\n'


def run_doctrine_mcq(tags_file=Path('data/doctrine_tags/违约责任.json'), reports_dir=Path('reports'),
                     questions_file: Path | None = None):
    bank = os.environ.get('QA_BANK_DIR')
    if not bank and questions_file is None:
        raise ValueError('请设置 QA_BANK_DIR 为题库根目录（包含 law-21c-001）')
    questions, excluded = load_questions(Path(bank or '.'), questions_file)
    tags = json.loads(Path(tags_file).read_text(encoding='utf-8'))
    client = get_llm_client()
    bank_file = questions_file or Path(bank) / 'law-21c-001/contract-ch09/questions.jsonl'
    excluded_reasons = {}
    for q in read_question_records(bank_file):
        if q['id'] in excluded:
            excluded_reasons[q['id']] = q.get('review', {}).get('issues') or ['missing_standard_answer']
    fingerprints = {
        'questions': hashlib.sha256(bank_file.read_bytes()).hexdigest(),
        'tags': hashlib.sha256(Path(tags_file).read_bytes()).hexdigest()}
    report = evaluate(questions, tags, client, progress=lambda qid: print(f'completed: {qid}', flush=True))
    report.update({'input_sha256': fingerprints, 'questions_file': str(bank_file.resolve()),
                   'question_types': dict(Counter(q['type'] for q in questions)),
                   'case_groups': len({q.get('assessment', {}).get('case_group_id', q['id']) for q in questions}),
                   'card_chapter': tags['source'].get('chapter'),
                   'excluded': excluded, 'excluded_reasons': excluded_reasons, 'model': client.settings.llm_model,
                   'temperature': client.settings.llm_temperature,
                   'majority_rule': 'strict majority of full answer sets; otherwise wrong'})
    reports_dir = Path(reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)
    out = reports_dir / (datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '_doctrine_mcq.json')
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    out.with_suffix('.md').write_text(render_markdown(report), encoding='utf-8')
    return out
