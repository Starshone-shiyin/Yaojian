"""Validated authoring of rewritten tags. Source transport requires CLI opt-in."""
import hashlib
import json
from collections import Counter

from .audit import audit, longest_common_substring

GENERIC = {'请求', '责任', '权利', '义务', '规则', '法律', '当事人'}

INSTRUCTION = '''你将用户授权处理的教材笔记改写成中文学理标签。只输出JSON {"blocks":[...]}。
对每个输入unit输出且仅输出一块，保留id。不要摘抄，要保留适用条件、例外、限制和观点归属。
每块字段：id,role,concepts,articles,elements,claims,card,relations,source_type,stance,core。
role只能为定义、构成要件、判断标准、例外、法律效果、学说争议、概念区分、司法解释规则、自测。
source_type只能为教材、教材脚注、编者、司法解释；stance只能为法条明文、通说、教材观点、有争议。
card为独立可读的改写规则，建议30-60字、最多80字，不要引用原文，不得与原文连续重合12字。
不得以“教材指出/需要结合具体情况”等空话替代实质规则。原笔记学说分歧不得改写成唯一现行结论。
concepts为2-6个精确术语，禁止单独使用请求、责任、权利、义务、规则、法律、当事人作概念。
articles只填本段或上下文确实出现的条号整数，无法确认则[]。不要把页码当条号。
elements与claims仅能选配置中ID。只有规则确实帮助判断该要件才映射，不因出现“合同”即映射有效性；
未配置的制度可令elements/claims为空，不得造新ID。elements每项须属于所列至少一个claim。
relations是概念关系数组[{"from":"术语","type":"区别于|上位概念|下位概念|例外于|依据|竞合","to":"术语","basis":"30字内改写理由"}]。
不要为了填字段编造关系；无明确关系时[]。禁止自环、重复三元组。
core为bool，仅少量独立、实质的高价值规则取true；自测必须false。
source_type_hint如为编者请保持编者；没有hint时根据原文及标题判断，不把无页码自动当成编者。
role_hint如为自测必须保持自测；自测card应改写为提示考点的简短问题，不复制参考答案。
只有role_hint为自测才能标自测；其他案例中的问题可写成判断标准或审查提纲，不编造未给出的答案。
标题明确为教材案例或教材脚注的提示框保持对应教材来源，不能因提示框格式改归编者。
不要输出anchor、pages或原文。它们由本地程序根据源锚点建立。
'''


def make_prompt(units, config):
    return [{'role': 'system', 'content': INSTRUCTION},
            {'role': 'user', 'content': json.dumps({'claim_config': config, 'units': units}, ensure_ascii=False)}]


def author_cache_key(model, temperature, messages):
    value = {'model': model, 'temperature': temperature, 'messages': messages}
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def assemble(raw, units, source, note, ids):
    data = json.loads(raw)
    rows = data.get('blocks') if isinstance(data, dict) else None
    expected = {u['id']: u for u in units}
    if not isinstance(rows, list) or any(not isinstance(b, dict) for b in rows):
        raise ValueError('blocks must be object array')
    if Counter(b.get('id') for b in rows) != Counter(expected.keys()):
        raise ValueError('output IDs must match input exactly once')
    blocks = []
    fields = {'id','role','concepts','articles','elements','claims','card','relations','source_type','stance','core'}
    for row in rows:
        if set(row) != fields:
            raise ValueError(f"{row['id']}: field set mismatch")
        unit = expected[row['id']]
        if unit['role_hint'] and row['role'] != unit['role_hint']:
            raise ValueError(f"{row['id']}: role_hint mismatch")
        if row['role'] == '自测' and unit['role_hint'] != '自测':
            raise ValueError(f"{row['id']}: not a question/success pair; use a case review outline instead")
        if unit['source_type_hint'] == '编者' and row['source_type'] != '编者':
            raise ValueError(f"{row['id']}: editor attribution mismatch")
        if (unit['source_type_hint'] == '教材' and '教材案例' in unit['anchor']
                and row['source_type'] != '教材'):
            raise ValueError(f"{row['id']}: explicitly attributed textbook case must stay 教材")
        if unit['source_type_hint'] == '教材脚注' and row['source_type'] != '教材脚注':
            raise ValueError(f"{row['id']}: explicitly attributed textbook footnote must stay 教材脚注")
        if isinstance(row['concepts'], list) and any(c in GENERIC for c in row['concepts'] if isinstance(c,str)):
            raise ValueError(f"{row['id']}: replace generic concepts with precise terms")
        if row['role'] == '自测' and row['core']:
            raise ValueError(f"{row['id']}: self-test cannot be core")
        if isinstance(row['card'],str) and longest_common_substring(row['card'], unit['context']) >= 12:
            raise ValueError(f"{row['id']}: verbatim overlap >=12, rewrite with different wording")
        if isinstance(row['relations'], list):
            for relation in row['relations']:
                if (isinstance(relation, dict) and isinstance(relation.get('basis'), str)
                        and longest_common_substring(relation['basis'], unit['context']) >= 12):
                    raise ValueError(f"{row['id']}: relation basis overlap >=12, rewrite rationale")
        blocks.append({**row, 'anchor':unit['anchor'],
                       'pages':unit['pages'] if row['source_type'] in {'教材','教材脚注'} else []})
    findings = audit(note, {'source':source,'blocks':blocks}, ids)
    errors = [f for f in findings if f['level']=='error' and f['code']!='core_limit']
    if errors:
        raise ValueError(json.dumps(errors[:8],ensure_ascii=False))
    lookup = {b['id']: b for b in blocks}
    return [lookup[u['id']] for u in units]


def select_core(blocks, existing_counts, limit=5):
    """Keep existing cards untouched; admit new core suggestions within global caps."""
    counts = Counter(existing_counts)
    selected, suppressed = [], []
    for original in blocks:
        block = dict(original)
        if block['core'] and any(counts[e] >= limit for e in set(block['elements'])):
            block['core'] = False
            suppressed.append(block['id'])
        if block['core']:
            counts.update(set(block['elements']))
        selected.append(block)
    return selected, suppressed
