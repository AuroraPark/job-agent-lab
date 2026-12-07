import os
from a2a import types as t
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import add_a2a_routes_to_fastapi, create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from fastapi import FastAPI
from google.protobuf import json_format, struct_pb2
from starlette.middleware.trustedhost import TrustedHostMiddleware
from .analysis import AnalysisRequest, analyze

def data_part(data):
    return t.Part(data=json_format.ParseDict(data,struct_pb2.Value()),media_type='application/json')

def card_at(url):
    return t.AgentCard(name='Job Lab Analyst',description='Local evidence-based job analysis',
        version='0.3.0',supported_interfaces=[t.AgentInterface(url=url+'/a2a',protocol_binding='JSONRPC',protocol_version='1.0')],
        capabilities=t.AgentCapabilities(streaming=False),default_input_modes=['application/json'],
        default_output_modes=['application/json'],skills=[t.AgentSkill(id='analyze_job',name='Analyze requirements',
        description='Compute requirement evidence coverage in a fixed Docker scorer',tags=['jobs','evidence'])])

class Executor(AgentExecutor):
    async def execute(self,ctx,event_queue):
        up=TaskUpdater(event_queue,ctx.task_id,ctx.context_id)
        await event_queue.enqueue_event(t.Task(id=ctx.task_id,context_id=ctx.context_id,status=t.TaskStatus(state=t.TaskState.TASK_STATE_SUBMITTED)))
        await up.start_work()
        try:
            if not ctx.message or len(ctx.message.parts)!=1 or not ctx.message.parts[0].HasField('data'):
                raise ValueError('expected one JSON data part')
            part=ctx.message.parts[0]
            if part.data.ByteSize()>130_000: raise ValueError('request exceeds limit')
            req=AnalysisRequest.model_validate(json_format.MessageToDict(part.data))
            out=await analyze(req)
        except Exception:
            await up.failed(up.new_agent_message([t.Part(text='분석 입력 또는 격리 계산을 검증하지 못했어요.')]))
            return
        await up.add_artifact([data_part(out.model_dump(mode='json'))],name='requirement_evidence')
        await up.complete()
    async def cancel(self,ctx,event_queue):
        await TaskUpdater(event_queue,ctx.task_id,ctx.context_id).cancel()

def make_analyst(origin):
    app=FastAPI(title='Job Lab A2A analyst',docs_url=None,redoc_url=None,openapi_url=None)
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=['127.0.0.1','localhost'])
    card=card_at(origin)
    handler=DefaultRequestHandler(Executor(),InMemoryTaskStore(),card)
    add_a2a_routes_to_fastapi(app,agent_card_routes=create_agent_card_routes(card),
        jsonrpc_routes=create_jsonrpc_routes(handler,rpc_url='/a2a'))
    return app

app=make_analyst(os.environ.get('JOB_AGENT_ANALYST_ORIGIN','http://127.0.0.1:19303'))
