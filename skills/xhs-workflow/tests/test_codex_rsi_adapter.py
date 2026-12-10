import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1] / 'scripts'
class AdapterTests(unittest.TestCase):
    def test_structured_cli_integration(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); mock=root/'codex'
            mock.write_text('#!'+sys.executable+'\n'+'''import json,sys
from pathlib import Path
args=sys.argv; prompt=sys.stdin.read(); schema=json.loads(Path(args[args.index('--output-schema')+1]).read_text()); out=Path(args[args.index('--output-last-message')+1]); keys=schema['properties']
assert '--sandbox' in args and args[args.index('--sandbox')+1]=='read-only'
if 'answer' in keys:
    assert 'expected' not in json.loads(prompt.split('\\n')[-1]); value={'answer':'unknown'}
elif 'passed' in keys: value={'passed':True,'reason':'fixture'}
elif 'approved' in keys: value={'approved':True,'reason':'fixture'}
else: value={'edits':[{'path':'skills/xhs-content-review/SKILL.md','content':'fixture'}]}
out.write_text(json.dumps(value))
''',encoding='utf-8');mock.chmod(0o700)
            req={'bundle_digest':'hash','bundle':{'test':'rule'},'cases':[{'case_id':'x','input':'question','expected':'unknown'}]}
            for role in ['propose','evaluate','review']:
                r=subprocess.run([sys.executable,str(ROOT/'codex_rsi_adapter.py'),role,'--codex',str(mock),'--evidence-dir',str(root/'evidence')],input=json.dumps(req),text=True,capture_output=True,check=True)
                out=json.loads(r.stdout); evidence=Path(out['evidence_ref'][6:]); self.assertTrue(evidence.is_file()); self.assertEqual(evidence.stat().st_mode & 0o777,0o600)
                if role=='evaluate': self.assertEqual(out['cases'],{'x':True});self.assertEqual(len(json.loads(evidence.read_text())['records']),2)
                if role=='review': self.assertTrue(out['approved'])
                if role=='propose': self.assertIn('skills/xhs-content-review/SKILL.md',out['edits'])

if __name__=='__main__': unittest.main()
