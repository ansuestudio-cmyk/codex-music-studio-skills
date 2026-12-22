"""Deterministic search and signal-path checks. No live VST plug-in needed."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import subprocess
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]/'skills'/'daw-synthesis'
with patch.object(sys,'path',[str(ROOT/'scripts')]+sys.path):
    import synth
    from search import minimize, unit


class SearchTests(unittest.TestCase):
    def test_converges_across_two_parameters(self):
        def loss(x):
            return (x['time']-.234)**2 + 4*(x['cutoff']-.72)**2
        args = loss, {'time':[.1,.4],'cutoff':[.51,.97]}, {'time':.39}, 80
        best, history = minimize(*args)
        self.assertEqual((best, history),minimize(*args))
        self.assertLess(best['distance'],.0001)
        self.assertEqual(history[0]['settings']['time'],.39)
        self.assertEqual(len(history),80)
        for row in history:
            self.assertTrue(.1<=row['settings']['time']<=.4)
            self.assertTrue(.51<=row['settings']['cutoff']<=.97)

    def test_silent_and_invalid_candidates(self):
        best, history = minimize(lambda v: v['x'] if v['x']>.24 else None,{'x':[0,1]}, {}, 70)
        self.assertGreater(best['distance'],.24)
        self.assertLess(best['distance'],.255)
        self.assertTrue(any(row['distance'] is None for row in history))
        with self.assertRaises(ValueError):
            minimize(lambda _: float('nan'), {'x':[0,1]}, {}, 16)

    def test_invalid_values_cannot_reach_plugin(self):
        upper, trials = minimize(lambda v: 1-v['knob'], {'knob':[.03,.29]}, {'knob':.29}, 12)
        self.assertEqual(upper['settings']['knob'], .29)
        self.assertTrue(all(.03 <= r['settings']['knob'] <= .29 for r in trials))
        for x in (False, float('inf'), -.1, 1.01, float('nan'), '50%'):
            with self.assertRaises(ValueError):
                unit(x)
        for bounds, initial in (({'x':[.7,.2]},{}), ({'x':[0,.3]},{'x':.8}),
                                ({'x':[0,1]},{'y':.4}), ({},{})):
            with self.assertRaises(ValueError):
                minimize(None,bounds,initial,32)

    def test_no_legacy_state_or_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)
            (p/'file.fxp').touch()
            plan = p/'plan.json'
            plan.write_text('{"synth":"serum","preset":"file.fxp"}')
            with self.assertRaises(ValueError):
                synth.read_plan(plan)
            r = subprocess.run([sys.executable,'-IB',ROOT/'scripts/synth.py','fit',plan,'--out',p],capture_output=True)
            self.assertEqual(r.returncode,1)
            self.assertIn('覆盖', json.loads(r.stdout)['error'])

    def test_seed_examples(self):
        for engine in ('serum','vital'):
            spec = synth.read_plan(ROOT/'references'/f'{engine}.json')
            self.assertEqual(spec['synth'],engine)
            self.assertTrue(set(spec['fixed']).isdisjoint(spec['search']))
            self.assertEqual(spec['check'][0]['key'],67)
            self.assertEqual(len(synth.validate(spec['search'],spec['initial'])),6)


def tone(key,tau):
    t=np.maximum(np.arange(synth.SR)/synth.SR-.04,0)
    x=.2*np.sin(2*np.pi*440*2**((key-69)/12)*t)*np.exp(-t/tau)
    return np.column_stack([x,x])


class SignalTests(unittest.TestCase):
    def test_reset_before_recall_and_flush(self):
        log=[]
        class Stub:
            def reset(self):
                log.append('reset')
            @property
            def preset_data(self):
                return b''
            @preset_data.setter
            def preset_data(self,data):
                log.append(data)
            def __call__(self, events, **kwargs):
                self_test.assertFalse(kwargs['reset'])
                log.append(events)
                return np.zeros((2,400),dtype='float32')
        self_test=self
        v=synth.Instrument.__new__(synth.Instrument)
        v.plugin,v.base=Stub(),b'patch'
        self.assertEqual(v.play({},['probe'],.5).shape,(400,2))
        self.assertEqual(log,['reset',b'patch',[],['probe']])

    def test_duplicate_holdout_is_rejected(self):
        def make(digest,start):
            return dict(info=dict(file='test.wav',seconds=.6,start=start),digest=digest)
        for ref, other in [(make('a',0),make('a',1)), (make('a',0),make('b',.4))]:
            with patch.object(synth,'probe',side_effect=[ref,other]),self.assertRaises(ValueError):
                synth.examples(dict(fit=[{}],check=[{}]),Path('.'))

    def test_validation_never_guides_search_and_saved_state_is_winner(self):
        class Model:
            def __init__(self,engine,preset=None):
                self.plugin=self
                self.reload=bool(preset)
                self.value=float(preset.read_bytes()) if preset else 0.
            def param(self,key):
                return SimpleNamespace(raw_value=self.value)
            @property
            def preset_data(self):
                return str(self.value).encode()
            def describe(self,values):
                return {'Decay':{'raw':self.value}}
            def play(self,values,events,duration):
                if 'Decay' in values:
                    self.value=values['Decay']
                seen.append((self.reload,events,self.value))
                return tone(events,self.value)
        def signal(key,tau):
            x=tone(key,tau)
            return dict(events=key,duration=1.,audio=x,target=synth.features(x),
                        info=dict(key=key,velocity=80))
        options={'synth':'vital','fixed':{},'search':{'Decay':[.03,.7]},'budget':32}
        seen=[]
        with tempfile.TemporaryDirectory() as tmp,patch.object(synth,'Instrument',Model), \
                patch.object(synth,'examples',return_value=([signal(60,.105)],[signal(67,.105)])), \
                patch.object(synth,'export',return_value={'issues':[]}):
            out=Path(tmp)
            result=synth.fit_patch(options,out,out)
            self.assertTrue(all(key==60 for _,key,_ in seen[:32]))
            self.assertEqual([key for fresh,key,_ in seen if fresh],[60,67])
            history=json.loads((out/'trials.json').read_bytes())
            saved=float((out/'candidate.vstpreset').read_bytes())
            self.assertEqual(saved,min(history,key=lambda r:r['distance'])['settings']['Decay'])
            self.assertEqual(result['issues'],[])
            self.assertEqual(result['decision'],'audition')
            self.assertEqual(synth.read_plan(out/'recall.json')['preset'],out/'candidate.vstpreset')
            self.assertEqual(synth.read_plan(out/'baseline.json')['fixed'],history[0]['settings'])
            for item in result['comparisons']:
                self.assertLess(item['after'],item['before'])
                self.assertEqual(item['reload'],0.)


class MatchingTests(unittest.TestCase):
    def profile(self, x):
        return synth.matching.profile(x,synth.SR)

    def test_gain_invariance_and_same_take_velocity_response(self):
        x = tone(60,.15)
        quiet, loud = self.profile(.25*x), self.profile(x)
        self.assertLess(synth.matching.score(quiet,loud), 1e-10)
        items = [dict(info=dict(file='one.wav',key=60,hold=.55,start=start,seconds=1,velocity=v),target=t)
                 for start,v,t in [(0,100,loud), (1,45,quiet)]]
        loss = synth.matching.evaluate(items,[loud,loud])
        self.assertGreater(loss['distance'], .1)
        self.assertAlmostEqual(loss['velocity_pairs'][0]['error_db'],12.04,places=2)
        self.assertLess(synth.matching.evaluate(items,[quiet,self.profile(x/16)])['distance'], 1e-10)
        for edit in [dict(file='separate.wav'),dict(hold=.4),dict(start=.2),dict(key=62)]:
            other = dict(items[1], info={**items[1]['info'],**edit})
            self.assertFalse(synth.matching.evaluate([items[0],other],[loud,loud])['velocity_pairs'])

    def test_no_approval_on_regression_hidden_in_a_better_mean(self):
        target = self.profile(tone(60,.15))
        ref = dict(target=target,info={})
        start = [(None,self.profile(tone(60,.65))), (None,target)]
        worse = [(None,target), (None,self.profile(tone(60,.18)))]
        issues = []
        decision, report = synth.review([ref,ref],[],start,worse,issues)
        self.assertLess(report['fit']['after']['distance'],report['fit']['before']['distance'])
        self.assertEqual(decision,'keep_baseline')
        self.assertTrue(any('fit2' in warning for warning in issues))
        decision, _ = synth.review([ref],[ref],start,worse,[])
        self.assertEqual(decision,'keep_baseline')

    def test_attacks_and_later_filter_changes_are_distinct(self):
        ref = tone(60,.5)
        baseline = self.profile(ref)
        for at in (.04,.55):
            changed = ref.copy()
            section = slice(round(at*synth.SR),round((at+.025)*synth.SR))
            changed[section] += tone(84,.5)[section]
            result = synth.matching.comparison(baseline,self.profile(changed))
            self.assertAlmostEqual(result['motion']['peak_delta_ms'],1000*(at-.04),delta=30)
            if at < .1:
                self.assertGreater(result['motion']['attack'],.1)
            else:
                self.assertLess(result['motion']['attack'],.01)
