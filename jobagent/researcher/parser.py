"""Local synthetic posting parser."""
from __future__ import annotations

import json
import re
from datetime import datetime

import tiktoken
from pydantic import BaseModel, ConfigDict, Field

TOOL = "parse_job_posting"
MAX_TEXT = 60_000
HEADINGS = {
    'required': {
        '자격요건', '지원자격', '필수요건', '필수자격', '필수역량',
        'requirements', 'minimumqualifications', 'requiredqualifications',
        'requiredskills', 'basicqualifications', 'musthave', 'qualifications',
    },
    'preferred': {
        '우대사항', '우대요건', '우대조건', 'preferredqualifications',
        'preferredskills', 'nicetohave', 'bonuspoints',
    },
}
BOUNDARIES = {
    '주요업무', '담당업무', '혜택', '복리후생', '지원방법', '회사소개', '전형절차',
    'responsibilities', 'whatyoulldo', 'benefits', 'aboutus',
    'equalopportunity', 'applicationprocess', 'compensation', 'whoweare',
}

class JobInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    url: str | None = Field(default=None, max_length=1000)
    text: str | None = Field(default=None, max_length=MAX_TEXT)
    title: str | None = Field(default=None, max_length=200)
    company: str | None = Field(default=None, max_length=200)

class Evidence(BaseModel):
    text: str
    line: int = Field(ge=1)
    quote: str

class JobBrief(BaseModel):
    source_kind: str
    source_url: str | None
    source_updated_at: str | None
    title: str | None
    company: str | None
    required: list[Evidence]
    preferred: list[Evidence]
    warnings: list[str]

class Compression(BaseModel):
    tokenizer: str = 'cl100k_base'
    before_tokens: int
    after_tokens: int
    reduction_pct: float

class ResearchResult(BaseModel):
    brief: JobBrief
    compression: Compression

class UnsupportedSource(ValueError):
    pass

def heading_key(s: str) -> str:
    return ''.join(c for c in s.casefold() if c.isalnum())

def safe_date(v: object) -> str | None:
    if not isinstance(v, str) or len(v) > 40:
        return None
    try:
        return datetime.fromisoformat(v.replace('Z', '+00:00')).isoformat()
    except ValueError:
        return None

def brief_json(brief: JobBrief) -> str:
    return json.dumps(brief.model_dump(exclude_none=True), ensure_ascii=False, separators=(',', ':'))

def parse(job: JobInput) -> ResearchResult:
    source_kind = 'pasted_text'
    source_url = None
    timestamp = None
    body = job.text
    title, company = job.title, job.company
    if not body or job.url:
        raise UnsupportedSource('합성 공고 본문만 입력해 주세요.')
    if not body.strip() or len(body) > MAX_TEXT:
        raise UnsupportedSource('공고 본문이 비었거나 허용 크기를 넘었어요.')
    entries: dict[str, list[Evidence]] = {'required':[], 'preferred':[]}
    current = None
    warnings = []
    for i,line in enumerate(body.splitlines(),1):
        raw = line.strip()
        if not raw:
            continue
        cleaned = re.sub(r'^(?:[\s#*•>-]+|\d+[.)]\s*)','',raw).strip()
        heading, sep, inline = cleaned.partition(':')
        if not sep:
            heading, sep, inline = cleaned.partition('：')
        key = heading_key(heading)
        group = next((g for g, hs in HEADINGS.items() if key in hs), None)
        if group:
            current = group
            cleaned = inline.strip() if sep else ''
        elif key in BOUNDARIES or (raw.startswith('#') and raw != cleaned):
            current = None
            continue
        if not current or not cleaned:
            continue
        if len(cleaned) > 500 or len(raw) > 580 or len(entries[current]) >= 30:
            if '일부 항목은 길이·개수 제한으로 빠졌어요.' not in warnings:
                warnings.append('일부 항목은 길이·개수 제한으로 빠졌어요.')
            continue
        entries[current].append(Evidence(text=cleaned,line=i,quote=raw))
    if not entries['required']:
        warnings.append('필수 요건 제목을 인식하지 못했거나 해당 항목이 없어요. 원문을 확인하세요.')
    if not entries['preferred']:
        warnings.append('우대 요건 제목을 인식하지 못했거나 해당 항목이 없어요. 원문을 확인하세요.')
    brief = JobBrief(source_kind=source_kind,source_url=source_url,source_updated_at=timestamp,
                     title=title,company=company,warnings=warnings,**entries)
    tokenizer = tiktoken.get_encoding('cl100k_base')
    before = len(tokenizer.encode_ordinary(body))
    after = len(tokenizer.encode_ordinary(brief_json(brief)))
    return ResearchResult(brief=brief,compression=Compression(before_tokens=before,after_tokens=after,
                          reduction_pct=round(100*(before-after)/max(before,1),2)))
