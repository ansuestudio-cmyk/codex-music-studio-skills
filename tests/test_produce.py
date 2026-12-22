"""Bounded full-chain orchestration. No VST loading."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

ROOT = Path(__file__).resolve().parents[1]/'skills/daw-mixer/scripts'
with patch.object(sys,'path',[str(ROOT)]+sys.path):
    import produce


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out=self.home/'output'
        self.sr=48000
        t=np.arange(4*self.sr)/self.sr
        x=.2*np.sin(2*np.pi*85*t)
        y=-.5*x*(t>2.)
        z=.1*np.sin(2*np.pi*880*t)
        self.plan=self.home/'plan.json'
        rows=[]
        for name,samples in zip(('A','B','C'),(x,y,z)):
            wavfile.write(self.home/(name+'.wav'),self.sr,np.column_stack((samples,-samples)).astype('float32'))
            rows.append(dict(id=name,file=name+'.wav'))
        self.data=dict(stems=rows)
        self.plan.write_text(json.dumps(self.data))

    def test_antiphase_and_relative_level_with_shared_gain(self):
        with patch.object(produce.subprocess,'run',side_effect=AssertionError):
            self.assertEqual(produce.run('listen',self.plan,self.out)['stage'],'listen_only')
        report=json.loads((self.out/'listen/report.json').read_bytes())
        low=report['pairs'][0]
        self.assertEqual(low['parts'],['A','B'])
        self.assertGreater(low['center_s'],2.)
        self.assertAlmostEqual(low['levels_dbfs'][1]-low['levels_dbfs'][0],-6.02,places=1)
        self.assertLess(low['sum_check']['min_delta']['delta_db'],-6)
        sr,x=wavfile.read(self.out/'listen'/low['file'])
        self.assertEqual(sr,44100)
        self.assertEqual(len(x),round(9.6*sr))
        a,b,c=[x[round(t*sr):round((t+3)*sr)].astype(float) for t in (0,3.3,6.6)]
        np.testing.assert_allclose(c,a+b,atol=2.)
        np.testing.assert_array_equal(a[:,0],-a[:,1])

    def test_missing_master_and_duplicate_or_changed_input_do_not_pass(self):
        with self.assertRaisesRegex(ValueError,'母带'):
            produce.run('render',self.plan,self.out)
        self.data['stems'][0]['file']='B.wav'
        self.plan.write_text(json.dumps(self.data))
        with self.assertRaisesRegex(ValueError,'重复'):
            produce.run('listen',self.plan,self.out)
        self.assertEqual(json.loads((self.out/'progress.json').read_bytes())['stage'],'incomplete')
        with self.assertRaisesRegex(ValueError,'覆盖'):
            produce.run('listen',self.plan,self.out)

    def test_render_failure_keeps_diagnostic_evidence(self):
        self.data.update(master=[dict(effect='max')])
        self.plan.write_text(json.dumps(self.data))
        proc=subprocess.CompletedProcess([],1,b'',b'load error')
        with patch.object(produce.subprocess,'run',return_value=proc), self.assertRaisesRegex(ValueError,'load error'):
            produce.run('render',self.plan,self.out)
        progress=json.loads((self.out/'progress.json').read_bytes())
        self.assertTrue((self.out/progress['listen']).exists())
        self.assertFalse(progress['host_verified'])
        self.assertEqual(progress['stage'],'incomplete')
