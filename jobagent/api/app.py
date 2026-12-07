"""Single-worker local HTTP API. UI/resume and external writers belong to later phases."""
import asyncio
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from ag_ui.core import (RunStartedEvent, RunFinishedEvent, RunErrorEvent, StateSnapshotEvent,
                        ToolCallStartEvent, ToolCallArgsEvent, ToolCallEndEvent, ToolCallResultEvent, RunAgentInput)
from ag_ui.encoder import EventEncoder
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.exceptions import RequestValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import ValidationError
from .approval import Decision, Conflict, apply_decision, approval_details
from .state import Journal, ACTIVE
from .analysis_workflow import RunRequest, full_run, run_analysis

MODELS={cls.model_fields['type'].default.value:cls for cls in (
    RunStartedEvent,RunFinishedEvent,RunErrorEvent,StateSnapshotEvent,ToolCallStartEvent,
    ToolCallArgsEvent,ToolCallEndEvent,ToolCallResultEvent)}
ENCODER=EventEncoder()

def make_app(db=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.journal=Journal(db or os.environ.get('JOB_AGENT_DB') or Path('.local/jobs.sqlite3'))
        app.state.journal.fail_interrupted()
        app.state.tasks=set()
        try: yield
        finally:
            running=list(app.state.tasks)
            for task in running: task.cancel()
            await asyncio.gather(*running,return_exceptions=True)
    app=FastAPI(title='Job Agent Lab Phase 4',lifespan=lifespan)
    root=Path(__file__).resolve().parents[2]
    asset_headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
        'Content-Security-Policy':"default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"}
    @app.get('/',include_in_schema=False)
    async def dashboard():
        return FileResponse(root/'web/index.html',media_type='text/html',headers=asset_headers)
    @app.get('/web/{asset_name}',include_in_schema=False)
    async def asset(asset_name: str):
        asset_types={'app.css':'text/css','app.js':'text/javascript','sse.js':'text/javascript'}
        if asset_name not in asset_types: raise HTTPException(404)
        return FileResponse(root/'web'/asset_name,media_type=asset_types[asset_name],headers=asset_headers)
    @app.get('/demo-fixtures',include_in_schema=False)
    async def fixtures():
        return JSONResponse({'title':'웹 프론트엔드 개발자 (합성 공고)','company':'테스트 스튜디오',
            'text':(root/'fixtures/synthetic.txt').read_text(encoding='utf-8'),
            'resume_md':(root/'fixtures/synthetic_resume.md').read_text(encoding='utf-8')},
            headers={'Cache-Control':'no-store'})
    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, _exc):
        return JSONResponse({'detail':'요청 형식을 확인해 주세요.'},status_code=422)
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=['127.0.0.1','localhost','testserver'])
    def stream(journal, run_id, after=0):
        async def frames():
            watermark=after
            while True:
                for seq,body in journal.events(run_id,watermark):
                    watermark=seq
                    yield f'id: {seq}\n'+ENCODER.encode(MODELS[body['type']].model_validate(body))
                    if body['type'] in {'RUN_FINISHED','RUN_ERROR'}: return
                current=journal.snapshot(run_id)
                if not current or current['stage'] not in ACTIVE:
                    if not journal.events(run_id,watermark): return
                    continue
                await asyncio.sleep(0.06)
        return StreamingResponse(frames(),media_type='text/event-stream',
                headers={'Cache-Control':'no-store','X-Accel-Buffering':'no','X-Run-ID':run_id})
    def launch(request, coro):
        task=asyncio.create_task(coro)
        tasks=request.app.state.tasks
        tasks.add(task); task.add_done_callback(tasks.discard)
    @app.post('/runs')
    async def start(job: RunRequest,request: Request):
        journal=request.app.state.journal
        run_id=journal.start()
        launch(request, full_run(journal,run_id,job))
        return stream(journal,run_id)
    @app.post('/runs/{run_id}/resume')
    async def resume(run_id: str, incoming: RunAgentInput, request: Request):
        try:
            if incoming.thread_id != run_id or str(uuid.UUID(incoming.run_id)) != incoming.run_id:
                raise ValueError
            if not incoming.resume or len(incoming.resume)!=1 or incoming.messages or incoming.tools:
                raise ValueError
            entry=incoming.resume[0]
            expected='cancelled' if isinstance(entry.payload,dict) and entry.payload.get('action')=='cancel' else 'resolved'
            if entry.status!=expected: raise ValueError
            decision=Decision.model_validate(entry.payload)
            if decision.action=='revise':
                if not decision.resume_md or not decision.resume_md.strip() or not decision.focus: raise ValueError
            elif decision.resume_md is not None or decision.focus is not None:
                raise ValueError
        except (ValueError, ValidationError):
            raise HTTPException(400,'승인 요청 형식을 확인해 주세요.') from None
        journal=request.app.state.journal
        try:
            previous,result=apply_decision(journal,run_id,incoming,decision)
        except Conflict as e:
            raise HTTPException(409,str(e)) from None
        if decision.action=='revise':
            launch(request,run_analysis(journal,run_id,incoming.run_id,result,decision.resume_md,decision.focus))
        return stream(journal,run_id,previous)
    @app.get('/runs/{run_id}/events')
    async def replay(run_id: str,request: Request,last_event_id: Annotated[str|None,Header()]=None):
        journal=request.app.state.journal
        if not journal.snapshot(run_id): raise HTTPException(404,'실행 기록이 없어요.')
        if last_event_id is not None and not re.fullmatch(r'[0-9]{1,18}',last_event_id):
            raise HTTPException(400,'잘못된 Last-Event-ID예요.')
        return stream(journal,run_id,int(last_event_id or '0'))
    @app.get('/runs/{run_id}')
    async def detail(run_id: str,request: Request):
        snapshot=request.app.state.journal.snapshot(run_id)
        if not snapshot: raise HTTPException(404,'실행 기록이 없어요.')
        approval,count=approval_details(request.app.state.journal,run_id)
        return snapshot|{'approval':approval,'local_saved_count':count}
    return app

app=make_app()
