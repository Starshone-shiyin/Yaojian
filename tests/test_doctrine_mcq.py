import json
from types import SimpleNamespace
import pytest
from yaojian.eval import doctrine_mcq as mcq


def question(qid='q',kind='multiple_choice',gold=None):
    return dict(id=qid,type=kind,stem='甲概念与乙概念',options=[{'id':x,'text':x} for x in 'ABCD'],
                answer={'source':{'selected_option_ids':gold or ['A','B']}},review={'issues':[]})


def tags():
    return {'source':{'book':'手写测试书'}, 'blocks':[
        dict(id=f'b{i:02}',concepts=['甲概念'] if i%2 else ['甲概念','乙概念'],
             core=i<10,role='定义',card=f'摘要{i}',pages=[i+1],stance='教材观点') for i in range(12)]}


def test_selection():
    data=tags(); data['blocks'].append(dict(id='all',concepts=['未命中'],core=True,role='定义',card='全章',pages=[],stance='通说'))
    assert mcq.select_cards(question(),data['blocks'],'A')==[]
    b=mcq.select_cards(question(),data['blocks'],'B')
    assert [x['id'] for x in b]==['b00','b02','b04','b06','b08','b01','b03','b05']
    c=mcq.select_cards(question(),data['blocks'],'C')
    assert 'all' in {x['id'] for x in c}
    assert len(c)==len({x['id'] for x in c})
    data['blocks'][0]['role']='自测'
    assert data['blocks'][0] in mcq.select_cards(question(),data['blocks'],'B')


@pytest.mark.parametrize('answer,exact,partial',[(None,0,0),(['A'],0,.5),(['B','A'],1,1),(['A','C'],0,0)])
def test_scoring(answer,exact,partial):
    assert mcq.score_answer(answer,['A','B'])==dict(exact=exact,partial=partial)


@pytest.mark.parametrize('raw',['bad','[]','{}','{"answer":["E"],"reason":"x"}',
                                '{"answer":["A","A"],"reason":"x"}',
                                '{"answer":[],"reason":"x"}'])
def test_invalid(raw):
    with pytest.raises((ValueError,TypeError)):
        mcq.parse_answer(raw,set('ABCD'))


def test_messages_cache_isolation_and_no_gold():
    q=question(); data=tags()
    messages=[mcq.make_messages(q,data['blocks'][:1],data['source'],'B',i) for i in range(1,4)]
    assert len({json.dumps(x) for x in messages})==3
    payload=json.loads(messages[0][1]['content'])
    assert 'answer' not in payload
    assert set(payload['cards'][0])=={'card','source'}
    assert set(payload['cards'][0]['source'])=={'book','pages','stance'}
    assert 'cards' not in json.loads(mcq.make_messages(q,[],data['source'],'A',1)[1]['content'])


def test_evaluate_monkeypatch(monkeypatch):
    from yaojian.graph.llm import LLMClient
    def complete(self,messages):
        header=messages[0]['content']
        if '条件A' in header: return 'bad'
        if '条件B' in header: return json.dumps(dict(answer=['A'],reason='手写理由'))
        return json.dumps(dict(answer=['B','A'],reason='手写理由'))
    monkeypatch.setattr(LLMClient,'complete',complete)
    report=mcq.evaluate([question()],tags(),LLMClient(settings=SimpleNamespace(), client=object()))
    assert report['summary']['A']['mean']==0
    assert report['summary']['B']['multiple_choice_partial']==.5
    assert report['summary']['C']['mean']==1
    assert report['review']['C_right_A_wrong']==['q']
    assert report['sample_review']['C_right_A_wrong']==[
        {'id':'q','sample':i} for i in range(1,4)]
    assert all(x['error']=='parse' for x in report['questions'][0]['conditions']['A']['samples'])
    assert 'q' in mcq.render_markdown(report)
    assert mcq.majority_answer([{'answer':['A']},{'answer':['B']},{'answer':None}]) is None


def test_filter_and_reports(tmp_path,monkeypatch):
    path=tmp_path/'law-21c-001/contract-ch09'; path.mkdir(parents=True)
    bad=question('bad'); bad['review']['issues']=['待审']
    empty=question('empty'); empty['answer']['source']['selected_option_ids']=[]
    qs=[question(),bad,empty,question('term','term')]
    (path/'questions.jsonl').write_text('\n'.join(json.dumps(q) for q in qs),encoding='utf-8')
    kept,excluded=mcq.load_questions(tmp_path)
    assert [q['id'] for q in kept]==['q']
    assert excluded==['bad','empty']
    tf=tmp_path/'tags.json'; tf.write_text(json.dumps(tags()),encoding='utf-8')
    class Fake:
        settings=SimpleNamespace(llm_model='offline',llm_temperature=0)
        def complete(self,messages): return '{"answer":["A","B"],"reason":"测试"}'
    monkeypatch.setenv('QA_BANK_DIR',str(tmp_path))
    monkeypatch.setattr(mcq,'get_llm_client',lambda:Fake())
    out=mcq.run_doctrine_mcq(tf,tmp_path/'reports')
    assert out.exists() and out.with_suffix('.md').exists()
    assert json.loads(out.read_text(encoding='utf-8'))['model']=='offline'
    monkeypatch.delenv('QA_BANK_DIR')
    with pytest.raises(ValueError,match='QA_BANK_DIR'): mcq.run_doctrine_mcq(tf)


def test_repetition_statistics_and_regression_list(monkeypatch):
    class Fake:
        def complete(self,messages):
            header=messages[0]['content']
            # A: 1,1,0; B: 0,0,0; C: 1,0,0.
            a='条件A' in header and '序号3' not in header
            c='条件C' in header and '序号1' in header
            return json.dumps(dict(answer=['A','B'] if a or c else ['D'],reason='测试'))
    report=mcq.evaluate([question()],tags(),Fake())
    assert report['summary']['A']['sample_accuracies']==[1,1,0]
    assert report['summary']['A']['mean']==pytest.approx(2/3)
    assert report['summary']['A']['min']==0
    assert report['summary']['A']['max']==1
    assert report['summary']['A']['majority_accuracy']==1
    assert report['review']['A_right_B_or_C_wrong']==['q']
    assert report['summary']['B']['errors']==0

@pytest.mark.parametrize('suffix',['.json','.jsonl'])
def test_external_questions_with_ic(tmp_path,suffix):
    ic=question('ic','indeterminate_choice')
    bad=question('bad'); bad['review']['issues']=['隔离']
    path=tmp_path/('bank'+suffix)
    rows=[ic,bad]
    path.write_text(json.dumps({'questions':rows}) if suffix=='.json' else '\n'.join(json.dumps(q) for q in rows),encoding='utf-8')
    kept,excluded=mcq.load_questions(tmp_path,path)
    assert kept==[ic] and excluded==['bad']
    class Fake:
        def complete(self,messages):return '{"answer":["A"],"reason":"test"}'
    r=mcq.evaluate(kept,tags(),Fake())
    assert r['summary']['A']['indeterminate_choice_partial']==.5
    assert r['summary']['A']['multiple_choice_partial'] is None
    assert r['summary']['A']['mean']==0


def test_duplicate_external_ids(tmp_path):
    path=tmp_path/'bank.json'
    path.write_text(json.dumps([question(),question()]),encoding='utf-8')
    with pytest.raises(ValueError,match='duplicate'): mcq.load_questions(tmp_path,path)


def test_explicit_file_without_environment(tmp_path,monkeypatch):
    path=tmp_path/'bank.json'; path.write_text(json.dumps([question('ic','indeterminate_choice')]),encoding='utf-8')
    tf=tmp_path/'tags.json'; tf.write_text(json.dumps(tags()),encoding='utf-8')
    class Fake:
        settings=SimpleNamespace(llm_model='offline',llm_temperature=0)
        def complete(self,messages): return '{"answer":["A","B"],"reason":"test"}'
    monkeypatch.delenv('QA_BANK_DIR',raising=False)
    monkeypatch.setattr(mcq,'get_llm_client',lambda:Fake())
    out=mcq.run_doctrine_mcq(tf,tmp_path/'reports',questions_file=path)
    r=json.loads(out.read_text(encoding='utf-8'))
    assert r['question_types']=={'indeterminate_choice':1}
    assert r['summary']['A']['mean']==1
