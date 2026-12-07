import asyncio
import uuid
from typing import Literal
from ag_ui.core import ToolCallStartEvent, ToolCallArgsEvent, ToolCallEndEvent, ToolCallResultEvent
from pydantic import Field
from jobagent.analyst.analysis import AnalysisRequest, resume_facts
from jobagent.analyst.client import delegate
from jobagent.researcher.parser import JobInput, ResearchResult
from .approval import create_approval
from .state import Stage, dump, now_ms
from .workflow import run_research

class RunRequest(JobInput):
    resume_md: str | None=Field(default=None,min_length=1,max_length=20_000,repr=False)
    focus: Literal['balanced','gaps','interview']='balanced'

async def run_analysis(journal,thread_id,run_id,research_result,resume_md,focus,analyst=None):
    call_id=str(uuid.uuid4())
    journal.append(thread_id,ToolCallStartEvent(tool_call_id=call_id,tool_call_name='a2a.analyze_job',timestamp=now_ms()),
        ToolCallArgsEvent(tool_call_id=call_id,delta=dump({'focus':focus}),timestamp=now_ms()),
        ToolCallEndEvent(tool_call_id=call_id,timestamp=now_ms()))
    def result(ok,**data):
        journal.append(thread_id,ToolCallResultEvent(tool_call_id=call_id,message_id=str(uuid.uuid4()),
                       role='tool',content=dump({'ok':ok,**data}),timestamp=now_ms()))
    try:
        brief=ResearchResult.model_validate(research_result).brief
        req=AnalysisRequest(brief=brief,facts=resume_facts(resume_md),focus=focus)
        task_id,artifact_id,analysis=await (analyst or delegate)(req,thread_id)
    except asyncio.CancelledError:
        result(False)
        journal.transition(thread_id,Stage.FAILED,error='분석이 중단됐어요.')
        raise
    except Exception:
        result(False)
        journal.transition(thread_id,Stage.FAILED,error='A2A 분석 또는 Docker 계산 결과를 확인하지 못했어요.')
        return
    result(True,task_id=task_id,artifact_id=artifact_id)
    create_approval(journal,thread_id,run_id,brief.title or '제목 미확인 공고',analysis,task_id,artifact_id)

async def full_run(journal,run_id,req):
    job=JobInput.model_validate(req.model_dump(exclude={'resume_md','focus'}))
    parsed=await run_research(journal,run_id,job,continue_analysis=bool(req.resume_md))
    if parsed is not None and req.resume_md:
        await run_analysis(journal,run_id,run_id,parsed.model_dump(mode='json'),req.resume_md,req.focus)
