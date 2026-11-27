import copy
import pytest
from yaojian.doctrine.audit import audit, extract_pages, longest_common_substring, claim_id_sets

NOTE = '''# 合同
## 规则
手写测试正文甲乙丙丁戊己庚辛壬癸子丑 [[书|第10—12页]] 第577条
> [!note]- 提醒
> 提示框测试内容 [[书|第13页]]

> [!question]- 检验
> 问题
> [!success]- 答案
> 自测答案测试 [[书|第14页]]
## 复习整理
不计覆盖
## 来源与核验
不计覆盖
'''


def block(**changes):
    b = dict(id='b', anchor='合同 > … > 规则 > 第1段', pages=[10,12], role='定义',
             concepts=['测试'], articles=[577], elements=['e'], claims=['c'], card='原创摘要',
             relations=[], source_type='教材', stance='通说', core=False)
    b.update(changes)
    return b


def findings(blocks, note=NOTE):
    return audit(note, {'source':dict(book='测试书',chapter='测试章',note_file='test.md'),
                        'blocks':blocks}, {'c':{'e'}, 'd':{'f'}})


@pytest.mark.parametrize('change,code', [
    ({'core':1},'structure'), ({'pages':['10']},'structure'), ({'role':'非法'},'enum'),
    ({'card':'字'*81},'card_length'), ({'claims':['x']},'unknown_claim'),
    ({'elements':['x']},'unknown_element'), ({'claims':[]},'missing_claim'),
    ({'claims':['d']},'element_claim'), ({'anchor':'规则 > 第99段'},'anchor'),
    ({'anchor':'错标题 > 规则 > 第1段'},'anchor'), ({'pages':[99]},'pages'),
    ({'card':'甲乙丙丁戊己庚辛壬癸子丑'},'copy'),
])
def test_errors(change, code):
    assert any(f['code']==code and f['level']=='error' for f in findings([block(**change)]))


@pytest.mark.parametrize('change,code', [
    ({'basis':'字'*31},'basis_length'), ({'from':'y'},'relation_self'),
    ({'type':'坏'},'relation_type'), ({'basis':None},'relation_structure'),
])
def test_relations(change, code):
    r=dict(from_='x')
    r={'from':'x','to':'y','type':'依据','basis':'测试'}; r.update(change)
    assert code in {f['code'] for f in findings([block(relations=[r])])}


def test_duplicate_and_limits():
    r={'from':'x','to':'y','type':'依据','basis':'测试'}
    assert 'relation_duplicate' in {f['code'] for f in findings([block(relations=[r,r])])}
    codes={f['code'] for f in findings([block(core=True)]*6)}
    assert {'duplicate_id','core_limit'} <= codes


def test_callout_and_self_test():
    fs=findings([block(anchor='规则 > 提醒 > 第1段',pages=[13]),
                 block(id='q',role='自测',anchor='检验 > 第1段',pages=[14])])
    assert not [f for f in fs if f['level']=='error']
    assert 'self_test_count' not in {f['code'] for f in fs}


def test_pages_copy_warnings_and_coverage():
    assert extract_pages('[[书|第1-3页]] [[书|第5–6页]] [[书|第8页]]')=={1,2,3,5,6,8}
    assert longest_common_substring('甲乙丙','丁甲乙戊')==2
    fs=findings([block(pages=[999],pages_inferred=True,source_type='编者',elements=[],
                      core=True,articles=[999],card='甲乙丙丁戊己庚辛壬癸子丑')])
    assert not [f for f in fs if f['level']=='error']
    assert {'copy','core_without_element','article_absent','nontextbook_pages'} <= {f['code'] for f in fs}
    assert 'uncovered' in {f['code'] for f in findings([])}
    assert 'pages' in {f['code'] for f in findings([block(anchor='规则 > 提醒 > 第1段', pages=[10])])}


def test_missing_and_malformed():
    for value in (None,{}, {'source':{},'blocks':[None,{}]}):
        assert any(f['code']=='structure' for f in audit('',value,{}))
    b=block(); del b['card']
    assert 'structure' in {f['code'] for f in findings([b])}


def test_recursive_ids():
    class Spec:
        id='c'
        def model_dump(self): return {'id':'c','x':[{'id':'e','nested':{'id':'f'}}]}
    assert claim_id_sets({'c':Spec()})=={'c':{'e','f'}}
