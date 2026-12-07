import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from mcp import Client
from jsonschema import Draft202012Validator

from jobagent.api.app import make_app
from jobagent.api.state import Journal, Stage
from jobagent.api.workflow import run_research
from jobagent.researcher import parser
from jobagent.researcher.client import REVISION, research, transport

ROOT=Path(__file__).resolve().parents[1]
SAMPLE=(ROOT/'fixtures/synthetic.txt').read_text()
JOB=parser.JobInput(text=SAMPLE,title='합성 웹 개발자',company='테스트 스튜디오')

def sse(text):
    return [(int(next(line[4:] for line in frame.splitlines() if line.startswith('id: '))),
             json.loads(next(line[6:] for line in frame.splitlines() if line.startswith('data: '))))
            for frame in text.split('\n\n') if frame.startswith('id: ')]

class ParseTests(unittest.TestCase):
    def test_extracts_evidence(self):
        out=parser.parse(JOB)
        self.assertEqual([len(out.brief.required),len(out.brief.preferred)],[3,2])
        for e in out.brief.required+out.brief.preferred:
            self.assertEqual(SAMPLE.splitlines()[e.line-1].strip(),e.quote)
        self.assertEqual(out.brief.warnings,[])
        self.assertNotIn('제품 팀은',parser.brief_json(out.brief))
        self.assertGreater(out.compression.reduction_pct,0)

    def test_no_guess_malformed_headings(self):
        out=parser.parse(parser.JobInput(text='제목만 있는 공고입니다.'))
        self.assertEqual(out.brief.required,[])
        self.assertEqual(out.brief.preferred,[])
        self.assertEqual(len(out.brief.warnings),2)
        self.assertLess(out.compression.reduction_pct,0)

    def test_url_input_rejected(self):
        with self.assertRaises(parser.UnsupportedSource):
            parser.parse(parser.JobInput(url='unsupported'))

class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_mcp_process_and_schema(self):
        async with Client(transport(),mode=REVISION,read_timeout_seconds=12) as c:
            self.assertEqual(c.protocol_version,REVISION)
            tools=(await c.list_tools()).tools
            self.assertEqual([t.name for t in tools],[parser.TOOL])
            raw=await c.call_tool(parser.TOOL,{'job':JOB.model_dump(exclude_none=True)})
            self.assertFalse(raw.is_error)
            Draft202012Validator(tools[0].output_schema).validate(raw.structured_content)
            self.assertEqual(len(raw.structured_content['brief']['required']),3)
    async def test_failed_tool_keeps_state_and_no_raw_data(self):
        async def break_tool(_): raise RuntimeError('do not log this raw error')
        with tempfile.TemporaryDirectory() as d:
            j=Journal(Path(d)/'x.sqlite3')
            run=j.start()
            await run_research(j,run,JOB,tool=break_tool)
            self.assertEqual(j.snapshot(run)['stage'],Stage.FAILED)
            ids=j.events(run)
            self.assertEqual(ids[-1][1]['type'],'RUN_ERROR')
            self.assertNotIn('do not log',str(ids))
            self.assertNotIn('제품 팀은',str(ids))
            self.assertEqual(j.events(run,ids[-2][0]),[ids[-1]])

class JournalTests(unittest.TestCase):
    def test_invalid_transition_and_restart(self):
        with tempfile.TemporaryDirectory() as d:
            db=Path(d)/'jobs.sqlite3'
            j=Journal(db); run=j.start()
            with self.assertRaises(ValueError): j.transition(run,Stage.RESEARCH_READY,result={'compression':{}})
            j.transition(run,Stage.RESEARCHING)
            resumed=Journal(db)
            resumed.fail_interrupted()
            self.assertEqual(resumed.snapshot(run)['stage'],Stage.FAILED)
            self.assertEqual(resumed.events(run)[-1][1]['type'],'RUN_ERROR')

class ApiTests(unittest.TestCase):
    def test_event_stream_and_replay(self):
        with tempfile.TemporaryDirectory() as d, TestClient(make_app(Path(d)/'x.sqlite3')) as c:
            r=c.post('/runs',json=JOB.model_dump(exclude_none=True))
            self.assertEqual(r.status_code,200)
            self.assertIn('text/event-stream',r.headers['content-type'])
            events=sse(r.text)
            self.assertEqual([e['type'] for _,e in events],['RUN_STARTED','STATE_SNAPSHOT','STATE_SNAPSHOT',
                'TOOL_CALL_START','TOOL_CALL_ARGS','TOOL_CALL_END','TOOL_CALL_RESULT','STATE_SNAPSHOT','RUN_FINISHED'])
            self.assertEqual(events[-1][1]['outcome']['type'],'success')
            self.assertNotIn('제품 팀은',r.text)
            r2=c.get('/runs/'+r.headers['x-run-id']+'/events',headers={'Last-Event-ID':str(events[4][0])})
            self.assertEqual(sse(r2.text),events[5:])
            detail=c.get('/runs/'+r.headers['x-run-id']).json()
            self.assertEqual(detail['stage'],Stage.RESEARCH_READY)
            self.assertEqual(detail['result']['brief']['title'],JOB.title)
            self.assertEqual(c.get('/runs/unknown').status_code,404)

    def test_invalid_host_and_url(self):
        with tempfile.TemporaryDirectory() as d, TestClient(make_app(Path(d)/'x.sqlite3')) as c:
            self.assertEqual(c.get('/docs',headers={'host':'example.org'}).status_code,400)
            r=c.post('/runs',json={'url':'unsupported'})
            self.assertEqual(r.status_code,200)
            self.assertEqual(sse(r.text)[-1][1]['type'],'RUN_ERROR')

if __name__=='__main__':
    unittest.main()
