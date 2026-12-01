"""Opt-in source transport; resumable local drafts; publish only audited chapters."""
import argparse
import hashlib
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from yaojian.doctrine.audit import audit, claim_id_sets, parse_note
from yaojian.doctrine.author import assemble, author_cache_key, make_prompt, select_core
from yaojian.doctrine.units import chapter_number, extract_units
from yaojian.graph.llm import get_llm_client
from yaojian.graph.specs import load_claim_specs


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    temp.replace(path)


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--vault',required=True,type=Path)
    ap.add_argument('--notes',required=True,type=Path)
    ap.add_argument('--allow-external-source',action='store_true',help='explicit authorization to send excerpts to configured LLM')
    ap.add_argument('--workers',type=int,default=8)
    ap.add_argument('--batch-size',type=int,default=12)
    ap.add_argument('--chapter',type=int)
    a=ap.parse_args()
    if not a.allow_external_source:
        ap.error('source transport requires --allow-external-source; no API called')
    if a.workers < 1 or a.batch_size < 1:
        ap.error('--workers and --batch-size must be positive')
    if not a.vault.is_dir() or not a.notes.is_dir():
        ap.error('--vault and --notes must be existing directories')
    if not a.notes.resolve().is_relative_to(a.vault.resolve()):
        ap.error('--notes must stay inside --vault')
    note_paths = list(a.notes.glob('*.md'))
    if not note_paths:
        ap.error('--notes contains no Markdown notes')
    out=Path('data/doctrine_tags'); cache=Path('.cache/doctrine_author_v1')
    specs=load_claim_specs(); ids=claim_id_sets(specs)
    def compact(value):
        if isinstance(value,dict):
            result={k:value[k] for k in ('id','label','meaning') if k in value}
            children=[compact(v) for v in value.values() if isinstance(v,(list,dict))]
            result['children']=[v for v in children if v]
            return result if 'id' in result or result['children'] else None
        if isinstance(value,list): return [v for x in value if (v:=compact(x))]
    config={k:compact(v.model_dump()) for k,v in specs.items()}
    client=get_llm_client(); chapters=[]; existing=Counter()
    for path in sorted(out.glob('*.json')):
        data=json.loads(path.read_text(encoding='utf-8'))
        for b in data.get('blocks',[]):
            if b['core']:existing.update(set(b['elements']))
    for path in note_paths:
        text=path.read_text(encoding='utf-8'); title=parse_note(text)[0]['path'][0]
        number=chapter_number(title)
        if a.chapter and number!=a.chapter:continue
        if (out/(path.stem+'.json')).exists():continue
        source={'book':'韩世远《合同法学》（第二版）','chapter':title,
                'note_file':path.resolve().relative_to(a.vault.resolve()).as_posix()}
        units=extract_units(text)
        chapters.append({'path':path,'text':text,'source':source,'number':number,'units':units,'parts':{}})
    chapters.sort(key=lambda c:c['number'])
    def batch(chapter,start,units):
        messages=make_prompt(units,config)
        key=author_cache_key(client.settings.llm_model,client.settings.llm_temperature,messages)
        target=cache/(key+'.json')
        if target.exists():
            try:
                saved=json.loads(target.read_text(encoding='utf-8'))
                blocks=assemble(saved['raw'],units,chapter['source'],chapter['text'],ids)
                return chapter,start,blocks
            except (ValueError,TypeError,KeyError):
                # Tightened validation or a damaged cache must enter repair,
                # rather than publish stale output or permanently block resume.
                pass
        feedback = ''
        for attempt in range(3):
            raw=client.complete(messages)
            try:
                blocks=assemble(raw,units,chapter['source'],chapter['text'],ids)
                dump(target,{'raw':raw,'unit_ids':[u['id'] for u in units]})
                return chapter,start,blocks
            except (ValueError,TypeError,KeyError) as exc:
                feedback=str(exc)[:1600]
                messages += [{'role':'assistant','content':raw[:14000]},
                             {'role':'user','content':'请重写整批，修复以下校验错误，保留全部id：'+feedback}]
        if len(units) > 1:
            middle = len(units) // 2
            _, _, left = batch(chapter,start,units[:middle])
            _, _, right = batch(chapter,start+middle,units[middle:])
            blocks = left + right
            raw = json.dumps({'blocks':[{k:v for k,v in b.items() if k not in {'anchor','pages'}}
                                        for b in blocks]},ensure_ascii=False)
            dump(target,{'raw':raw,'unit_ids':[u['id'] for u in units]})
            return chapter,start,blocks
        raise ValueError(f"chapter {chapter['number']} batch {start}: validation failed: {feedback}")
    tasks={}; errors=[]
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        for chapter in chapters:
            for start in range(0,len(chapter['units']),a.batch_size):
                future=pool.submit(batch,chapter,start,chapter['units'][start:start+a.batch_size])
                tasks[future]=(chapter['number'],start)
        for done in as_completed(tasks):
            try:
                chapter,start,blocks=done.result();chapter['parts'][start]=blocks
                print(f"validated chapter={chapter['number']} batch={start} blocks={len(blocks)}",flush=True)
            except Exception as exc:
                number,start=tasks[done]
                error={'chapter':number,'start':start,'type':type(exc).__name__}
                if isinstance(exc,ValueError):error['validation']=str(exc)[:1600]
                errors.append(error)
                print(f'batch failed chapter={number} batch={start}: '+type(exc).__name__,flush=True)
    results=[]
    for chapter in chapters:
        count=sum(len(b) for b in chapter['parts'].values())
        if count!=len(chapter['units']):
            results.append({'chapter':chapter['number'],'status':'incomplete','validated':count,'expected':len(chapter['units'])})
            continue
        suggested=[b for i in sorted(chapter['parts']) for b in chapter['parts'][i]]
        blocks,suppressed=select_core(suggested,existing)
        data={'source':chapter['source'],'blocks':blocks,
              'review':{'status':'agent_generated_pending_human_review','model':client.settings.llm_model,
                        'temperature':client.settings.llm_temperature,
                        'note_sha256':hashlib.sha256(chapter['text'].encode()).hexdigest(),
                        'core_suppressed_by_global_limit':suppressed}}
        findings=audit(chapter['text'],data,ids)
        if any(f['level']=='error' for f in findings):
            results.append({'chapter':chapter['number'],'status':'audit_failed','findings':findings})
            continue
        target=out/(chapter['path'].stem+'.json')
        if target.exists():raise RuntimeError('refusing to overwrite existing tags')
        dump(target,data)
        for b in blocks:
            if b['core']:existing.update(set(b['elements']))
        results.append({'chapter':chapter['number'],'status':'written','file':str(target),'blocks':len(blocks),'findings':findings})
    report=Path('reports')/(datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_doctrine_author.json')
    dump(report,{'chapters':results,'batch_errors':errors,'existing_core_counts':dict(existing)})
    print('report: '+str(report),flush=True)
    return int(bool(errors) or any(c['status']!='written' for c in results))


if __name__=='__main__':raise SystemExit(main())
