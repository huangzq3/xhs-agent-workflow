import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from coverage_audit import classify, platform_comparison

SCOPE = dict(account_id='a', note_id='n', surface='pc', window_id='w')

def row(**states):
    return dict(SCOPE, checks={k: dict(state=v, evidence_ref='fixture:'+k) for k,v in states.items()})

class CoverageTests(unittest.TestCase):
    def test_cases(self):
        cases = [({}, 'unknown'),
                 ({'ui':'present','raw':'absent'}, 'collection_gap'),
                 ({'response':'present','raw':'absent'}, 'collection_gap'),
                 ({'raw':'present','normalized':'absent'}, 'normalization_loss'),
                 ({'normalized':'present','report':'absent'}, 'report_loss'),
                 ({'raw':'present','normalized':'present','report':'present'}, 'captured'),
                 ({'ui':'absent','response':'absent'}, 'unknown'),
                 ({'report':'present'}, 'unverified_lineage'),
                 ({'ui':'present'}, 'source_present_capture_unknown'),
                 ({'raw':'present'}, 'collected_downstream_unknown')]
        for states, expected in cases:
            with self.subTest(states=states):
                self.assertEqual(classify(row(**states), SCOPE), expected)
    def test_cross_account(self):
        self.assertEqual(classify(dict(row(ui='present'),account_id='b'), SCOPE), 'scope_mismatch')
    def test_cross_window(self):
        self.assertEqual(classify(dict(row(ui='present'),window_id='late'), SCOPE), 'scope_mismatch')
    def test_unreferenced_evidence(self):
        self.assertEqual(classify(dict(SCOPE,checks={'ui':{'state':'present'}}), SCOPE), 'unknown')
    def test_bounded_absence(self):
        r = dict(row(ui='absent',response='absent'),discovery_complete=True,discovery_evidence_ref='fixture:inventory')
        self.assertEqual(classify(r,SCOPE),'not_observed_in_checked_scope')
    def test_zero_is_present(self):
        r = row(ui='present',raw='absent'); r['checks']['ui']['value']=0
        self.assertEqual(classify(r,SCOPE),'collection_gap')
    def test_no_platform_inference(self):
        pc_scope = dict(SCOPE, metric_id='ctr')
        app_scope = dict(pc_scope, surface='app')
        app = dict(row(ui='present'), **app_scope)
        pc = dict(row(), **pc_scope)
        self.assertEqual(platform_comparison(app,pc,app_scope,pc_scope),'unverified')
        pc = dict(row(ui='present',raw='absent'), **pc_scope)
        self.assertEqual(platform_comparison(app,pc,app_scope,pc_scope),'both_have_evidence')
        self.assertEqual(platform_comparison(app,pc,app_scope,dict(pc_scope,account_id='b')),'unverified')
        self.assertEqual(platform_comparison(app,pc,app_scope,dict(pc_scope,metric_id='other')),'unverified')
        pc = dict(row(ui='absent',response='absent'), **pc_scope, discovery_complete=True,discovery_evidence_ref='fixture:inventory')
        self.assertEqual(platform_comparison(app,pc,app_scope,pc_scope),'difference_in_checked_scope_only')


if __name__ == '__main__':
    unittest.main()
