from __future__ import annotations
import json, sqlite3, time, uuid
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path

from ag_ui.core import (RunStartedEvent, RunFinishedEvent, RunFinishedSuccessOutcome,
                        RunErrorEvent, StateSnapshotEvent)

class Stage(StrEnum):
    PLANNING='PLANNING'
    RESEARCHING='RESEARCHING'
    RESEARCH_READY='RESEARCH_READY'
    ANALYZING='ANALYZING'
    INPUT_REQUIRED='INPUT_REQUIRED'
    PUBLISHING='PUBLISHING'
    COMPLETED='COMPLETED'
    CANCELLED='CANCELLED'
    FAILED='FAILED'

ACTIVE=(Stage.PLANNING, Stage.RESEARCHING, Stage.ANALYZING, Stage.PUBLISHING)
ALLOWED={Stage.PLANNING:{Stage.RESEARCHING,Stage.FAILED},
         Stage.RESEARCHING:{Stage.RESEARCH_READY,Stage.ANALYZING,Stage.FAILED},
         Stage.RESEARCH_READY:set(),Stage.ANALYZING:{Stage.FAILED},Stage.PUBLISHING:{Stage.FAILED},
         Stage.FAILED:set()}

def dump(value): return json.dumps(value,ensure_ascii=False,separators=(',',':'))
def now_ms(): return time.time_ns()//1_000_000

class Journal:
    def __init__(self,db: str | Path):
        self.db=Path(db)
        self.db.parent.mkdir(exist_ok=True,parents=True,mode=0o700)
        if not self.db.exists():
            self.db.touch(mode=0o600,exist_ok=True)
        with self._conn() as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS runs(
                  id TEXT PRIMARY KEY, stage TEXT NOT NULL, result TEXT,
                  error TEXT, created_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events(
                  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                  body TEXT NOT NULL, FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                CREATE INDEX IF NOT EXISTS event_run ON events(run_id,id);
                CREATE TABLE IF NOT EXISTS approvals(
                    interrupt_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL REFERENCES runs(id),
                    revision INTEGER NOT NULL, run_id TEXT NOT NULL, expires_at INTEGER NOT NULL,
                    digest TEXT NOT NULL, payload TEXT NOT NULL, analysis TEXT NOT NULL, decision TEXT,
                    UNIQUE(thread_id, revision)
                );
                CREATE TABLE IF NOT EXISTS previews(
                    interrupt_id TEXT PRIMARY KEY REFERENCES approvals(interrupt_id),
                    thread_id TEXT NOT NULL REFERENCES runs(id), payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS analysis_cycles(
                    thread_id TEXT PRIMARY KEY REFERENCES runs(id), run_id TEXT NOT NULL
                );
            ''')
    @contextmanager
    def _conn(self):
        conn=sqlite3.connect(self.db,timeout=5)
        conn.row_factory=sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        try:
            with conn:
                yield conn
        finally: conn.close()
    @staticmethod
    def _emit(conn, run_id, event):
        value=event.model_dump(mode='json',by_alias=True,exclude_none=True)
        conn.execute('INSERT INTO events(run_id,body) VALUES (?,?)',(run_id,dump(value)))
    def start(self):
        run_id=str(uuid.uuid4())
        t=now_ms()
        with self._conn() as conn:
            conn.execute('INSERT INTO runs VALUES (?,?,NULL,NULL,?)',(run_id,Stage.PLANNING,t))
            self._emit(conn,run_id,RunStartedEvent(thread_id=run_id,run_id=run_id,timestamp=t))
            self._emit(conn,run_id,StateSnapshotEvent(snapshot={'stage':Stage.PLANNING},timestamp=t))
        return run_id
    def append(self, run_id, *events):
        with self._conn() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row=conn.execute('SELECT stage FROM runs WHERE id=?',(run_id,)).fetchone()
            if not row or Stage(row['stage']) not in ACTIVE:
                raise ValueError('Run is not active')
            for event in events: self._emit(conn,run_id,event)
    def transition(self,run_id,to,*,result=None,error=None):
        to=Stage(to)
        if ((result is None and to in (Stage.RESEARCH_READY,Stage.ANALYZING)) or (result is not None and to not in (Stage.RESEARCH_READY,Stage.ANALYZING))) or (to==Stage.FAILED)!=(error is not None):
            raise ValueError('Stage metadata mismatch')
        t=now_ms()
        with self._conn() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row=conn.execute('SELECT stage FROM runs WHERE id=?',(run_id,)).fetchone()
            if not row or to not in ALLOWED[Stage(row['stage'])]:
                raise ValueError('Invalid state transition')
            conn.execute('UPDATE runs SET stage=?,result=COALESCE(?,result),error=? WHERE id=?',
                         (to,None if result is None else dump(result),error,run_id))
            snapshot={'stage':to}
            if result is not None: snapshot['compression']=result['compression']
            self._emit(conn,run_id,StateSnapshotEvent(snapshot=snapshot,timestamp=t))
            if to==Stage.RESEARCH_READY:
                self._emit(conn,run_id,RunFinishedEvent(thread_id=run_id,run_id=run_id,
                    result={'stage':to},outcome=RunFinishedSuccessOutcome(),timestamp=t))
            elif to==Stage.FAILED:
                self._emit(conn,run_id,RunErrorEvent(message=error,code='RESEARCH_FAILED',timestamp=t))
    def snapshot(self,run_id):
        with self._conn() as conn:
            row=conn.execute('SELECT * FROM runs WHERE id=?',(run_id,)).fetchone()
        if not row: return None
        value=dict(row)
        if value['result'] is not None: value['result']=json.loads(value['result'])
        return value
    def events(self,run_id,after=0):
        with self._conn() as conn:
            return [(row['id'],json.loads(row['body'])) for row in conn.execute(
                'SELECT id,body FROM events WHERE run_id=? AND id>? ORDER BY id',(run_id,after))]
    def fail_interrupted(self):
        with self._conn() as conn:
            ids=[r['id'] for r in conn.execute('SELECT id FROM runs WHERE stage IN (?,?,?,?)',ACTIVE)]
        for run_id in ids:
            self.transition(run_id,Stage.FAILED,error='서버 재시작으로 중단됐어요. 새 실행으로 다시 시도해 주세요.')
