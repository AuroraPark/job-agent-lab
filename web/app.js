import {SseDecoder} from './sse.js';

const $=id=>document.getElementById(id);
const ui={state:'UNSTARTED',thread:null,seq:'0',busy:false,approval:null,detail:null,tools:new Map(),sample:false};
const labels={UNSTARTED:'시작 전',PLANNING:'준비 중',RESEARCHING:'공고 수집 중',RESEARCH_READY:'공고 정리 완료',
 ANALYZING:'근거 분석 중',INPUT_REQUIRED:'승인 대기',PUBLISHING:'로컬 저장 중',COMPLETED:'로컬 저장 완료',CANCELLED:'중단됨',FAILED:'실행 실패'};
const positions={PLANNING:0,RESEARCHING:1,RESEARCH_READY:1,ANALYZING:2,INPUT_REQUIRED:3,PUBLISHING:4,COMPLETED:4};
const stageTone={INPUT_REQUIRED:'wait',COMPLETED:'good',FAILED:'bad',CANCELLED:'neutral',UNSTARTED:'neutral'};
const active=new Set(['PLANNING','RESEARCHING','ANALYZING','PUBLISHING']);
const actions=['approve','revise','cancel'];
const storage='job-agent-thread-v4';

function node(tag,text,cls){const x=document.createElement(tag);x.textContent=text;if(cls)x.className=cls;return x;}
function notice(text='',error=false){const n=$('notice');n.hidden=!text;n.textContent=text;n.className='notice'+(error?' bad':'');}
function connection(label,tone='neutral'){const c=$('connection');c.textContent=label;c.className='badge '+tone;}
function closeRevision(){$('revise-form').hidden=true;$('revise').setAttribute('aria-expanded','false');$('revised-resume').value='';}
function currentThread(id){
  ui.thread=id;
  try{if(id)sessionStorage.setItem(storage,id);else sessionStorage.removeItem(storage);}catch{}
}
function updateStage(state){
  ui.state=state;
  const stage=$('stage');stage.textContent=labels[state]??state;stage.className='badge '+(stageTone[state]??'live');
  stage.dataset.state=state;
  [...$('steps').children].forEach((li,i)=>{
     const p=positions[state]??-1,on=i===p;
     li.classList.toggle('done',i<p||state==='COMPLETED');
     li.classList.toggle('current',on);
     if(on)li.setAttribute('aria-current','step');else li.removeAttribute('aria-current');
  });
}
function isExpired(p=ui.approval){return Boolean(p&&p.expires_at<=Date.now()/1000);}
function paint(){
  const p=ui.approval, detail=ui.detail, analysis=p?.analysis?.analysis, model=p?.payload;
  $('empty').hidden=Boolean(p);$('report').hidden=!p;$('version').hidden=!p;
  $('start').disabled=ui.busy||active.has(ui.state)||(ui.state==='INPUT_REQUIRED'&&!isExpired(p));
  $('sample').disabled=ui.busy;
  const permitted=Boolean(p&&!p.decision&&ui.state==='INPUT_REQUIRED');
  const expired=permitted&&isExpired(p);
  $('actions').hidden=!permitted;
  actions.forEach(id=>$(id).disabled=ui.busy||!permitted||expired);
  const submit=$('revise-form').querySelector('button');submit.disabled=ui.busy||!permitted||expired;
  if(!permitted&&!ui.busy)closeRevision();
  if(!p)return;
  $('version').textContent='v'+p.revision;
  $('report-title').textContent=model.title;
  $('score').textContent=model.score==null?'—':model.score.toLocaleString('ko-KR',{maximumFractionDigits:1})+'%';
  $('score-detail').textContent=model.required_total ? `${model.required_total}개 중 ${model.required_found}개 확인`:'인식된 필수 요건 없음';
  const brief=detail?.result?.brief;
  $('evidence').replaceChildren();
  const rows=analysis?.score?.items??[];
  if(!rows.length)$('evidence').append(node('li','확인된 요건이 없어요. 원문을 확인하세요.'));
  for(const row of rows){
    const [kind,n]=row.id.split(':');
    const source=brief?.[kind]?.[Number(n)-1];
    const line=node('li','');
    const title={evidence_found:'근거 확인',evidence_missing:'근거 부족',manual_review:'수동 검토'}[row.state]??'미확인';
    line.append(node('strong',(kind==='required'?'필수':'우대')+' · '+title+'  '));
    line.append(document.createTextNode(source?.text??'공고 근거 확인 필요'));
    if(source?.line)line.append(node('small','공고 '+source.line+'행'));
    const hits=row.found.map(skill=>[skill,analysis.matched_evidence?.[skill]]).filter(([,n])=>n);
    if(hits.length && row.state==='evidence_found')line.append(node('small','이력서 '+[...new Set(hits.map(([,n])=>n))].join(', ')+'행'));
    if(row.missing.length)line.append(node('small','부족: '+row.missing.join(', ')));
    $('evidence').append(line);
  }
  $('questions').replaceChildren(...model.interview_questions.map(q=>node('li',q)));
  const saved=detail?.local_saved_count??0;
  $('destination').textContent=expired?'승인 시간이 만료됐어요.':ui.state==='CANCELLED'?'중단됨 · 저장 0건':
      `저장 대상: 이 컴퓨터의 미리보기 · 저장 ${saved}건`;
}
function addEvent(text,ts){
  $('log-empty').hidden=true;const li=node('li','');const time=node('time',ts?new Date(ts).toLocaleTimeString('ko-KR',{hour12:false}):'--:--:--');
  li.append(time,node('span',text));$('events').append(li);
  if($('events').children.length>120)$('events').firstElementChild.remove();
  $('events').scrollTop=$('events').scrollHeight;
}
function handleEvent(e){
  switch(e.type){
    case 'RUN_STARTED': addEvent(e.parentRunId?'승인 응답 처리 시작':'작업 시작',e.timestamp);break;
    case 'STATE_SNAPSHOT': {
      const s=e.snapshot?.stage;if(s){updateStage(s);addEvent(labels[s]??s,e.timestamp);}
      break;
    }
    case 'TOOL_CALL_START': {
      const name={parse_job_posting:'MCP · 공고 파서','a2a.analyze_job':'A2A · 이력서 근거 분석'}[e.toolCallName]??'도구';
      ui.tools.set(e.toolCallId,name);addEvent(name+' 실행',e.timestamp);break;
    }
    case 'TOOL_CALL_RESULT': {
      const name=ui.tools.get(e.toolCallId)??'도구';
      let info={};try{info=JSON.parse(e.content);}catch{}
      let caption=info.ok?' 결과 수신':' 결과 확인 실패';
      if(info.compression)caption+=` · ${info.compression.before_tokens} → ${info.compression.after_tokens} 토큰`;
      addEvent(name+caption,e.timestamp);break;
    }
    case 'RUN_FINISHED':
      if(e.outcome?.type==='interrupt')addEvent('승인 대기에서 스트림 종료',e.timestamp);
      else if(e.outcome?.type==='cancelled')addEvent('중단 결정 반영',e.timestamp);
      else addEvent('작업 종료',e.timestamp);
      break;
    case 'RUN_ERROR': addEvent('오류 · '+e.message,e.timestamp);notice(e.message,true);break;
  }
  paint();
}
async function check(res){
  if(!res.ok){
    let msg='요청을 처리하지 못했어요.';try{const x=await res.json();if(typeof x.detail==='string')msg=x.detail;}catch{}
    const error=Error(msg);error.status=res.status;throw error;
  }
  return res;
}
async function stream(res){
  await check(res);
  if(!res.headers.get('content-type')?.startsWith('text/event-stream')||!res.body)throw Error('실행 이벤트를 받지 못했어요.');
  connection('실시간 연결','live');const reader=res.body.getReader(),decoder=new TextDecoder(),frames=new SseDecoder();
  let received=0;
  try{
    for(let chunk=await reader.read();;chunk=await reader.read()){
      const events=frames.feed(chunk.done?decoder.decode():decoder.decode(chunk.value,{stream:true}),chunk.done);
      for(const {id,event} of events){
        if(id!==null&&BigInt(id)<=BigInt(ui.seq))continue;
        if(id!==null)ui.seq=id;
        received++;
        handleEvent(event);
      }
      if(chunk.done)break;
    }
  }finally{reader.releaseLock();}
  return received;
}
async function refresh(){
  if(!ui.thread)return;
  const r=await check(await fetch('/runs/'+ui.thread,{cache:'no-store'}));
  const detail=await r.json();ui.detail=detail;ui.approval=detail.approval;
  updateStage(detail.stage);paint();
  if(detail.stage==='FAILED' && detail.error)notice(detail.error,true);
}
async function reconcile(){
  // The server closes a stream at every interrupt or final event; replay across successive runs.
  for(let i=0;i<32;i++){
    const received=await stream(await fetch('/runs/'+ui.thread+'/events',{headers:{'Last-Event-ID':ui.seq},cache:'no-store'}));
    if(!received)break;
  }
  await refresh();connection('로컬 · 기록 확인');$('reconnect').hidden=true;
}
function busy(flag){ui.busy=flag;paint();}
function clear(){
  ui.seq='0';ui.approval=null;ui.detail=null;ui.tools.clear();
  $('events').replaceChildren();$('log-empty').hidden=false;closeRevision();notice();
}
function payload(){
  const title=$('title').value.trim(),text=$('posting').value.trim(),resume_md=$('resume').value.trim();
  if(!text)throw Error('합성 공고 본문을 넣어 주세요.');
  if(!resume_md)throw Error('이력서 텍스트를 넣어 주세요.');
  return {title:title||null,text:text||null,resume_md,company:ui.sample?'테스트 스튜디오':null};
}
async function post(path,data){
  return fetch(path,{method:'POST',headers:{'Content-Type':'application/json','Accept':'text/event-stream'},body:JSON.stringify(data)});
}
function failed(e){
  notice(e.message||'연결이 끊겼어요.',true);connection('연결 확인 필요','bad');$('reconnect').hidden=!ui.thread;
}
$('sample').addEventListener('click',async()=>{
  try{
    const r=await check(await fetch('/demo-fixtures',{cache:'no-store'}));const x=await r.json();
    $('title').value=x.title;$('posting').value=x.text;$('resume').value=x.resume_md;ui.sample=true;
    notice('가짜 공고와 이력서를 불러왔어요.');
  }catch(e){notice(e.message,true);}
});
for(const key of ['title','posting','resume'])$(key).addEventListener('input',()=>{ui.sample=false;});
$('run-form').addEventListener('submit',async e=>{
  e.preventDefault();if(ui.busy||active.has(ui.state)||(ui.state==='INPUT_REQUIRED'&&!isExpired()))return;
  let data;try{data=payload();}catch(err){notice(err.message,true);return;}
  currentThread(null);clear();updateStage('PLANNING');busy(true);
  try{
    const res=await check(await post('/runs',data));
    const id=res.headers.get('x-run-id');
    if(!id)throw Error('실행 번호를 받지 못했어요.');
    currentThread(id);await stream(res);await refresh();connection('로컬 · 기록 확인');
  }catch(e){if(!ui.thread)updateStage('FAILED');failed(e);}
  finally{busy(false);}
});
async function decide(action,extras={}){
  const a=ui.approval;
  if(ui.busy||!a||a.decision||ui.state!=='INPUT_REQUIRED')return;
  busy(true);notice();
  try{
    const body={threadId:ui.thread,runId:crypto.randomUUID(),messages:[],
      resume:[{interruptId:a.interrupt_id,status:action==='cancel'?'cancelled':'resolved',
        payload:{action,digest:a.digest,destination:'local-preview',...extras}}]};
    await stream(await post('/runs/'+ui.thread+'/resume',body));
    closeRevision();await refresh();connection('로컬 · 기록 확인');
    if(action==='approve')notice('확인한 결과를 이 컴퓨터에 저장했어요.');
    if(action==='revise'&&ui.state==='INPUT_REQUIRED')notice('수정본을 만들었어요. 다시 확인해 주세요.');
    if(action==='cancel')notice('중단했어요. 저장한 결과는 없어요.');
  }catch(e){failed(e);if(e.status===409){try{await reconcile();}catch{}}}
  finally{busy(false);}
}
$('approve').addEventListener('click',()=>decide('approve'));
$('cancel').addEventListener('click',()=>decide('cancel'));
$('revise').addEventListener('click',()=>{
  if(!$('revise-form').hidden){closeRevision();return;}
  $('revise-form').hidden=false;$('revise').setAttribute('aria-expanded','true');
  $('revised-resume').value=$('resume').value;$('focus').focus();
});
$('revise-form').addEventListener('submit',e=>{
  e.preventDefault();const resume_md=$('revised-resume').value.trim();
  if(!resume_md){notice('수정할 이력서 텍스트를 넣어 주세요.',true);return;}
  decide('revise',{resume_md,focus:$('focus').value});
});
$('reconnect').addEventListener('click',async()=>{
  if(ui.busy||!ui.thread)return;busy(true);notice();
  try{await reconcile();}catch(e){failed(e);}finally{busy(false);}
});
async function restore(){
  let last;try{last=sessionStorage.getItem(storage);}catch{}
  if(!last||!/^[0-9a-f-]{36}$/.test(last))return;
  currentThread(last);busy(true);
  try{await reconcile();}
  catch(e){if(e.status===404){currentThread(null);updateStage('UNSTARTED');notice('이전 실행이 없어요. 새 분석을 시작할 수 있어요.');}else failed(e);}
  finally{busy(false);}
}
paint();restore();
setInterval(()=>{if(ui.state==='INPUT_REQUIRED'&&isExpired()&&!$('approve').disabled)paint();},5000);
