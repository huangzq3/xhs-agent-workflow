import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from rsi_controller import RSI, Rejected

P='skills/xhs-content-review/SKILL.md'
POLICY={'allowed_paths':[P], 'proposer':['proposer'], 'evaluator':['evaluator'], 'reviewer':['reviewer'], 'max_attempts':3}

def event(case,expected):
    return {'case_id':case,'input':'redacted example','expected':expected,'evidence_ref':'local:fixture'}

class FakeAdapters:
    def __init__(self, edits):
        self.edits=iter(edits); self.approved=True; self.bad_digest=False
    def __call__(self,argv,req,timeout):
        if argv[0]=='proposer': return {'edits':next(self.edits)}
        if argv[0]=='evaluator':
            return {'bundle_digest':'bad' if self.bad_digest else req['bundle_digest'], 'cases':{c['case_id']:c['expected'] in req['bundle'][P] for c in req['cases']},'evidence_ref':'local:synthetic-eval','answers':{c['case_id']:req['bundle'][P] for c in req['cases']}}
        return {'bundle_digest':req['bundle_digest'],'approved':self.approved,'evidence_ref':'local:synthetic-review'}

class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'state.db'
    def ctl(self,edits,seed='existing rule'):
        a=FakeAdapters(edits); c=RSI(self.path,POLICY,{P:seed},a); self.addCleanup(c.db.close); return c,a
    def test_retry_promote_learn_and_rollback(self):
        c,a=self.ctl([{P:'existing rule'}, {P:'existing rule; unknown is not absent'}, {P:'cross account prohibited'}, {P:'existing rule; unknown is not absent; cross account prohibited'}])
        original=c.export()['version']; i=c.ingest(event('missing','unknown is not absent'))
        self.assertEqual(c.ingest(event('missing','unknown is not absent')),i)
        self.assertEqual(c.step(),'promoted'); first=c.export()['version']; self.assertNotEqual(original,first)
        c.ingest(event('scope','cross account prohibited')); self.assertEqual(c.step(),'promoted')
        self.assertIn('unknown is not absent',c.export()['bundle'][P]); self.assertEqual(c.step(),'idle')
        self.assertEqual(c.rollback(),first); self.assertEqual(c.rollback(),original)
        logs=[r[0] for r in c.db.execute('SELECT kind FROM journal')]; self.assertIn('rejected',logs); self.assertIn('promoted',logs)
    def test_policy_violation_and_budget(self):
        c,a=self.ctl([{'skills/xhs-workflow/SKILL.md':'unsafe'},{P:'bad'},{P:'also bad'}]); original=c.export()
        c.ingest(event('missing','unknown is not absent')); self.assertEqual(c.step(),'blocked'); self.assertEqual(c.export(),original)
        self.assertEqual(c.db.execute("SELECT count(*) FROM journal WHERE kind='rejected'").fetchone()[0],3)
    def test_reviewer_veto(self):
        c,a=self.ctl([{P:'fix'},{P:'fix v2'},{P:'fix v3'}]); a.approved=False; old=c.export()
        c.ingest(event('case','fix')); self.assertEqual(c.step(),'blocked'); self.assertEqual(c.export(),old)
    def test_evidence_binding(self):
        c,a=self.ctl([{P:'fix'}]); a.bad_digest=True
        c.ingest(event('case','fix')); self.assertEqual(c.step(),'blocked')
    def test_persistence_and_policy_lock(self):
        c,a=self.ctl([{P:'fix'}]); c.ingest(event('case','fix')); self.assertEqual(c.step(),'promoted')
        other=RSI(self.path,POLICY,adapter=a); self.addCleanup(other.db.close); self.assertEqual(c.export(),other.export())
        with self.assertRaises(Rejected): RSI(self.path,dict(POLICY,max_attempts=4),adapter=a)
    def test_already_passes(self):
        c,a=self.ctl([]); c.ingest(event('case','existing')); self.assertEqual(c.step(),'already_passes')
    def test_live_task_automatically_queues_and_consumes_revision(self):
        c,a=self.ctl([{P:'existing rule; fixed'}]); task=event('task','fixed')
        first=c.run_task(task); self.assertFalse(first['passed']); self.assertTrue(first['queued_incident'])
        self.assertEqual(c.step(),'promoted'); second=c.run_task(task)
        self.assertTrue(second['passed']); self.assertIn('fixed',second['answer']); self.assertIsNone(second['queued_incident'])
        self.assertNotEqual(first['version'],second['version']); self.assertEqual(c.status()['regressions'],1)
    def test_fixed_context_cannot_be_edited(self):
        fixed='skills/xhs-workflow/SKILL.md'; policy=dict(POLICY,fixed_context={fixed:'protected'})
        a=FakeAdapters([{fixed:'weaken'},{P:'fix'}]); c=RSI(self.path,policy,{P:'existing'},a); self.addCleanup(c.db.close)
        c.ingest(event('case','fix')); self.assertEqual(c.step(),'promoted'); self.assertNotIn(fixed,c.export()['bundle']); self.assertEqual(c.combined(c.export()['bundle'])[fixed],'protected')
    def test_verified_health_rollback(self):
        c,a=self.ctl([{P:'existing rule; fix'}]); original=c.export()['version']
        c.ingest(event('old','existing')); self.assertEqual(c.step(),'already_passes')
        c.ingest(event('new','fix')); self.assertEqual(c.step(),'promoted')
        def degraded(argv,req,timeout):
            result=a(argv,req,timeout)
            if argv[0]=='evaluator' and req.get('phase') in ('health','health_confirmation'):
                result['cases']={k:False for k in result['cases']}
            if argv[0]=='evaluator' and req.get('phase')=='rollback_candidate':
                result['cases']={k:True for k in result['cases']}
            return result
        c.adapter=degraded; self.assertEqual(c.verify(),'rolled_back'); self.assertEqual(c.export()['version'],original)
    def test_case_collision(self):
        c,a=self.ctl([]); c.ingest(event('case','existing'))
        with self.assertRaises(Rejected): c.ingest(event('case','different'))

if __name__=='__main__': unittest.main()
