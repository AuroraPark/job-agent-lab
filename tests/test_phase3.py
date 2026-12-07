import json
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch
from fastapi.testclient import TestClient

from jobagent.analyst import analysis
from jobagent.api.app import make_app
from jobagent.api.state import Journal, Stage
from jobagent.researcher.parser import JobInput, parse
from test_phase2 import SAMPLE, sse

RESUME=Path('fixtures/synthetic_resume.md').read_text(encoding='utf-8')
FAKE=analysis.Analysis(score=analysis.Score(required_total=3,required_found=2,score_pct=66.7,items=[]),
    matched_evidence={'React':2},interview_questions=['Explain React.'],missing_keywords=['Playwright'],
    manual_review_count=1,repairs=0,focus='balanced')
def resume_packet(thread,approval,action,**extra):
    return {'threadId':thread,'runId':str(uuid.uuid4()),'messages':[],
            'resume':[{'interruptId':approval['interrupt_id'],'status':'cancelled' if action=='cancel' else 'resolved',
                       'payload':{'action':action,'digest':approval['digest'],'destination':'local-preview',**extra}}]}

class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db=Path(self.temp.name)/'state.sqlite3'
        self.c=self.enterContext(TestClient(make_app(self.db)))
        self.delegate=self.enterContext(patch('jobagent.api.analysis_workflow.delegate', new_callable=AsyncMock))
        self.delegate.side_effect=lambda req,thread: (str(uuid.uuid4()),str(uuid.uuid4()),FAKE.model_copy(update={'focus':req.focus}))
    def start(self):
        response=self.c.post('/runs',json={'text':SAMPLE,'resume_md':RESUME})
        self.assertEqual(response.status_code,200)
        events=sse(response.text)
        self.assertEqual(events[-1][1]['outcome']['type'],'interrupt')
        self.assertNotIn('가상의 예약 화면을 만들었습니다',response.text)
        key=response.headers['x-run-id']
        detail=self.c.get('/runs/'+key).json()
        self.assertEqual(detail['stage'],'INPUT_REQUIRED')
        self.assertEqual(detail['local_saved_count'],0)
        self.assertEqual(detail['approval']['payload']['score'],66.7)
        self.assertIsNotNone(detail['approval']['analysis']['a2a_task_id'])
        return key,detail['approval'],events[-1][0]
    def resume(self,key,data):
        return self.c.post('/runs/'+key+'/resume',json=data)
    def test_approve_persists_only_once(self):
        key,a,last=self.start()
        packet=resume_packet(key,a,'approve')
        r=self.resume(key,packet)
        self.assertEqual(r.status_code,200)
        events=sse(r.text)
        self.assertEqual(events[0][1]['parentRunId'],key)
        self.assertEqual(events[-1][1]['result']['stage'],'COMPLETED')
        self.assertEqual(self.resume(key,packet).status_code,409)
        self.assertEqual(self.c.get('/runs/'+key).json()['local_saved_count'],1)
        replay=self.c.get('/runs/'+key+'/events',headers={'Last-Event-ID':str(last)})
        self.assertEqual(sse(replay.text),events)
    def test_simultaneous_approval_is_atomic(self):
        key,a,_=self.start()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _: self.resume(key,resume_packet(key,a,'approve')).status_code, range(2)))
        self.assertEqual(sorted(results),[200,409])
        self.assertEqual(self.c.get('/runs/'+key).json()['local_saved_count'],1)
    def test_stale_and_revision_require_new_approval(self):
        key,a,_=self.start()
        wrong={**a,'digest':'0'*64}
        self.assertEqual(self.resume(key,resume_packet(key,wrong,'approve')).status_code,409)
        r=self.resume(key,resume_packet(key,a,'revise',focus='gaps',resume_md=RESUME))
        self.assertEqual(r.status_code,200)
        self.assertEqual(sse(r.text)[-1][1]['outcome']['type'],'interrupt')
        d=self.c.get('/runs/'+key).json()
        self.assertEqual(d['local_saved_count'],0)
        self.assertEqual(d['approval']['revision'],2)
        self.assertEqual(d['approval']['payload']['focus'],'gaps')
        self.assertNotEqual(d['approval']['digest'],a['digest'])
        self.assertEqual(self.resume(key,resume_packet(key,a,'approve')).status_code,409)
    def test_cancel_never_publishes(self):
        key,a,_=self.start()
        r=self.resume(key,resume_packet(key,a,'cancel'))
        self.assertEqual(sse(r.text)[-1][1]['outcome']['type'],'cancelled')
        d=self.c.get('/runs/'+key).json()
        self.assertEqual((d['stage'],d['local_saved_count']),('CANCELLED',0))
    def test_approval_survives_restart(self):
        key,a,_=self.start()
        Journal(self.db).fail_interrupted()
        self.assertEqual(self.resume(key,resume_packet(key,a,'approve')).status_code,200)
    def test_expired_and_wrong_destination_blocked(self):
        key,a,_=self.start()
        wrong=resume_packet(key,a,'approve',destination='notion')
        self.assertEqual(self.resume(key,wrong).status_code,400)
        with Journal(self.db)._conn() as c:
            c.execute('UPDATE approvals SET expires_at=0 WHERE interrupt_id=?',(a['interrupt_id'],))
        self.assertEqual(self.resume(key,resume_packet(key,a,'approve')).status_code,409)
        self.assertEqual(self.c.get('/runs/'+key).json()['local_saved_count'],0)

class ScoringTests(unittest.IsolatedAsyncioTestCase):
    async def test_validated_retry_and_timeout_limit(self):
        req=analysis.AnalysisRequest(brief=parse(JobInput(text=SAMPLE)).brief,facts=analysis.resume_facts(RESUME))
        calls=[]
        def runner(data):
            calls.append(data)
            if len(calls)==1: return {'bad_output':True}
            found={'required:1':['React','TypeScript'],'required:2':['REST API']}
            missing={'preferred:1':['접근성'],'preferred:2':['Playwright']}
            rows=[{'id':r['id'],'kind':r['kind'],'found':found.get(r['id'],[]),
                   'missing':missing.get(r['id'],[]),'state':('evidence_found' if r['id'] in found else
                   'evidence_missing' if r['id'] in missing else 'manual_review')}
                  for r in data['requirements']]
            return {'items':rows,'required_total':3,'required_found':2,'score_pct':66.7}
        got=await analysis.analyze(req,runner=runner)
        self.assertEqual(got.repairs,1)
        self.assertEqual(len(calls),2)
        calls.clear()
        def broken(data): calls.append(data); return {'invalid':True}
        with self.assertRaisesRegex(ValueError,'repair limit reached'):
            await analysis.analyze(req,runner=broken)
        self.assertEqual(len(calls),4)

    async def test_years_not_inferred(self):
        req=analysis.AnalysisRequest(brief=parse(JobInput(text='자격요건\n- Python 5년 이상')).brief,
                                     facts=analysis.resume_facts('Python 실습 경험'))
        self.assertEqual(req.facts.evidence,{'Python':1})
        def safe_runner(data):
            self.assertTrue(data['requirements'][0]['manual'])
            return {'required_total':1,'required_found':0,'score_pct':0.0,'items':[
                {'id':'required:1','kind':'required','state':'manual_review','found':['Python'],'missing':[]}]}
        out=await analysis.analyze(req,runner=safe_runner)
        self.assertEqual(out.manual_review_count,1)

    def test_negation_and_no_private_text_in_facts(self):
        facts=analysis.resume_facts(RESUME+'\n- Kubernetes 관심만 있습니다.\n# AWS')
        self.assertNotIn('Playwright',facts.evidence)
        self.assertNotIn('AWS',facts.evidence)
        self.assertNotIn('가상의 예약',facts.model_dump_json())
