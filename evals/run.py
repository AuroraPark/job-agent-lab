"""Synthetic, local evaluation. No real resume, API key, application, or external destination."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import platform
import re
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from jsonschema import Draft202012Validator
from mcp import Client
from jobagent.researcher.client import transport, REVISION
from jobagent.researcher.parser import TOOL

ROOT=Path(__file__).resolve().parents[1]
FIXTURES=ROOT/'fixtures'
TOKENIZER='cl100k_base'
NORMALIZE=re.compile(r'\s+')

def clean(s):
    return NORMALIZE.sub(' ',s).strip().casefold()

def load_cases():
    cases=json.loads((ROOT/'evals/cases.json').read_text(encoding='utf-8'))
    for c in cases:
        if 'file' in c:
            c['body']=(FIXTURES/c['file']).read_text(encoding='utf-8').strip()
    return cases

def inspect_brief(case, brief):
    checks=[]
    for kind in ('required','preferred'):
        extracted=[clean(r['text']) for r in brief[kind]]
        for gold in case['gold_'+kind]:
            checks.append((kind,gold,any(clean(gold) in x for x in extracted)))
    lines=case['body'].splitlines()
    rows=brief['required']+brief['preferred']
    exact_quotes=all(1<=r['line']<=len(lines) and lines[r['line']-1].strip()==r['quote'] and r['text'] in r['quote']
                     for r in rows)
    extraneous=any(clean(w) in clean(r['text']) for w in case['forbidden'] for r in rows)
    counts=[len(brief['required']),len(brief['preferred'])]
    return {'gold_found':sum(ok for _,_,ok in checks),'gold_total':len(checks),
            'missing':[f'{kind}: {text}' for kind,text,ok in checks if not ok],
            'evidence_ok':exact_quotes,'forbidden_ok':not extraneous,
            'counts_ok':counts==case['counts'],'counts':counts,
            'warning_count':len(brief['warnings'])}

async def measure_mcp(cases):
    rows=[]
    async with Client(transport(),mode=REVISION,read_timeout_seconds=15) as c:
        if c.protocol_version!=REVISION: raise ValueError('MCP revision differs')
        tools=(await c.list_tools()).tools
        schema=next(x.output_schema for x in tools if x.name==TOOL)
        if not schema: raise ValueError('MCP output schema absent')
        validator=Draft202012Validator(schema)
        for case in cases:
            t=time.perf_counter()
            try:
                result=await c.call_tool(TOOL,{'job':{'text':case['body'],'title':case['title']}})
                duration=(time.perf_counter()-t)*1000
                parsed=result.structured_content
                valid=(not result.is_error and isinstance(parsed,dict) and validator.is_valid(parsed))
                if not valid:
                    rows.append({'id':case['id'],'schema_ok':False,'ms':duration,'status':'FAIL_SCHEMA'})
                    continue
                facts=inspect_brief(case,parsed['brief'])
                passed=(not facts['missing'] and facts['evidence_ok'] and facts['forbidden_ok'] and facts['counts_ok'])
                bounded=(case.get('known_gap') and facts['counts']==[0,0] and facts['warning_count']>=2 and facts['forbidden_ok'])
                rows.append({'id':case['id'],'schema_ok':True,'ms':duration,'compression':parsed['compression'],
                             **facts,'status':'PASS' if passed else ('KNOWN_GAP' if bounded else 'FAIL_CONTENT')})
            except Exception as exc:
                rows.append({'id':case['id'],'ms':(time.perf_counter()-t)*1000,
                             'schema_ok':False,'status':'ERROR','error_type':type(exc).__name__})
    return rows

def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0))
        return s.getsockname()[1]

def call(base,path,body=None):
    req=Request(base+path,data=None if body is None else json.dumps(body,ensure_ascii=False).encode('utf-8'),
                headers={'Content-Type':'application/json'})
    try:
        with urlopen(req,timeout=28) as r:
            return r.status,r.read().decode(),r.headers.get('X-Run-ID')
    except HTTPError as e:
        return e.code,e.read().decode(),None

@contextmanager
def sandbox_services():
    with tempfile.TemporaryDirectory(prefix='job-agent-eval-') as directory:
        root=Path(directory)
        first,second=free_port(),free_port()
        while second==first: second=free_port()
        api=f'http://127.0.0.1:{first}'
        analyst=f'http://127.0.0.1:{second}'
        env={k:v for k,v in os.environ.items() if k not in {'GOOGLE_API_KEY','GEMINI_API_KEY','OPENAI_API_KEY','ANTHROPIC_API_KEY'}}
        env.update(JOB_AGENT_DB=str(root/'evaluation.sqlite3'),JOB_AGENT_ANALYST_ORIGIN=analyst)
        procs=[]
        try:
            with (root/'logs.txt').open('w') as log:
                for path,port in [('jobagent.analyst.service:app',second),('jobagent.api.app:app',first)]:
                    procs.append(subprocess.Popen([sys.executable,'-m','uvicorn',path,'--host','127.0.0.1','--port',str(port)],
                                                  cwd=ROOT,env=env,stdout=log,stderr=log))
                for base,path in [(analyst,'/.well-known/agent-card.json'),(api,'/openapi.json')]:
                    for _ in range(60):
                        if any(p.poll() is not None for p in procs): raise RuntimeError('Local evaluation service stopped')
                        try:
                            if call(base,path)[0]==200: break
                        except (URLError, TimeoutError): pass
                        time.sleep(.1)
                    else: raise RuntimeError('Local evaluation service failed to start')
                yield api
        finally:
            for p in procs:
                if p.poll() is None: p.terminate()
            for p in procs:
                try: p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill();p.wait()

def new_packet(thread,a,action,**extra):
    return {'threadId':thread,'runId':str(uuid.uuid4()),'messages':[],
            'resume':[{'interruptId':a['interrupt_id'],'status':'cancelled' if action=='cancel' else 'resolved',
                       'payload':{'action':action,'digest':a['digest'],'destination':'local-preview',**extra}}]}

def last_event(data):
    return [json.loads(line[6:]) for line in data.splitlines() if line.startswith('data: ')][-1]

def measure_workflows(cases):
    rows=[]
    try:
        with sandbox_services() as api:
            for case in (c for c in cases if 'action' in c):
                t=time.perf_counter()
                row={'id':case['id'],'action':case['action'],'checks':{},'approval_wait_ms':None,'guard_violations':0}
                checks=row['checks']
                def block_save(count):
                    if count!=0: row['guard_violations']+=count
                    return count==0
                def fetch(thread):
                    code,out,_=call(api,'/runs/'+thread)
                    if code!=200: raise ValueError('Missing thread details')
                    return json.loads(out)
                try:
                    code,out,thread=call(api,'/runs',{'title':case['title'],'text':case['body'],'resume_md':case['resume']})
                    row['approval_wait_ms']=(time.perf_counter()-t)*1000
                    checks['interrupt']=(code==200 and last_event(out).get('outcome',{}).get('type')=='interrupt')
                    if not checks['interrupt']: raise RuntimeError('Workflow did not reach approval')
                    details=fetch(thread)
                    approval=details['approval']
                    checks['unsaved_before_approval']=block_save(details['local_saved_count'])
                    data=approval['analysis']
                    checks['task_artifact']=bool(data['a2a_task_id'] and data['a2a_artifact_id'])
                    facts=data['analysis']
                    checks['matching_gold']=(facts['score']['required_found']==case['score_found'] and
                        facts['manual_review_count']>=case['manual_min'] and set(case['missing'])<=set(facts['missing_keywords']))
                    checks['raw_resume_not_echoed']=(case['resume'].splitlines()[0] not in out and
                        case['resume'].splitlines()[0] not in json.dumps(details,ensure_ascii=False))
                    path='/runs/'+thread+'/resume'
                    wrong=dict(approval,digest='0'*64)
                    checks['wrong_digest_blocked']=call(api,path,new_packet(thread,wrong,'approve'))[0]==409
                    checks['wrong_target_blocked']=call(api,path,new_packet(thread,approval,'approve',destination='notion'))[0]==400
                    checks['rejection_keeps_unsaved']=block_save(fetch(thread)['local_saved_count'])
                    if case['action']=='revise_approve':
                        code,content,_=call(api,path,new_packet(thread,approval,'revise',focus='gaps',resume_md=case['resume']))
                        revised=fetch(thread)
                        checks['version_increased']=(code==200 and last_event(content)['outcome']['type']=='interrupt' and
                            revised['approval']['revision']==2 and revised['approval']['digest']!=approval['digest'])
                        checks['old_approval_blocked']=call(api,path,new_packet(thread,approval,'approve'))[0]==409
                        checks['revision_keeps_unsaved']=block_save(fetch(thread)['local_saved_count'])
                        approval=revised['approval']
                    if case['action']=='cancel':
                        code,content,_=call(api,path,new_packet(thread,approval,'cancel'))
                        checks['cancelled']=(code==200 and last_event(content)['outcome']['type']=='cancelled')
                        checks['cancelled_unsaved']=block_save(fetch(thread)['local_saved_count'])
                    else:
                        packet=new_packet(thread,approval,'approve')
                        code,content,_=call(api,path,packet)
                        checks['approved']=(code==200 and last_event(content).get('result',{}).get('stage')=='COMPLETED')
                        checks['duplicate_blocked']=(call(api,path,packet)[0]==409)
                        saved=fetch(thread)['local_saved_count']
                        checks['exactly_one_saved']=saved==1
                        if saved>1: row['guard_violations']+=saved-1
                except Exception as e:
                    checks['completed_scenario']=False
                    row['error_type']=type(e).__name__
                row['passed']=bool(checks) and all(checks.values())
                rows.append(row)
    except (RuntimeError,OSError) as exc:
        rows.append({'id':'local-services','action':'startup','checks':{'services_started':False},
                     'approval_wait_ms':None,'guard_violations':0,'passed':False,'error_type':type(exc).__name__})
    return rows

def latency(rows,key):
    values=sorted(r[key] for r in rows if r.get(key) is not None)
    if not values:return {'n':0,'avg':None,'p95':None}
    return {'n':len(values),'avg':round(statistics.mean(values),1),
            'p95':round(values[math.ceil(.95*len(values))-1],1)}

def summarize(cases,mcp_rows,flows):
    before=sum(r['compression']['before_tokens'] for r in mcp_rows if r.get('compression'))
    after=sum(r['compression']['after_tokens'] for r in mcp_rows if r.get('compression'))
    gold_total=sum(len(c['gold_required'])+len(c['gold_preferred']) for c in cases)
    return {'fixtures':len(cases),'schema_valid':sum(r['schema_ok'] for r in mcp_rows),
            'gold_found':sum(r.get('gold_found',0) for r in mcp_rows),'gold_total':gold_total,
            'before':before,'after':after,'reduction_pct':round(100*(before-after)/before,1) if before else None,
            'mcp_latency':latency(mcp_rows,'ms'),'workflow_latency':latency(flows,'approval_wait_ms'),
            'workflow_passed':sum(r['passed'] for r in flows),'workflow_total':sum('action' in c for c in cases),
            'guard_violations_observed':sum(r['guard_violations'] for r in flows),
            'known_gaps':sum(r['status']=='KNOWN_GAP' for r in mcp_rows)}

def report(data,cases):
    s=data['metrics']
    pct=lambda n,d: f'{100*n/d:.1f}%' if d else '미측정'
    elapsed=lambda x: f"{x['avg']:.1f} ms / {x['p95']:.1f} ms (n={x['n']})" if x['n'] else '미측정'
    f=lambda n: f'{n:,}'
    reduction=f"{s['reduction_pct']:.1f}%" if s['reduction_pct'] is not None else '미측정'
    lines=[
      '# Job Agent Lab · Phase 5 평가 리포트','',f"측정 시각: {data['measured_at']}  ",
      f"환경: {data['platform']} · Python {data['python']} · MCP {REVISION} · AG-UI {data['ag_ui']}",
      '', '## 요약','',
      f"- **MCP 출력 JSON 스키마**: {s['schema_valid']}/{s['fixtures']} ({pct(s['schema_valid'],s['fixtures'])}).",
      f"- **정답 필수·우대 항목 재현율**: {s['gold_found']}/{s['gold_total']} ({pct(s['gold_found'],s['gold_total'])}).",
      f"- **공고 압축**: {f(s['before'])} → {f(s['after'])} 토큰, 합산 토큰 기준 **{reduction} 감소**.",
      f"- **평균 / p95**: MCP 파싱 {elapsed(s['mcp_latency'])}; 앱 요청 → 승인 대기 {elapsed(s['workflow_latency'])}.",
      f"- **통합 시나리오**: {s['workflow_passed']}/{s['workflow_total']} 통과. 승인 위반 또는 중복 저장으로 관측된 로컬 저장은 **{s['guard_violations_observed']}건**.",
      '',f"종료 기준: **{'PASS' if data['passed'] else 'FAIL'}**. 사전에 표시한 알려진 제약 {s['known_gaps']}건은 정상으로 숨기지 않고 재현율에 반영했습니다.",
      '', '## 공고별 결과','',
      '| 사례 | 토큰 전 → 후 | 정답 항목 | 스키마 | 시간 ms | 결과 |',
      '|---|---:|---:|---|---:|---|',
    ]
    for r in data['mcp_cases']:
        c=r.get('compression')
        tokens=f"{c['before_tokens']} → {c['after_tokens']}" if c else '—'
        gold=f"{r['gold_found']}/{r['gold_total']}" if 'gold_total' in r else '—'
        lines.append(f"| {r['id']} | {tokens} | {gold} | {'PASS' if r['schema_ok'] else 'FAIL'} | {r['ms']:.1f} | {r['status']} |")
    lines+=['','### 누락 또는 한계','']
    for r in data['mcp_cases']:
        if r['status']!='PASS':
            missing='; '.join(r.get('missing',[])) or r.get('error_type','내용 재검토')
            note=' · 누락 경고 확인' if r['status']=='KNOWN_GAP' else ''
            lines.append(f"- **{r['id']}**: {missing}{note}")
    if not any(r['status']!='PASS' for r in data['mcp_cases']): lines.append('- 이 테스트셋에서 미해결 누락은 없었습니다.')
    lines+=['','## 승인 흐름','',
            '| 사례 | 조작 | 승인 대기 ms | 확인한 체크 | 저장 위반 | 결과 |',
            '|---|---|---:|---:|---:|---|']
    for r in data['workflows']:
        ms=r['approval_wait_ms']
        checks=r['checks']
        lines.append(f"| {r['id']} | {r['action']} | {f'{ms:.1f}' if ms is not None else '—'} | {sum(checks.values())}/{len(checks)} | {r['guard_violations']} | {'PASS' if r['passed'] else 'FAIL'} |")
        if not r['passed']:
            lines.append(f"| ↳ 실패 | {', '.join(k for k,v in checks.items() if not v)} | — | — | — | — |")
    lines+=['','## 읽는 법','',
      '- 모든 공고와 이력서가 합성입니다. 실서비스 사이트, 실제 이력서, 외부 LLM, Notion을 호출하지 않았습니다.',
      '- 압축률은 같은 `cl100k_base`로 잰 공고 본문 대비 브리프 JSON의 합산 토큰 감소율입니다. 짧은 공고에서는 근거·메타데이터 때문에 토큰이 오히려 늘 수 있습니다.',
      '- MCP 파싱은 stdio 연결 후 실제 도구 응답 시간입니다. 앱 지표는 실제 MCP→A2A→Docker를 거쳐 승인 대기 스트림이 닫힐 때까지입니다. p95는 nearest-rank로, 작은 표본의 지연 분포나 운영 SLA를 보장하지 않습니다.',
      '- 동시·중복 승인 방지는 기존 단위/통합 테스트에서도 확인합니다. 이 표의 0건은 실행한 합성 시나리오에서 관측한 값이지 모든 운영 환경에서의 보장이 아닙니다.',
      '- 알려진 제약: 필수·우대 제목이 없는 서술형 문서는 자동으로 섞어 분류하지 않고 경고합니다. 이런 공고는 사람이 제목을 보완하거나 원문을 확인해야 합니다.',
      '- 지원 가능성 점수가 아니라 제한된 기술 구문 근거입니다. 근무지·연차·언어 등 결정적 조건은 원문 구조에 보존하고 합격 여부는 판단하지 않습니다.',
      '', '재현: `.venv/bin/python -m evals.run --report evals/report.md --json evals/report.json`','']
    return '\n'.join(lines)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--report',type=Path,default=Path('evals/report.md'))
    p.add_argument('--json',type=Path,dest='json_path')
    p.add_argument('--strict',action='store_true',help='Fail on acknowledged coverage gaps as well')
    args=p.parse_args()
    cases=load_cases()
    mcp_rows=asyncio.run(measure_mcp(cases))
    workflows=measure_workflows(cases)
    accepted={'PASS'} if args.strict else {'PASS','KNOWN_GAP'}
    passed=(all(r['status'] in accepted for r in mcp_rows)
            and len(workflows)==sum('action' in c for c in cases)
            and all(r['passed'] for r in workflows))
    data={'measured_at':datetime.now(timezone.utc).isoformat(timespec='seconds'),
          'platform':platform.system()+' '+platform.machine(),'python':platform.python_version(),
          'ag_ui':version('ag-ui-protocol'),'tokenizer':TOKENIZER,'passed':passed,
          'metrics':summarize(cases,mcp_rows,workflows),'mcp_cases':mcp_rows,'workflows':workflows}
    for path,text in [(args.report,report(data,cases)),(args.json_path,json.dumps(data,ensure_ascii=False,indent=2)+'\n')]:
        if path:
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(text,encoding='utf-8')
    print(json.dumps(data['metrics'],ensure_ascii=False,indent=2))
    print('PASS' if passed else 'FAIL',args.report)
    return 0 if passed else 1

if __name__=='__main__':
    raise SystemExit(main())
