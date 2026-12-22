"""Generic synthetic regressions. Proprietary assets and benchmark keys stay out of the plug-in."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

HERE=Path(__file__).resolve().parents[1]/'skills/daw-audition/scripts'
with patch.object(sys,'path',[str(HERE)]+sys.path):
    import listen
    import listen_demo
    import listen_io
    import listen_events
    import bass_lab


class ListenTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sr=24000
        self.x=np.random.default_rng(18).normal(0,.09,self.sr).astype('float32')
        self.plan=self.root/'plan.json'
        self.a=self.root/'a.wav'
        self.b=self.root/'b.wav'
        wavfile.write(self.a,self.sr,self.x)
        self.dump(dict(a=dict(mix='a.wav'),b=dict(mix='b.wav')))
        # Avoid running a loudness subprocess on every event-only test.
        meter=patch.object(listen.compare,'measure',return_value={'mono_rms_delta_db':0.})
        self.enterContext(meter)

    def dump(self,plan):
        self.plan.write_text(json.dumps(plan),encoding='utf8')

    def run_pair(self,y):
        wavfile.write(self.b,self.sr,y)
        return listen.analyze(self.plan)

    def test_original_unchanged_and_equal_allowed(self):
        before=self.a.read_bytes()
        report=self.run_pair(self.x)
        self.assertTrue(report['sample_equal'])
        self.assertEqual(report['predictions'],[])
        self.assertEqual(self.a.read_bytes(),before)
        with self.assertRaises(FileExistsError):
            listen_io.save(self.a,report)
        with self.assertRaises(FileExistsError):
            listen.prepare(self.plan,self.root)

    def test_level_and_inversion(self):
        report=self.run_pair(-self.x)
        self.assertTrue(any('极性' in w for w in report['warnings']))
        self.assertFalse(report['predictions'])
        report=self.run_pair(self.x/2)
        self.assertEqual([p['role'] for p in report['predictions']],['gain'])
        self.assertAlmostEqual(report['predictions'][0]['value'],-6.0206,3)

    def test_no_unsubstantiated_alignment(self):
        delayed=np.r_[np.zeros(960),self.x[:-960]]
        r=self.run_pair(delayed)
        self.assertAlmostEqual(r['alignment']['offset_candidate_ms'],40)
        self.assertEqual(r['alignment']['correction_ms'],0)
        self.assertFalse(r['predictions'])
        self.dump(dict(reference_stem='click',a=dict(mix='a.wav',stems={'click':'a.wav'}),
                       b=dict(mix='b.wav',stems={'click':'b.wav'})))
        r=listen.analyze(self.plan)
        self.assertAlmostEqual(r['alignment']['correction_ms'],40)
        self.assertLess(r['relative_residual'],1.e-7)
        self.assertFalse(r['sample_equal'])

    def test_mismatched_rates(self):
        for path,sr in [(self.a,44100),(self.b,48000)]:
            wavfile.write(path,sr,.1*np.sin(2*np.pi*220*np.arange(sr)/sr))
        r=listen.analyze(self.plan)
        self.assertFalse(r['sample_equal'])
        self.assertFalse(r['predictions'])
        self.assertTrue(any('采样率' in x for x in r['warnings']))

    def test_invalid_and_empty(self):
        for y in (np.zeros(self.sr),np.ones(self.sr),np.array([]),np.r_[self.x,np.nan],np.r_[np.inf,self.x]):
            with self.assertRaises(ValueError):
                self.run_pair(y)
        for start,end in ((1,1),(-1,.6),(0,1.01),(False,.3),(0,float('inf'))):
            self.dump(dict(a=dict(mix='a.wav'),start=start,end=end))
            with self.assertRaises(ValueError):
                listen.analyze(self.plan)

    def test_boundaries_and_silence(self):
        self.dump(dict(a=dict(mix='a.wav'),start=.25,end=1.))
        r=listen.analyze(self.plan)
        self.assertEqual(r['tracks']['a']['meta']['duration_s'],.75)
        self.assertTrue(all(.25<=x['time']<1. and x['position'] is None
                            for x in r['tracks']['a']['overview']['trajectory']))
        self.assertFalse(r['predictions'])
        self.dump(dict(a=dict(mix='a.wav'),end=.1,export_delay_ms=4,b=dict(mix='a.wav')))
        with self.assertRaises(ValueError):
            listen.analyze(self.plan)

    def test_stems_opt_in(self):
        wavfile.write(self.b,self.sr,self.x*.4)
        track=dict(mix='a.wav',stems={'lead':'b.wav'},subtract=['lead'])
        self.dump(dict(a=track))
        with self.assertRaises(ValueError):
            listen_io.load(self.plan)
        track.update(linear_sum=True,common_start=True,unity_stems=True,bus_processing=False)
        self.dump(dict(a=track))
        _,t=listen_io.load(self.plan)
        np.testing.assert_allclose(t['a']['stems']['minus_lead'][:,0],self.x*.6,atol=1.e-7)
        track['stems']['lead']=dict(path='b.wav',kind='estimated')
        self.dump(dict(a=track))
        with self.assertRaises(ValueError):
            listen_io.load(self.plan)

    def test_review_blind_direction(self):
        r=self.run_pair(self.x*.5)
        out=self.root/'review'
        mapping={'mapping':{'context-1':{'version':'b'},'context-2':{'version':'a'}}}
        first=dict(received=True,encoding='wav',range_s=[0,1],mono=True,order=['context-1','context-2'],
                   observations=[dict(heard='较响',role='gain',direction='+')])
        with self.assertRaises(ValueError):
            listen.review(first,r,out)
        listen.review(first,r,out,mapping)
        self.assertIn('同向',(out/'review.md').read_text(encoding='utf8'))
        with self.assertRaises(FileExistsError):
            listen.review(first,r,out,mapping)

    def test_noise_not_bow_or_percussion(self):
        t=np.arange(self.sr)/self.sr
        body=.12*np.sin(2*np.pi*233*t)
        def state(x):
            return listen_events.texture(x[:,None],self.sr,0,dict(tempo=[]))['status']
        self.assertEqual(state(body+.14*self.x),'check_broadband')
        self.assertEqual(state(body),'no_persistent_evidence')
        self.assertEqual(state(body+self.x*(abs(t-.2)<.021)),'no_persistent_evidence')
        self.assertEqual(state(body+self.x*np.exp(-t/.04)),'no_persistent_evidence')

    def test_timing_and_combined_changes(self):
        d=self.root/'example'
        listen_demo.sketch(d)
        r=listen.analyze(d/'plan.json')
        self.assertEqual(len(r['predictions']),1)
        sn=r['predictions'][0]
        self.assertEqual(sn['role'],'snare')
        self.assertAlmostEqual(sn['value'],27,delta=1)
        self.assertAlmostEqual(sn['events'][0]['a_position']['beat'],2,delta=.01)
        self.assertTrue(all(not t['noise']['mix']['spans'] for t in r['tracks'].values()))
        spec=listen_io.read_json(d/'plan.json')
        sr,hat=wavfile.read(d/'hat.wav')
        _,mix=wavfile.read(d/'second.wav')
        modified=hat.copy()
        modified[(np.arange(len(hat))//(sr*.24)).astype(int)%2==1]*=.4
        wavfile.write(d/'hat2.wav',sr,modified)
        wavfile.write(d/'mix2.wav',sr,mix-hat+modified)
        spec['b']['mix']='mix2.wav'
        spec['b']['stems']['hat']='hat2.wav'
        listen_io.save(d/'two.json',spec)
        r=listen.analyze(d/'two.json')
        self.assertEqual({p['role'] for p in r['predictions'] if p['value']>0},{'snare','hat'})

    def test_bass_confound(self):
        with patch.object(bass_lab.audition,'balance',return_value={}):
            bass_lab.experiment(self.root/'experiment')
        for name in ['gate','release','duck']:
            r=listen.analyze(self.root/'experiment'/(name+'.json'))
            self.assertEqual([p['role'] for p in r['predictions']],['bass'])
            self.assertLess(r['predictions'][0]['value'],0)
            self.assertIn('overlap',r['tracks']['a'])
            if name=='duck':
                self.assertTrue(any('闪避' in w for w in r['warnings']))

    def test_original_and_matched(self):
        self.dump(dict(a=dict(mix='a.wav'),b=dict(mix='a.wav')))
        out=self.root/'trial'
        listen.prepare(self.plan,out)
        private=listen_io.read_json(out/'private/mapping.json')
        self.assertFalse(any('重复' in x for x in private['issues']))
        self.assertEqual(len(list((out/'audio').iterdir())),4)
        self.assertTrue(all(p.suffix=='.wav' for p in (out/'audio').iterdir()))
        for r in private['mapping'].values():
            self.assertIsNotNone(r['output_true_peak_dbtp'])
            self.assertIsNotNone(r['output_lufs_i'])
            self.assertEqual(r['source']['sample_rate'],self.sr)


    def test_noise_aware_timbre_ranking_preserves_raw(self):
        import subprocess
        sr=44100
        t=np.arange(sr)/sr
        clean=.18*np.sin(440*np.pi*t)
        noisy=clean+.014*np.random.default_rng(23).normal(size=len(t))
        wavfile.write(self.a,sr,noisy)
        wavfile.write(self.b,sr,clean)
        command=[sys.executable,'-IB',str(HERE/'timbre.py'),str(self.a),str(self.a),str(self.b)]
        protected=json.loads(subprocess.check_output([*command,'--noise-policy','auto']))
        self.assertTrue(protected['noise_guard']['weighted'])
        self.assertEqual(protected['ranked'][0]['file'],str(self.b))
        self.assertEqual(protected['ranked'][1]['raw_distance'],0.)
        keep=json.loads(subprocess.check_output([*command,'--noise-policy','intentional']))
        self.assertEqual(keep['ranked'][0]['file'],str(self.a))


    def test_noise_review_maps_chinese_and_blind_order(self):
        t=np.arange(self.sr)/self.sr
        clean=.12*np.sin(2*np.pi*233*t)
        wavfile.write(self.a,self.sr,clean+self.x*.14)
        report=self.run_pair(clean)
        metadata={'mapping':{'one':{'version':'b'},'two':{'version':'a'}}}
        first=dict(received=True,encoding='wav',range_s=[0,1],mono=True,order=['one','two'],
                   observations=[dict(heard='第二版多了一层嘶声',role='弦乐的持续底噪',direction='+')])
        listen.review(first,report,self.root/'result',metadata)
        review=(self.root/'result/review.md').read_text(encoding='utf8')
        self.assertNotIn('未获量测支持',review)
        self.assertIn('仅 A 达持续门限',review)
        self.assertIn('方向相符',review)

