"""Synthetic counterexamples for timeline, bypass and processor verification."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

SCRIPTS = Path(__file__).resolve().parents[1]/'skills/daw-mixer/scripts'
with patch.object(sys,'path',[str(SCRIPTS)]+sys.path):
    import delivery
    import finish


class MixGuardTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sr = 48000
        self.rng = np.random.default_rng(9941)

    def signal(self, seconds=1):
        return self.rng.normal(0,.06,(self.sr*seconds,2)).astype('float32')

    def write(self,name,x):
        path = self.root/(name+'.wav')
        wavfile.write(path,self.sr,x)
        return path

    def test_trim_and_one_local_edit_exclude_silent_padding(self):
        x = np.pad(self.signal(12),((self.sr,self.sr*4),(0,0)))
        y = x*1.7
        y[9*self.sr:9*self.sr+self.sr//10] *= .55
        c = delivery.evidence(x,y,self.sr)['coverage']
        self.assertEqual((c['active_windows'],c['changed_windows']),(12,1))
        self.assertEqual((c['first_changed_s'],c['last_changed_end_s']),(9,10))
        self.assertTrue(c['local_only'])
        self.assertAlmostEqual(c['median_scalar'],1.7,places=5)

    def test_peak_at_start_does_not_hide_late_cut_replacement_or_delay(self):
        x = self.signal(12)
        x[0] = .8
        for end,reason in [(0,'静音'),(self.signal(2),'相关过低'),
                           (np.roll(x[-2*self.sr:],127,axis=0),'错位')]:
            y = np.tanh(x*3)
            y[-2*self.sr:] = end
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError,'10 秒.*'+reason):
                delivery.evidence(x,y,self.sr)

    def test_real_one_sample_offset_with_high_zero_lag_correlation(self):
        t = np.arange(self.sr)[:,None]/self.sr
        x = np.sin(2*np.pi*t*np.array([220,330]))
        with self.assertRaisesRegex(ValueError,'1 采样.*错位'):
            delivery.evidence(x,np.roll(x,1,axis=0),self.sr)

    def test_stereo_balance_is_not_a_global_shift(self):
        phase = 2*np.pi*87*np.arange(self.sr)/self.sr
        a, b = .13*np.sin(phase), .12*np.cos(phase)
        white = self.rng.normal(size=self.sr)
        for scale in (.10,.02):
            x = np.column_stack((a+b,scale*white))
            y = np.column_stack((1.35*a+.4*b,scale*white))
            self.assertTrue(delivery.evidence(x,y,self.sr)['non_gain_change'])
            with self.assertRaisesRegex(ValueError,'约 60 采样'):
                delivery.evidence(x,np.roll(y,60,axis=0),self.sr)

    def test_stereo_master_detects_loss_even_when_limiter_changes_dynamics(self):
        x = self.signal(2)
        y = np.tanh(4*x)
        mono = np.repeat(y.mean(axis=1,keepdims=True),2,axis=1)
        for damaged in (y[:,[0,0]],y[:,[1,1]],y*[0,1],y*[1,0],mono,
                        mono+self.rng.normal(0,1e-5,mono.shape)):
            review = finish.master_check(x,damaged,self.sr)
            self.assertTrue(review['review'])
            self.assertEqual(review['stereo']['start_s'],0)
        y[self.sr:,1] = 0
        self.assertEqual(finish.master_check(x,y,self.sr)['stereo']['start_s'],1.)

    def test_native_mono_pan_and_deliberate_narrowing_do_not_trigger_stereo_loss(self):
        x = self.signal()
        y = np.tanh(4*x)
        mid = y.mean(axis=1,keepdims=True)
        for width in (.005,.2,1):
            review = finish.master_check(x,mid+width*(y-mid),self.sr)
            self.assertIsNone(review['stereo'])
            self.assertFalse(review['review'])
        mono = np.repeat(x[:,:1],2,axis=1)
        for source in (mono,mono*[1,.7]):
            review = finish.master_check(source,np.tanh(4*mono),self.sr)
            self.assertIsNone(review['stereo'])
            self.assertFalse(review['review'])

    def test_same_pcm_in_another_container_and_cropped_master_are_not_bypass(self):
        x = self.signal(2)
        mix = x*np.array([.7,1.],dtype='float32')
        master = np.tanh(mix*3)
        m = self.write('mix',mix)
        out = self.write('master',master)
        self.write('group',x[:self.sr])
        self.write('repacked',x[:self.sr].astype('float64'))
        self.write('crop',master[:self.sr])
        first = dict(tracks=['a'],file='group.wav',start_s=0,heard='left')
        for name in ('crop','repacked'):
            other = dict(first,tracks=['b'],file=name+'.wav')
            with self.subTest(file=name), self.assertRaisesRegex(ValueError,'旁路音频'):
                delivery.bypass_check(dict(bypass=[first,other]),['a','b'],self.root,m,out)

    def test_bypass_reuse_survives_quantization_but_not_a_real_quiet_edit(self):
        x = self.signal()
        a = x*[.81,1.]
        master = np.tanh(3*x)
        m, out = self.write('mix',x), self.write('master',master)
        first = dict(tracks=['a'],file=self.write('one',a).name,start_s=0,heard='a')
        second = dict(first,tracks=['b'],file='two.wav',heard='b')

        def check(b):
            self.write('two',b)
            return delivery.bypass_check(dict(bypass=[first,second]),['a','b'],self.root,m,out)

        dither = self.rng.random(a.shape)-self.rng.random(a.shape)
        for copy in (np.rint(a*32768).astype('int16'),np.rint(a*32768+dither).astype('int16'),
                     a+self.rng.normal(0,1e-7,a.shape),a*1.02,np.rint(master*32768).astype('int16')):
            with self.assertRaisesRegex(ValueError,'旁路音频'):
                check(copy)
        # Brief difference between the sparse pre-screen points. The full
        # file must be checked before treating two probes as duplicates.
        other = a.copy()
        other[1:10,1] += .0002
        self.assertEqual(len(check(other)['probes']),2)

    def test_offline_chain_requires_order_all_slots_and_wet_readback(self):
        plan = {'stems':[dict(id='a'),dict(id='b')],'return':dict(effect='neo'),
                'master':[dict(effect='eq'),dict(effect='limit')]}
        effects = []
        for stage,key in [('return','neo'),('master','eq'),('master','limit')]:
            state = self.root/(key+'.vstpreset')
            state.write_bytes(b'synthetic')
            effects.append(dict(stage=stage,effect=key,plugin=finish.fx.FX[key],requested={},
                                actual={},non_gain_change=True,state=state.name,sha256=delivery.sha(state)))
        effects[0]['actual']['dry_wet'] = dict(normalized=1.,display='100')
        delivery.check_effects(plan,effects,self.root)
        for items in (effects[:-1],effects[::-1],[dict(effects[0],actual={}),*effects[1:]]):
            with self.assertRaises(ValueError):
                delivery.check_effects(plan,items,self.root)
        effects[0]['actual']['dry_wet']['normalized'] = .5
        with self.assertRaises(ValueError):
            delivery.check_effects(plan,effects,self.root)

    @unittest.skipUnless(shutil.which('ffmpeg'),'FFmpeg unavailable')
    def test_limited_edit_needs_listening_note_only_for_the_affected_stage(self):
        # Synthetic host stubs isolate the coverage requirement. All three
        # files, the level checks, timeline and dynamics measurements are real.
        raw = self.signal(10)
        mix = np.tanh(raw*2)
        master = mix*1.15
        master[-self.sr//5:] *= .7
        paths = {k:self.write(k,v) for k,v in [('raw',raw),('mix',mix),('master',master)]}
        result = delivery.stages(paths,-1)
        row = dict(decisions='balance',routing='bus',actual_settings='gain',bypass_checked=True,
                   matched_listening='attack',original_listening='tail')
        record = dict(selection='plan.json',receipt='receipt.json',seal='seal.json',transport='run.json',
                      preview_stage='mix',project_sha256='test',release='master.wav',ceiling_dbtp=-1,
                      raw='raw.wav',mix='mix.wav',master='master.wav',mix_evidence=row,master_evidence=dict(row))
        finish.save(self.root/'plan.json',dict(project='test.project',tracks=[dict(name='piano')]))
        for file in ('receipt','seal','run'):
            finish.save(self.root/(file+'.json'),dict(host='test',project_sha256='test'))
        check = dict(result='evidence_consistent',project_sha256='test',preview_sha256=delivery.sha(paths['mix']))
        path = self.root/'delivery.json'
        with patch.object(delivery,'stages',return_value=result), \
             patch.object(delivery.selection,'verify',return_value=check), \
             patch.object(delivery.transport,'verify',return_value=dict(result='record_complete')):
            finish.save(path,record)
            with self.assertRaisesRegex(ValueError,'master_evidence.*coverage_review'):
                delivery.verify(path)
            record['master_evidence']['coverage_review'] = '只收尾句 9.8 秒过强的重音，主句动态保留'
            finish.save(path,record)
            self.assertEqual(delivery.verify(path)['result'],'records_consistent')
