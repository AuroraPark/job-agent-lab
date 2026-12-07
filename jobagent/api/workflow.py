import asyncio
import uuid
from ag_ui.core import ToolCallStartEvent, ToolCallArgsEvent, ToolCallEndEvent, ToolCallResultEvent
from jobagent.researcher.client import research
from jobagent.researcher.parser import JobInput, TOOL, UnsupportedSource
from .state import Journal, Stage, dump, now_ms

async def run_research(journal: Journal, run_id: str, job: JobInput, tool=research, continue_analysis=False):
    call_id=str(uuid.uuid4()); message_id=str(uuid.uuid4())
    args={'input_mode':'paste' if job.text else 'url'}
    journal.transition(run_id,Stage.RESEARCHING)
    journal.append(run_id,ToolCallStartEvent(tool_call_id=call_id,tool_call_name=TOOL,timestamp=now_ms()),
                   ToolCallArgsEvent(tool_call_id=call_id,delta=dump(args),timestamp=now_ms()),
                   ToolCallEndEvent(tool_call_id=call_id,timestamp=now_ms()))
    error='공고를 분석하지 못했어요. 합성 공고 본문을 다시 확인해 주세요.'
    try:
        if not job.text or job.url:
            raise UnsupportedSource('합성 공고 본문만 입력해 주세요.')
        result=await tool(job)
    except asyncio.CancelledError:
        journal.append(run_id,ToolCallResultEvent(message_id=message_id,tool_call_id=call_id,
                      content=dump({'ok':False}),role='tool',timestamp=now_ms()))
        journal.transition(run_id,Stage.FAILED,error='실행이 중단됐어요.')
        raise
    except Exception as exc:
        if isinstance(exc,UnsupportedSource): error=str(exc)
        journal.append(run_id,ToolCallResultEvent(message_id=message_id,tool_call_id=call_id,
                      content=dump({'ok':False}),role='tool',timestamp=now_ms()))
        journal.transition(run_id,Stage.FAILED,error=error)
        return
    journal.append(run_id,ToolCallResultEvent(message_id=message_id,tool_call_id=call_id,
                  content=dump({'ok':True,'compression':result.compression.model_dump()}),
                  role='tool',timestamp=now_ms()))
    journal.transition(run_id,Stage.ANALYZING if continue_analysis else Stage.RESEARCH_READY,result=result.model_dump(mode='json'))
    return result
