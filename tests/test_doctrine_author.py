import json

import pytest

from yaojian.doctrine.author import assemble, author_cache_key, select_core
from yaojian.doctrine.units import extract_units


NOTE = '# 第四章 履行\n## 方式\n双方应按事先确定的地点完成给付 [[书|第10页]]\n'
SOURCE = {'book': '测试书', 'chapter': '第四章 履行', 'note_file': 'test.md'}


def row():
    return {'id': 'hsy-04-u-0001', 'role': '判断标准', 'concepts': ['履行地点', '给付方式'],
            'articles': [], 'elements': ['due'], 'claims': ['performance'],
            'card': '给付的地点先依约定确定。', 'relations': [], 'source_type': '教材',
            'stance': '教材观点', 'core': True}


def generate(rows):
    return assemble(json.dumps({'blocks': rows}), extract_units(NOTE), SOURCE, NOTE,
                    {'performance': {'due'}})


def test_assemble_injects_local_provenance():
    block = generate([row()])[0]
    assert block['pages'] == [10]
    assert block['anchor'] == '第四章 履行 > 方式 > 第1段'
    assert 'original' not in block


@pytest.mark.parametrize('change', [
    {'id': 'invented'}, {'elements': ['invented']}, {'concepts': ['责任']},
    {'card': '双方应按事先确定的地点完成给付'}, {'pages': [999]},
    {'relations': [{'from': '地点', 'type': '依据', 'to': '约定',
                    'basis': '双方应按事先确定的地点完成给付'}]},
    {'role': '自测', 'core': False},
])
def test_assemble_rejects_invalid_or_copied_output(change):
    with pytest.raises(ValueError):
        generate([{**row(), **change}])


def test_global_core_limit_preserves_input_and_existing():
    original = [row(), {**row(), 'id': 'other'}, {**row(), 'id': 'unmapped', 'elements': []}]
    counts = {'due': 4}
    selected, suppressed = select_core(original, counts)
    assert [b['core'] for b in selected] == [True, False, True]
    assert suppressed == ['other']
    assert all(b['core'] for b in original)
    assert counts == {'due': 4}


def test_author_cache_separates_models_temperatures_and_prompts():
    key = author_cache_key('model-a', 0, [{'content': '手写输入', 'role': 'user'}])
    assert key == author_cache_key('model-a', 0, [{'role': 'user', 'content': '手写输入'}])
    assert key != author_cache_key('model-b', 0, [{'content': '手写输入', 'role': 'user'}])
    assert key != author_cache_key('model-a', 1, [{'content': '手写输入', 'role': 'user'}])
    assert key != author_cache_key('model-a', 0, [{'content': '另一输入', 'role': 'user'}])
