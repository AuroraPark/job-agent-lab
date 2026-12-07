from __future__ import annotations
import asyncio
import json
import re
import subprocess
import uuid
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from jobagent.researcher.parser import JobBrief

SKILLS = {
    'React':r'(?<![\w.-])react(?![\w.-]|\s+native)', 'React Native':r'\breact\s+native\b',
    'TypeScript':r'\btypescript\b|타입스크립트', 'REST API':r'\bREST(?:ful)?\s*APIs?\b',
    '접근성':r'접근성|\baccessibility\b|\bWCAG\b', 'Playwright':r'\bplaywright\b',
    'Python':r'\bpython\b', 'Docker':r'\bdocker\b', 'SQL':r'\bSQL\b',
    'AWS':r'\bAWS\b', 'FastAPI':r'\bfastapi\b', 'Next.js':r'\bnext\.js\b',
    'Node.js':r'\bnode\.js\b', 'Java':r'\bjava\b', 'JavaScript':r'\bjavascript\b',
    'PostgreSQL':r'\bpostgres(?:ql)?\b', 'Git':r'\bgit\b', 'Linux':r'\blinux\b',
}
NEGATIVE=r'미경험|경험\s*(?:없|부족)|사용한\s*적\s*없|미사용|학습\s*예정|관심만|\b(?:no experience|not used|not familiar|plan to learn)\b'
MANUAL=r'\d+\s*(?:년|개월|years?|months?)|자격증|학위|certifi|degree|\baccessibility audit credential\b'
class Contract(BaseModel):
    model_config=ConfigDict(extra='forbid')
class Facts(Contract):
    evidence: dict[str,int]=Field(max_length=25)
class AnalysisRequest(Contract):
    brief: JobBrief
    facts: Facts
    focus: Literal['balanced','interview','gaps']='balanced'
class Requirement(Contract):
    id: str
    kind: Literal['required','preferred']
    skills: list[str]
    manual: bool
class ScoreRow(Contract):
    id: str
    kind: Literal['required','preferred']
    state: Literal['manual_review','evidence_missing','evidence_found']
    found: list[str]
    missing: list[str]
class Score(Contract):
    required_total: int
    required_found: int
    score_pct: float | None
    items: list[ScoreRow]
class Analysis(Contract):
    score: Score
    matched_evidence: dict[str,int]
    interview_questions: list[str]
    missing_keywords: list[str]
    manual_review_count: int
    repairs: int
    focus: Literal['balanced','interview','gaps']
    metric: Literal['required_skill_evidence']='required_skill_evidence'

def skills(text):
    return [k for k,pattern in SKILLS.items() if re.search(pattern,text,re.I|re.ASCII)]

def resume_facts(markdown: str) -> Facts:
    found={}
    hidden=False
    for i,line in enumerate(markdown.splitlines(),1):
        if re.match(r'^\s*(?:```|~~~)',line):
            hidden=not hidden
            continue
        if hidden or line.lstrip().startswith('>') or re.search(NEGATIVE,line,re.I): continue
        if line.lstrip().startswith('#'): continue
        for item in skills(line): found.setdefault(item,i)
    return Facts(evidence=found)

def sandbox_score(data):
    image='job-agent-scorer:phase3'
    name='job-agent-score-'+uuid.uuid4().hex
    cmd=['docker','run','--pull','never','--rm','-i','--name',name,
         '--network','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
         '--pids-limit','24','--memory','96m','--cpus','0.5','--user','65534:65534',image]
    try:
        ran=subprocess.run(cmd,input=json.dumps(data,ensure_ascii=False),text=True,
                           capture_output=True,timeout=8,check=True)
    except subprocess.TimeoutExpired:
        try: subprocess.run(['docker','rm','-f',name],capture_output=True,timeout=4,check=False)
        except (OSError,subprocess.TimeoutExpired): pass
        raise RuntimeError('sandbox timeout') from None
    except (OSError,subprocess.CalledProcessError):
        raise RuntimeError('sandbox unavailable') from None
    if len(ran.stdout)>65536: raise ValueError('sandbox output exceeded limit')
    return json.loads(ran.stdout)

def _repair(payload,code):
    if code=='duplicate_skills':
        return {**payload,'requirements':[{**r,'skills':list(dict.fromkeys(r['skills']))} for r in payload['requirements']]}
    if code=='duplicate_ids':
        return {**payload,'requirements':[{**r,'id':f"{r['kind']}:{i}"} for i,r in enumerate(payload['requirements'],1)]}
    raise ValueError('unrecognized repair code')

def check_output(payload,score):
    rs=payload['requirements']
    if [(x.id,x.kind) for x in score.items]!=[(r['id'],r['kind']) for r in rs]:
        raise ValueError('artifact does not match task')
    known=set(payload['evidence'])
    for r,x in zip(rs, score.items):
        matched=set(r['skills']) & known
        missing=set(r['skills']) - known
        expected='manual_review' if r['manual'] or not r['skills'] else ('evidence_missing' if missing else 'evidence_found')
        if set(x.found)!=matched or set(x.missing)!=missing or x.state!=expected: raise ValueError('invalid score evidence')
    rr=[x for x in score.items if x.kind=='required']
    found=sum(r.state=='evidence_found' for r in rr)
    if (score.required_total,score.required_found,score.score_pct)!=(len(rr),found,round(100*found/len(rr),1) if rr else None):
        raise ValueError('invalid score totals')
    return score

async def analyze(req: AnalysisRequest,runner=sandbox_score) -> Analysis:
    if any(k not in SKILLS or type(i) is not int or i<1 for k,i in req.facts.evidence.items()):
        raise ValueError('invalid resume evidence')
    reqs=[]
    for group in ('required','preferred'):
        for n,e in enumerate(getattr(req.brief,group),1):
            if e.text not in e.quote:
                raise ValueError('job evidence does not match source quote')
            reqs.append(Requirement(id=f'{group}:{n}',kind=group,skills=skills(e.text),
                                    manual=bool(re.search(MANUAL,e.text,re.I))))
    payload={'requirements':[r.model_dump() for r in reqs],'evidence':req.facts.evidence}
    repairs=0
    while True:
        result=await asyncio.to_thread(runner,payload)
        if isinstance(result,dict) and 'repair' in result:
            if repairs>=3: raise ValueError('repair limit reached')
            next_payload=_repair(payload,result['repair'])
            if next_payload==payload: raise ValueError('no progress from repair')
            payload=next_payload
        else:
            try:
                score=check_output(payload,Score.model_validate(result))
                break
            except ValueError:
                if repairs>=3: raise ValueError('repair limit reached') from None
                # Rebuild canonical inputs from typed requirements; never execute
                # tool output, stack traces, or code produced by a model.
                payload={'requirements':[Requirement.model_validate(r).model_dump() for r in payload['requirements']],
                         'evidence':dict(sorted(req.facts.evidence.items()))}
        repairs+=1
    found=set().union(*(set(r.found) for r in score.items))
    missing=sorted(set().union(*(set(r.missing) for r in score.items)))
    questions=[f'{s} 관련 작업에서 본인이 맡은 부분과 문제를 검증한 방법을 설명해 주세요.'
               for s in sorted(found)]
    questions += [f'{s} 경험이 없다면 어떤 작은 과제로 익히고 결과를 확인할 건가요?' for s in missing]
    if not questions:
        questions=['공고의 필수 요건 중 본인의 프로젝트로 설명할 수 있는 부분과 확인이 필요한 부분은 무엇인가요?']
    if req.focus=='gaps' and missing:
        questions=questions[len(found):]+questions[:len(found)]
    limit=6 if req.focus=='interview' else 3
    return Analysis(score=score,matched_evidence={s:req.facts.evidence[s] for s in sorted(found)},
                    interview_questions=questions[:limit],missing_keywords=missing,
                    manual_review_count=sum(r.state=='manual_review' for r in score.items),repairs=repairs,
                    focus=req.focus)
