"""Offline chain checks. Unit tests never load a commercial plug-in."""
from pathlib import Path
import copy
import json
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

MIXER = Path(__file__).resolve().parents[1]/'skills/daw-mixer'
with patch.object(sys,'path',[str(MIXER/'scripts')]+sys.path):
    import finish


def example():
    return dict(stems=[dict(id='lead',file='a.wav',gain_db=3,pan=.25,send_db=-15),
                       dict(id='bass',file='b.wav',gain_db=-3)],
                master=[dict(effect='max',settings=dict(max_input_gain_db=4))],
                tail_s=.5, **{'return':dict(effect='neo')})


class FinishTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plan = self.root/'plan.json'
        self.plan.write_text(json.dumps(example()),encoding='utf-8')
        self.sr = 48000
        t = np.arange(self.sr)/self.sr
        self.a = (.16*np.sin(2*np.pi*392*t)).astype(np.float32)
        self.b = (.14*np.sin(2*np.pi*110*t)).astype(np.float32)
        wavfile.write(self.root/'a.wav',self.sr,self.a)
        wavfile.write(self.root/'b.wav',self.sr,self.b)

    def test_only_one_final_limiter_and_a_separate_wet_return(self):
        plan = example()
        finish.validate(plan)
        for edit in (
            lambda p: p['master'].append({'effect':'limit'}),
            lambda p: p['master'].clear(),
            lambda p: p['stems'][0].update(fx=[dict(effect='limit')]),
            lambda p: p['return'].update(settings={'dry_wet':30}),
            lambda p: p['return'].update(settings={'global_bypass':True}),
            lambda p: p.pop('return'),
            lambda p: p['stems'][0].pop('send_db'),
            lambda p: p['stems'][0].update(pan=float('nan')),
            lambda p: p['stems'][0].update(id='bass'),
            lambda p: p.update(ceiling_dbtp=1),
        ):
            case = copy.deepcopy(plan)
            edit(case)
            with self.assertRaises(ValueError):
                finish.validate(case)

    def test_before_and_after_excludes_gain_and_polarity(self):
        x = np.column_stack((self.a,self.b))
        for scale in (1.,-1.,3.33,.03):
            self.assertFalse(finish.change(x,x*scale)['non_gain_change'])
        self.assertTrue(finish.change(x,finish.trim_pan(x,0,.5))['non_gain_change'])
        self.assertTrue(finish.change(x,np.tanh(14*x))['non_gain_change'])

    def test_independent_static_balance_and_target_time(self):
        x = np.column_stack((self.a,self.b))
        y = x.copy()
        y[self.sr//2:] *= .5
        result = finish.stem_change(x,y,self.sr)
        self.assertEqual(result['listen']['start_s'],.5)
        self.assertTrue(result['non_gain_change'])
        self.assertNotIn('listen',finish.stem_change(x,x,self.sr))
        stems = [dict(change=finish.stem_change(x,x*g,self.sr)) for g in (.5,1)]
        rows = [dict(gain_db=-6.02),{}]
        self.assertFalse(finish.review_mix(stems,[],rows)[0])
        # A dead slot used to pass because the balance itself moved.
        slot = dict(stage='stem:lead',effect='eq',non_gain_change=False)
        self.assertIn('lead',finish.review_mix(stems,[slot],rows)[0][0])

    def test_local_rides_safe_boundaries_identical_elsewhere(self):
        plan=example()
        row=plan['stems'][0]
        for points in ([], [[0,0],[.5,-1]], [[0,0],[.5,-1],[.5,0]],
                       [[0,0],[.1,-1],[.102,0]], [[0,1],[.1,2],[1,0]], [[0,0],[.2,0],[1,0]]):
            row['gain_points']=points
            with self.assertRaises(ValueError):
                finish.validate(plan)
        x=np.column_stack([self.a,self.b])
        points=row['gain_points']=[[.25,0],[.375,6],[.5,6],[.75,0]]
        finish.validate(plan)
        y=finish.ride(x,points,self.sr,len(x))
        np.testing.assert_array_equal(x[:12000],y[:12000])
        np.testing.assert_array_equal(x[36000:],y[36000:])
        np.testing.assert_allclose(y[18000:24000],x[18000:24000]*10**.3,rtol=2e-7)
        np.testing.assert_allclose(y[15000],x[15000]*10**.15,rtol=2e-7)
        with self.assertRaises(ValueError):
            finish.ride(x,points,self.sr,len(x)//2)

    def test_common_fx_and_global_reverb_do_not_prove_individual_work(self):
        x = np.column_stack((self.a,self.b))
        rows = [dict(send_db=-14)]*2
        stems = [dict(change=finish.stem_change(x,.8*x,self.sr))]*2
        self.assertTrue(finish.review_mix(stems,[],rows)[0])
        rows = [dict(fx=[dict(effect='eq')]) for _ in range(2)]
        shaped = [dict(change=finish.stem_change(x,np.tanh(x*10),self.sr))]*2
        warnings, notes = finish.review_mix(shaped,[],rows)
        self.assertTrue(warnings)
        self.assertTrue(notes)
        rows[1]['pan'] = -.3
        warnings, notes = finish.review_mix(shaped,[],rows)
        self.assertFalse(warnings)
        self.assertTrue(notes)

    def test_no_overwrite_invalid_samples_and_timebase(self):
        with self.assertRaises(FileExistsError):
            finish.render(self.plan,self.root)
        for i,(rate,data) in enumerate(((44100,self.b), (self.sr,self.b[:-1]),
                                        (self.sr,self.b*np.nan), (self.sr,self.b*0))):
            wavfile.write(self.root/'b.wav',rate,data)
            with patch.object(finish,'apply_effect',side_effect=AssertionError), self.assertRaises(ValueError):
                finish.render(self.plan,self.root/str(i))

    @unittest.skipUnless(shutil.which('ffmpeg'),'FFmpeg unavailable')
    def test_real_file_pipeline_with_mock_processors(self):
        plan=example()
        plan['stems'][0]['gain_points']=[[0,0],[.5,2],[1,0]]
        self.plan.write_text(json.dumps(plan))
        source_hash = finish.digest(self.root/'a.wav')
        seen = []
        def process(spec,x,sr,stage,out,records):
            seen.append((stage,x.copy()))
            if stage=='return':
                # A decaying response in the reverb slot. A single delayed
                # copy belongs to the discrete echo test.
                echo=np.roll(x,sr//8,axis=0)
                tail=np.arange(len(x)-sr-sr//8)
                echo[sr+sr//8:]=x[tail%2400]*np.exp(-tail/(.047*sr))[:,None]
                return echo
            return np.tanh(x*20)
        out = self.root/'done'
        with patch.object(finish,'apply_effect',side_effect=process):
            result = finish.render(self.plan,out)
        self.assertEqual(source_hash,finish.digest(self.root/'a.wav'))
        self.assertEqual([s[0] for s in seen],['return','master'])
        self.assertEqual(result['sample_rate'],self.sr)
        self.assertEqual(result['source_frames'],len(self.a))
        self.assertEqual(result['tail_frames'],self.sr//2)
        a,b = [finish.source(out/s['processed'])[1] for s in result['stems']]
        np.testing.assert_allclose(seen[0][1],a*10**(-15/20),atol=1e-7)
        wet = finish.source(out/'return.wav')[1]
        mix = finish.source(out/'mix.wav')[1]
        np.testing.assert_allclose(mix,a+b+wet,atol=1e-7)
        np.testing.assert_array_equal(seen[1][1],mix)
        self.assertLessEqual(result['stages']['master']['true_peak_dbtp'],-1)
        self.assertLess(result['master_trim_db'],0)
        for key,rec in result['stages'].items():
            self.assertEqual(rec['sha256'],finish.digest(out/rec['file']))
        self.assertTrue(all(r['non_gain_change'] for r in result['changes'].values()))
        self.assertTrue((out/result['matched']).is_file())
        self.assertTrue((out/'moves/gain-01/compare.wav').is_file())
        self.assertIn('gain_change',result['stems'][0])
        self.assertEqual({p['target'] for p in result['comparisons']},{'lead','bass','master','return'})
        self.assertTrue(all((out/p['matched']).is_file() for p in result['comparisons']))
        self.assertFalse(result['master_review']['review'])
        self.assertAlmostEqual(result['stems'][1]['change']['rms_shift_db'],-3.,places=3)
        self.assertTrue(result['passed'],result['warnings'])
