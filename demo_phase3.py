"""Synthetic end-to-end MCP→A2A→Docker→AG-UI approval against local services."""
import json
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE='http://127.0.0.1:19302'
FIXTURES=Path(__file__).resolve().parent/'fixtures'
resume=(FIXTURES/'synthetic_resume.md').read_text(encoding='utf-8')
job={'text':(FIXTURES/'synthetic.txt').read_text(encoding='utf-8'),
     'title':'합성 웹 개발자','company':'테스트 스튜디오','resume_md':resume}

def http(path,body=None):
    data=None if body is None else json.dumps(body,ensure_ascii=False).encode()
    req=Request(BASE+path,data=data,headers={'content-type':'application/json'})
    try:
        with urlopen(req,timeout=30) as r:
            raw=r.read().decode()
            return r.status,raw,r.headers.get('X-Run-ID')
    except HTTPError as e:
        return e.code,e.read().decode(),None

def events(raw): return [json.loads(line[6:]) for line in raw.splitlines() if line.startswith('data: ')]
def detail(key): return json.loads(http('/runs/'+key)[1])
def payload(thread,a,action,**extra):
    return {'threadId':thread,'runId':str(uuid.uuid4()),'messages':[],
            'resume':[{'interruptId':a['interrupt_id'],'status':'cancelled' if action=='cancel' else 'resolved',
                       'payload':{'action':action,'digest':a['digest'],'destination':'local-preview',**extra}}]}
def send(key,packet): return http('/runs/'+key+'/resume',packet)
def start():
    code,raw,key=http('/runs',job)
    assert code==200 and events(raw)[-1]['outcome']['type']=='interrupt',raw
    d=detail(key)
    assert d['stage']=='INPUT_REQUIRED' and d['local_saved_count']==0
    assert d['approval']['analysis']['a2a_task_id'] and d['approval']['analysis']['a2a_artifact_id']
    assert '가상의 예약 화면을 만들었습니다' not in raw and '가상의 예약 화면을 만들었습니다' not in json.dumps(d,ensure_ascii=False)
    return key,d['approval']

def main():
    key,a=start()
    out=a['payload']
    assert out['score']==66.7 and out['required_found']==2 and out['required_total']==3
    print('MCP → A2A 1.0 → Docker: 필수 요건 기술 근거 2/3, 66.7%')
    assert send(key,payload(key,{**a,'digest':'0'*64},'approve'))[0]==409
    assert detail(key)['local_saved_count']==0
    revised=send(key,payload(key,a,'revise',focus='gaps',resume_md=resume))
    assert revised[0]==200 and events(revised[1])[-1]['outcome']['type']=='interrupt',revised
    d=detail(key)
    b=d['approval']
    assert b['revision']==2 and b['digest']!=a['digest'] and d['local_saved_count']==0
    assert send(key,payload(key,a,'approve'))[0]==409
    submitted=payload(key,b,'approve')
    result=send(key,submitted)
    assert result[0]==200 and events(result[1])[-1]['result']['stage']=='COMPLETED'
    assert send(key,submitted)[0]==409 and detail(key)['local_saved_count']==1
    print('수정 → 새 승인 요청 / 이전 승인 거부 / 재전송에도 로컬 저장 1건')
    key2,a2=start()
    result2=send(key2,payload(key2,a2,'cancel'))
    assert events(result2[1])[-1]['outcome']['type']=='cancelled'
    assert detail(key2)['local_saved_count']==0
    print('중단 → 로컬 저장 0건 · 외부 저장 도구 없음')
if __name__=='__main__': main()
