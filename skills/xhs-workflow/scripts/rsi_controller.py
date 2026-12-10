"""Bounded RSI: local queue, immutable candidates, external trusted adapters, atomic activation.

Only explicitly allowlisted non-executable Markdown can be promoted here. The
controller, tests, policy, credentials and production repository are out of scope.
"""
import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from contextlib import contextmanager


class Rejected(Exception):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise Rejected(message)


def call(argv, request, timeout):
    # Trusted operator-provisioned adapters only; never accept commands from an incident.
    result = subprocess.run(argv, input=canonical(request), text=True, capture_output=True,
                            timeout=timeout, check=True, shell=False)
    require(len(result.stdout.encode()) <= 1_000_000, 'adapter output too large')
    return json.loads(result.stdout)


class RSI:
    def __init__(self, state, policy, seed=None, adapter=call):
        self.policy = policy
        self.adapter = adapter
        self.paths = set(policy['allowed_paths'])
        require(self.paths and all(re.fullmatch(r'skills/[a-z0-9-]+/(?:SKILL\.md|references/[a-z0-9-]+\.md)', p) for p in self.paths), 'invalid path scope')
        require(not any('rsi' in p or 'runtime-capabilities' in p or 'hitl-gates' in p or p.endswith('xhs-workflow/SKILL.md') for p in self.paths), 'protected path')
        self.fixed = policy.get('fixed_context', {})
        require(isinstance(self.fixed,dict) and not set(self.fixed)&self.paths and all(isinstance(k,str) and isinstance(v,str) for k,v in self.fixed.items()), 'invalid fixed context')
        self.max_attempts = policy.get('max_attempts', 3)
        self.timeout = policy.get('timeout', 120)
        require(type(self.max_attempts) is int and 1 <= self.max_attempts <= 5, 'invalid retry budget')
        require(type(self.timeout) is int and 1 <= self.timeout <= 600, 'invalid timeout')
        require(all(isinstance(policy.get(k), list) and policy[k] and all(isinstance(v,str) and v for v in policy[k]) for k in ('proposer','evaluator','reviewer')), 'missing trusted adapter')
        require(len({canonical(policy[k]) for k in ('proposer','evaluator','reviewer')}) == 3, 'distinct adapters required')
        self.db = sqlite3.connect(state, timeout=5, isolation_level=None)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS versions(id TEXT PRIMARY KEY, body TEXT NOT NULL, parent TEXT);
        CREATE TABLE IF NOT EXISTS incidents(id TEXT PRIMARY KEY, body TEXT NOT NULL, status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS regressions(id TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS journal(seq INTEGER PRIMARY KEY, incident TEXT, kind TEXT, body TEXT);''')
        with self.transaction():
            old = self.meta('policy')
            if old is None:
                require(isinstance(seed,dict) and set(seed)==self.paths and all(isinstance(v,str) for v in seed.values()), 'seed must match allowlist')
                self.set_meta('policy', digest(policy))
                self.set_meta('active', self.save_version(seed, None))
                self.log(None, 'init', {'policy': digest(policy), 'active': self.meta('active')})
            else:
                require(old == digest(policy), 'policy changed; operator migration required')

    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def meta(self, key):
        row=self.db.execute('SELECT v FROM meta WHERE k=?',(key,)).fetchone()
        return row[0] if row else None

    def set_meta(self,key,value):
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',(key,value))

    def log(self, incident, kind, body):
        self.db.execute('INSERT INTO journal(incident,kind,body) VALUES (?,?,?)',(incident,kind,canonical(body)))

    def save_version(self,body,parent):
        vid=digest({'body':body,'parent':parent})
        self.db.execute('INSERT OR IGNORE INTO versions VALUES (?,?,?)',(vid,canonical(body),parent))
        return vid

    def body(self,vid):
        row=self.db.execute('SELECT body FROM versions WHERE id=?',(vid,)).fetchone()
        require(row is not None,'version missing')
        return json.loads(row[0])

    def ingest(self,event):
        require(isinstance(event,dict) and set(event)=={'case_id','input','expected','evidence_ref'},'invalid incident')
        require(all(isinstance(event[k],str) and event[k].strip() and len(event[k])<=8000 for k in event),'invalid incident field')
        require(re.fullmatch(r'[a-zA-Z0-9_.-]{1,100}',event['case_id']) is not None,'invalid case id')
        require(event['evidence_ref'].startswith('local:'),'local redacted evidence reference required')
        with self.transaction():
            return self.enqueue(event)

    def enqueue(self,event):
        # Called inside a transaction after validating event fields.
        eid=digest(event)
        prior=self.db.execute('SELECT body FROM regressions WHERE id=?',(event['case_id'],)).fetchone()
        require(not prior or all(json.loads(prior[0])[k]==event[k] for k in ('input','expected')),'regression case id collision')
        self.db.execute('INSERT OR IGNORE INTO regressions VALUES (?,?)',(event['case_id'],canonical(event)))
        cur=self.db.execute('INSERT OR IGNORE INTO incidents VALUES (?,?,?)',(eid,canonical(event),'queued'))
        if cur.rowcount: self.log(eid,'ingested',{'case_id':event['case_id']})
        return eid

    def invoke(self,role,request):
        result=self.adapter(self.policy[role],request,self.timeout)
        require(isinstance(result,dict),'invalid adapter result')
        return result

    def combined(self,body):
        return {**self.fixed,**body}

    def evaluate(self,body,cases,phase):
        full=self.combined(body)
        request={'bundle':full,'bundle_digest':digest(full),'cases':cases,'phase':phase}
        result=self.invoke('evaluator',request)
        require(result.get('bundle_digest')==request['bundle_digest'],'evaluation digest mismatch')
        scores=result.get('cases')
        require(isinstance(scores,dict) and set(scores)=={x['case_id'] for x in cases},'incomplete evaluation')
        require(all(type(v) is bool for v in scores.values()),'invalid evaluation result')
        require(isinstance(result.get('evidence_ref'),str) and result['evidence_ref'].startswith('local:'),'evaluation evidence missing')
        return scores,result['evidence_ref']

    def step(self):
        # Serial transaction prevents two workers from promoting competing candidates.
        with self.transaction():
            row=self.db.execute("SELECT id,body FROM incidents WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
            if not row: return 'idle'
            eid,event_json=row; event=json.loads(event_json); target=event['case_id']
            base_id=self.meta('active'); base=self.body(base_id)
            cases=[json.loads(r[0]) for r in self.db.execute('SELECT body FROM regressions ORDER BY id')]
            try:
                baseline,ref=self.evaluate(base,cases,'baseline')
                self.log(eid,'baseline',{'version':base_id,'scores':baseline,'evidence_ref':ref})
            except Exception as exc:
                return self.finish(eid,'blocked',type(exc).__name__)
            if baseline[target]: return self.finish(eid,'already_passes','target failure not reproduced')
            failures=[]; seen=set()
            for attempt in range(1,self.max_attempts+1):
                try:
                    proposal=self.invoke('proposer',{'incident':event,'baseline':base,'fixed_context':self.fixed,'prior_failures':failures,'attempt':attempt})
                    edits=proposal.get('edits')
                    require(isinstance(edits,dict) and edits and set(edits)<=self.paths,'outside allowed scope')
                    require(all(isinstance(v,str) and 0<len(v.encode())<=100_000 for v in edits.values()),'invalid edits')
                    candidate={**base,**edits}; cd=digest(candidate)
                    require(cd!=digest(base) and cd not in seen,'unchanged or duplicate candidate'); seen.add(cd)
                    cid=self.save_version(candidate,base_id)
                    self.log(eid,'candidate',{'attempt':attempt,'version':cid})
                    scores,ref=self.evaluate(candidate,cases,'candidate')
                    self.log(eid,'evaluation',{'version':cid,'scores':scores,'evidence_ref':ref})
                    require(scores[target],'target regression still fails')
                    require(all(not passed or scores[k] for k,passed in baseline.items()),'historical regression')
                    # Reviewer sees frozen bundles/case results, not proposer reasoning. Its actual isolation is an operator trust boundary.
                    review_digest=digest(self.combined(candidate))
                    review=self.invoke('reviewer',{'baseline':self.combined(base),'candidate':self.combined(candidate),'bundle_digest':review_digest,'incident':event,'baseline_scores':baseline,'candidate_scores':scores})
                    require(review.get('bundle_digest')==review_digest and review.get('approved') is True and isinstance(review.get('evidence_ref'),str) and review['evidence_ref'].startswith('local:'),'independent review not approved')
                    self.log(eid,'review',{'version':cid,'evidence_ref':review['evidence_ref']})
                    confirm,ref=self.evaluate(candidate,cases,'confirmation')
                    self.log(eid,'confirmation',{'version':cid,'scores':confirm,'evidence_ref':ref})
                    require(all(not passed or confirm[k] for k,passed in scores.items()),'confirmation regression')
                    self.set_meta('active',cid)
                    self.log(eid,'promoted',{'from':base_id,'to':cid})
                    return self.finish(eid,'promoted','local bundle only')
                except Exception as exc:
                    reason=str(exc) if isinstance(exc,Rejected) else type(exc).__name__
                    failures.append(reason); self.log(eid,'rejected',{'attempt':attempt,'reason':reason})
            return self.finish(eid,'blocked','retry budget exhausted')

    def finish(self,eid,status,reason):
        self.db.execute('UPDATE incidents SET status=? WHERE id=?',(status,eid))
        self.log(eid,status,{'reason':reason}); return status

    def run_task(self,event):
        # This read-only entry point consumes the active bundle. Operator-authored criteria
        # are withheld from the solver by the adapter. Only evaluated failures are queued.
        require(isinstance(event,dict) and set(event)=={'case_id','input','expected','evidence_ref'},'invalid task')
        require(all(isinstance(v,str) and v.strip() and len(v)<=8000 for v in event.values()),'invalid task field')
        require(re.fullmatch(r'[a-zA-Z0-9_.-]{1,100}',event['case_id']) is not None and event['evidence_ref'].startswith('local:'),'invalid task scope')
        active=self.export(); body=self.combined(active['bundle']); key=event['case_id']
        request={'bundle':body,'bundle_digest':digest(body),'cases':[event],'phase':'task'}
        result=self.invoke('evaluator',request)
        require(result.get('bundle_digest')==request['bundle_digest'],'task digest mismatch')
        scores=result.get('cases'); answers=result.get('answers'); ref=result.get('evidence_ref')
        require(isinstance(scores,dict) and set(scores)=={key} and type(scores[key]) is bool,'invalid task verdict')
        require(isinstance(answers,dict) and isinstance(answers.get(key),str),'task answer missing')
        require(isinstance(ref,str) and ref.startswith('local:'),'task evidence missing')
        # Keep successful cases too; future candidates must preserve them. The original
        # task evidence stays in the journal, while the regression criteria remain frozen.
        with self.transaction():
            prior=self.db.execute('SELECT body FROM regressions WHERE id=?',(key,)).fetchone()
            require(not prior or all(json.loads(prior[0])[k]==event[k] for k in ('input','expected')),'regression case id collision')
            self.db.execute('INSERT OR IGNORE INTO regressions VALUES (?,?)',(key,canonical(event)))
            self.log(None,'task_evaluated',{'case_id':key,'version':active['version'],'passed':scores[key],'evidence_ref':ref,'source_ref':event['evidence_ref']})
            incident=None if scores[key] else self.enqueue(dict(event,evidence_ref=ref))
        return {'version':active['version'],'answer':answers[key],'passed':scores[key],'evidence_ref':ref,'queued_incident':incident}

    def verify(self):
        # Recheck previously confirmed successes. Roll back only if the parent
        # demonstrates improvement and preserves every currently passing case.
        with self.transaction():
            active=self.meta('active'); parent=self.db.execute('SELECT parent FROM versions WHERE id=?',(active,)).fetchone()[0]
            if not parent: return 'no_parent'
            prior=None
            for raw, in self.db.execute("SELECT body FROM journal WHERE kind='confirmation' ORDER BY seq DESC"):
                entry=json.loads(raw)
                if entry.get('version')==active:
                    prior=entry['scores']; break
            if prior is None: return 'unverified'
            cases=[json.loads(r[0]) for r in self.db.execute('SELECT body FROM regressions ORDER BY id')]
            try:
                scores,ref=self.evaluate(self.body(active),cases,'health')
                self.log(None,'health',{'version':active,'scores':scores,'evidence_ref':ref})
                lost={k for k,v in prior.items() if v and not scores.get(k,False)}
                if not lost: return 'healthy'
                repeat,ref=self.evaluate(self.body(active),cases,'health_confirmation')
                lost={k for k in lost if not repeat.get(k,False)}
                if not lost: return 'inconclusive'
                earlier,earlier_ref=self.evaluate(self.body(parent),cases,'rollback_candidate')
                self.log(None,'health_comparison',{'version':active,'lost':sorted(lost),'current_scores':repeat,'parent_scores':earlier,'evidence_ref':ref,'parent_evidence_ref':earlier_ref})
                for case in cases:
                    if case['case_id'] in lost: self.enqueue(dict(case,evidence_ref=ref))
                if all(earlier[k] for k in lost) and all(not v or earlier[k] for k,v in repeat.items()):
                    self.set_meta('active',parent); self.log(None,'auto_rollback',{'from':active,'to':parent,'lost':sorted(lost)})
                    return 'rolled_back'
                return 'degraded'
            except Exception as exc:
                self.log(None,'health_blocked',{'version':active,'reason':type(exc).__name__}); return 'blocked'

    def rollback(self):
        with self.transaction():
            active=self.meta('active')
            parent=self.db.execute('SELECT parent FROM versions WHERE id=?',(active,)).fetchone()[0]
            require(parent is not None,'no prior version')
            self.set_meta('active',parent); self.log(None,'rollback',{'from':active,'to':parent})
            return parent

    def status(self):
        return {'active':self.meta('active'),'incidents':dict(self.db.execute('SELECT status,count(*) FROM incidents GROUP BY status')),'regressions':self.db.execute('SELECT count(*) FROM regressions').fetchone()[0]}

    def export(self):
        vid=self.meta('active'); return {'version':vid,'bundle':self.body(vid)}


def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--state',required=True); parser.add_argument('--policy',required=True)
    parser.add_argument('action',choices=['init','ingest','step','watch','run','verify','export','status','rollback']); parser.add_argument('--input'); parser.add_argument('--interval',type=int,default=60); parser.add_argument('--verify-every',type=int,default=0)
    a=parser.parse_args(); load=lambda p:json.loads(Path(p).read_text(encoding='utf-8'))
    ctl=RSI(a.state,load(a.policy),load(a.input) if a.action=='init' and a.input else None)
    if a.action=='ingest': print(ctl.ingest(load(a.input)))
    elif a.action=='step': print(ctl.step())
    elif a.action=='run': print(canonical(ctl.run_task(load(a.input))))
    elif a.action=='verify': print(ctl.verify())
    elif a.action=='watch':
        require(1<=a.interval<=3600 and 0<=a.verify_every<=10000,'invalid interval')
        ticks=0
        while True:
            print(ctl.step(),flush=True); ticks+=1
            if a.verify_every and ticks%a.verify_every==0: print(ctl.verify(),flush=True)
            time.sleep(a.interval)
    elif a.action=='export': print(canonical(ctl.export()))
    elif a.action=='status': print(canonical(ctl.status()))
    elif a.action=='rollback': print(ctl.rollback())
    else: print(ctl.meta('active'))

if __name__=='__main__': main()
