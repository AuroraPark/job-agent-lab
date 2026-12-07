import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Literal
from ag_ui.core import (Interrupt, RunAgentInput, RunFinishedCancelledOutcome, RunFinishedEvent,
                        RunFinishedInterruptOutcome, RunFinishedSuccessOutcome, RunStartedEvent,
                        StateSnapshotEvent)
from pydantic import BaseModel, ConfigDict, Field
from jobagent.analyst.analysis import Analysis
from .state import Stage, dump, now_ms

DESTINATION='local-preview'
TTL_SECONDS=3600

class Decision(BaseModel):
    model_config=ConfigDict(extra='forbid')
    action: Literal['approve','revise','cancel']
    digest: str=Field(pattern=r'^[0-9a-f]{64}$')
    destination: Literal['local-preview']
    focus: Literal['balanced','gaps','interview'] | None=None
    resume_md: str | None=Field(default=None,min_length=1,max_length=20_000,repr=False)

class Conflict(ValueError): pass

def preview(title,analysis):
    return {'destination':DESTINATION,'title':title,'metric':analysis.metric,
            'score':analysis.score.score_pct,'required_total':analysis.score.required_total,
            'required_found':analysis.score.required_found,'focus':analysis.focus,
            'missing_keywords':analysis.missing_keywords,'interview_questions':analysis.interview_questions}

def create_approval(journal,thread_id,run_id,title,result: Analysis,a2a_task_id,a2a_artifact_id):
    t=now_ms()
    with journal._conn() as c:
        c.execute('BEGIN IMMEDIATE')
        current=c.execute('SELECT stage FROM runs WHERE id=?',(thread_id,)).fetchone()
        active=c.execute('SELECT run_id FROM analysis_cycles WHERE thread_id=?',(thread_id,)).fetchone()
        if not current or current['stage']!=Stage.ANALYZING or (active and active['run_id']!=run_id):
            raise Conflict('another analysis run is active')
        version=c.execute('SELECT COALESCE(MAX(revision),0)+1 FROM approvals WHERE thread_id=?',(thread_id,)).fetchone()[0]
        interrupt_id=str(uuid.uuid4())
        expires=int(time.time())+TTL_SECONDS
        payload={**preview(title,result),'revision':version}
        digest=hashlib.sha256(dump(payload).encode()).hexdigest()
        summary={'analysis':result.model_dump(mode='json'),'a2a_task_id':a2a_task_id,'a2a_artifact_id':a2a_artifact_id}
        c.execute('INSERT INTO approvals VALUES (?,?,?,?,?,?,?,?,NULL)',
                  (interrupt_id,thread_id,version,run_id,expires,digest,dump(payload),dump(summary)))
        c.execute('UPDATE runs SET stage=? WHERE id=?',(Stage.INPUT_REQUIRED,thread_id))
        meta={'revision':version,'digest':digest,'destination':DESTINATION,'preview':payload}
        i=Interrupt(id=interrupt_id,reason='approval',message='저장 대상과 결과를 확인해 주세요.',
                    metadata=meta,expires_at=datetime.fromtimestamp(expires,timezone.utc).isoformat(),
                    response_schema={'type':'object','required':['action','digest','destination'],
                        'properties':{'action':{'enum':['approve','revise','cancel']},
                        'digest':{'const':digest},'destination':{'const':DESTINATION},
                        'focus':{'enum':['balanced','gaps','interview']},
                        'resume_md':{'type':'string','minLength':1,'maxLength':20000}}})
        journal._emit(c,thread_id,StateSnapshotEvent(snapshot={'stage':Stage.INPUT_REQUIRED,'approval':meta|{'interrupt_id':interrupt_id}},timestamp=t))
        journal._emit(c,thread_id,RunFinishedEvent(thread_id=thread_id,run_id=run_id,
                    outcome=RunFinishedInterruptOutcome(interrupts=[i]),timestamp=t))
    return interrupt_id

def apply_decision(journal,thread_id,protocol: RunAgentInput,decision: Decision):
    item=protocol.resume[0]
    t=now_ms()
    with journal._conn() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT * FROM approvals WHERE interrupt_id=? AND thread_id=?',(item.interrupt_id,thread_id)).fetchone()
        run=c.execute('SELECT stage,result FROM runs WHERE id=?',(thread_id,)).fetchone()
        if not row or not run or run['stage']!=Stage.INPUT_REQUIRED or row['decision'] is not None:
            raise Conflict('이미 처리됐거나 존재하지 않는 승인 요청이에요.')
        if row['expires_at']<=int(time.time()):
            raise Conflict('승인 시간이 만료됐어요. 새 분석을 시작해 주세요.')
        if not hmac.compare_digest(row['digest'],decision.digest):
            raise Conflict('화면에 표시한 결과와 현재 승인 대상이 달라요.')
        if protocol.run_id==row['run_id'] or c.execute('SELECT 1 FROM events WHERE run_id=? AND json_extract(body,\'$.runId\')=?',
                                                    (thread_id,protocol.run_id)).fetchone():
            raise Conflict('새 실행 ID가 필요해요.')
        previous=c.execute('SELECT MAX(id) FROM events WHERE run_id=?',(thread_id,)).fetchone()[0]
        c.execute('UPDATE approvals SET decision=? WHERE interrupt_id=?',(decision.action,item.interrupt_id))
        journal._emit(c,thread_id,RunStartedEvent(thread_id=thread_id,run_id=protocol.run_id,parent_run_id=row['run_id'],timestamp=t))
        if decision.action=='revise':
            c.execute('INSERT INTO analysis_cycles VALUES (?,?) ON CONFLICT(thread_id) DO UPDATE SET run_id=excluded.run_id',(thread_id,protocol.run_id))
            stages=[Stage.ANALYZING]
        elif decision.action=='cancel':
            stages=[Stage.CANCELLED]
        else:
            # This is a local test sink, not an external side effect. One SQL commit covers both records.
            c.execute('INSERT INTO previews VALUES (?,?,?)',(item.interrupt_id,thread_id,row['payload']))
            stages=[Stage.PUBLISHING,Stage.COMPLETED]
        c.execute('UPDATE runs SET stage=? WHERE id=?',(stages[-1],thread_id))
        for stage in stages:
            journal._emit(c,thread_id,StateSnapshotEvent(snapshot={'stage':stage},timestamp=t))
        if decision.action!='revise':
            outcome=RunFinishedCancelledOutcome() if decision.action=='cancel' else RunFinishedSuccessOutcome()
            journal._emit(c,thread_id,RunFinishedEvent(thread_id=thread_id,run_id=protocol.run_id,outcome=outcome,
                result={'stage':stages[-1],'destination':DESTINATION} if decision.action=='approve' else None,timestamp=t))
        return previous,json.loads(run['result'])

def approval_details(journal,thread_id):
    with journal._conn() as c:
        row=c.execute('SELECT interrupt_id,revision,expires_at,digest,payload,analysis,decision FROM approvals '
                      'WHERE thread_id=? ORDER BY revision DESC LIMIT 1',(thread_id,)).fetchone()
        count=c.execute('SELECT COUNT(*) FROM previews WHERE thread_id=?',(thread_id,)).fetchone()[0]
    if not row:
        return None,count
    item=dict(row)
    for key in ('payload','analysis'): item[key]=json.loads(item[key])
    return item,count
