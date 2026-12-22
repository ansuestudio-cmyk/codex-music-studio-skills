"""Audio-stage checks. Fake host records exercise control flow, never imply a real session."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

ROOT=Path(__file__).resolve().parents[1]
with patch.object(sys,'path',[str(ROOT/'skills/daw-mixer/scripts'),str(ROOT/'tests')]+sys.path):
    import delivery
    import test_selection as fix


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        t=np.arange(44100)/44100
        noise=np.random.default_rng(742).normal(0,.008,len(t))
        self.mix=(.14*np.sin(2*np.pi*330*t)+noise+.12*np.sin(2*np.pi*140*t)).astype('float32')
        self.raw=self.mix-.06*np.sin(2*np.pi*140*t)
        self.master=np.tanh(self.mix*3)*.8

    def test_duplicate_level_polarity_and_time_shift(self):
        x=self.mix[:,None]
        for y in [x,x*.5,-x,np.roll(x,250,axis=0)]:
            with self.assertRaises(ValueError):
                delivery.evidence(x,y)

    def test_multitrack_bypass_needs_coverage_and_audio(self):
        for k,x in [('mix',self.mix),('master',self.master),('dry',self.raw[:22050]),
                    ('gain',self.mix[:22050]*.7),('other',self.raw[22050:]),
                    ('offset',np.roll(self.mix[:22050],100))]:
            wavfile.write(self.root/(k+'.wav'),44100,x.astype('float32'))
        names = ['lead','support','bass']
        def check(rows):
            return delivery.bypass_check(dict(bypass=rows),names,self.root,self.root/'mix.wav',
                                         self.root/'master.wav')
        a = dict(tracks=['lead','support'],file='dry.wav',start_s=0,heard='开头和声遮挡减轻')
        b = dict(tracks=['bass'],file='other.wav',start_s=.5,heard='低音结尾清晰')
        keep = dict(tracks=['bass'],start_s=.5,keep='后半句低音独奏，无重叠')
        self.assertEqual(len(check([a,b])['probes']),2)
        self.assertEqual(check([a,keep])['probes'][1]['keep'],keep['keep'])
        for bad in ([],[a],[dict(a,tracks=names)],[dict(keep,tracks=names)],
                    [a,dict(b,file='dry.wav')],[a,dict(b,tracks=['unknown'])],
                    [dict(a,file='gain.wav'),b],[dict(a,file='offset.wav'),b],
                    [dict(a,start_s=.8),b],[dict(a,file='master.wav'),b]):
            with self.subTest(records=bad), self.assertRaises(ValueError):
                check(bad)

    def test_subtle_dynamics_vs_trim_plus_noise(self):
        x = np.column_stack((self.mix,self.mix))
        junk = x*1.25 + np.random.default_rng(73).normal(0,.00055,x.shape)
        # Non-gain residual alone used to pass an otherwise unchanged master.
        self.assertTrue(delivery.finish.change(x,junk)['non_gain_change'])
        self.assertTrue(delivery.finish.master_check(x,junk,44100)['review'])
        self.assertTrue(delivery.finish.master_check(x,x*.8,44100)['review'])
        y = np.tile(x,(10,1))
        z = y.copy()
        z[9*44100:]*=.9
        review = delivery.finish.master_check(y,z,44100)
        self.assertFalse(review['review'])
        self.assertGreaterEqual(review['listen_s'],9)
        self.assertEqual(len(review['sections']),2)

    def test_offline_rejects_unrelated_mix_even_when_hash_updated(self):
        def write(name, samples):
            path = self.root/(name+'.wav')
            wavfile.write(path,44100,samples.astype('float32'))
            return dict(file=path.name,sha256=delivery.sha(path))
        rows = [dict(id='a',file='a.wav'),dict(id='b',file='b.wav',gain_db=-6)]
        fix.write(self.root/'recipe.json',dict(stems=rows,master=[dict(effect='limit')]))
        a,b = self.mix,self.mix[::-1].copy()
        data = dict(passed=True,source_frames=len(a),tail_frames=0,effects=[],stems=[],
                    stages=dict(raw=write('raw',a+b),mix=write('mix',a+b),master=write('master',self.master)))
        for key,x,y in [('a',a,a),('b',b,b.astype('float32')*10**(-6/20))]:
            after = write(key+'-post',y)
            data['stems'].append(dict(id=key,**write(key,x),processed=after['file'],
                                      processed_sha256=after['sha256']))
        with self.assertRaisesRegex(ValueError,'干轨加返回'):
            delivery.offline(fix.write(self.root/'report.json',data))

    def test_real_meters_and_ceiling(self):
        paths={}
        for key in ('raw','mix','master'):
            paths[key]=self.root/(key+'.wav')
            wavfile.write(paths[key],44100,getattr(self,key))
        result=delivery.stages(paths,-1.)
        self.assertTrue(result['changes']['master']['non_gain_change'])
        self.assertLess(result['stages']['master']['true_peak_dbtp'], -1)
        with self.assertRaises(ValueError):
            delivery.stages(paths,-10.)

    def test_connected_records(self):
        # Use a constructed FLP. Roll the generated MIDI edit through the real
        # selection verifier. Write all three audio stages at 44.1 kHz.
        setup=fix.SelectionTests()
        self.addCleanup(setup.doCleanups)
        setup.setUp()
        root=setup.root
        # Replace the presence-only placeholder with a readable one-note score,
        # playlist clip and labelled insert in the synthetic project.
        import struct
        event=fix.event
        note=struct.pack('<IHHIHH8B',480,0,0,480,69,0,120,0,64,0,64,80,0,0)
        part=struct.pack('<IHHIHHHHIII',0,20480,20481,960,499,0,120,64,0,0,0)
        chunk=event(193,'Piano')+event(224,note)+event(233,part)
        for name in ('Master','Piano'):
            chunk+=event(204,name)+event(236,bytes(12))+event(235,bytes([1,0]))
        old=setup.project.read_bytes()
        body=old[22:].replace(event(224,bytes([1])*24),chunk)
        setup.project.write_bytes(old[:18]+struct.pack('<I',len(body))+body)
        setup.receipt['project_sha256']=delivery.sha(setup.project)
        mapping=dict(voices=[dict(name='Piano',plugin='Pianoteq 9',preset='Grand',sources=['0@0:1'])])
        fix.write(root/'mapping.json',mapping)
        t=np.arange(44100)/44100
        for file,hz in [('release',440),('repeat',440),('edit',523.25)]:
            y=np.where(t<.5,.1*np.sin(2*np.pi*80*t),.1*np.sin(2*np.pi*hz*t))
            wavfile.write(root/(file+'.wav'),44100,y.astype('float32'))
        wavfile.write(root/'master.wav',44100,(np.tanh(9*wavfile.read(root/'release.wav')[1])*.7).astype('float32'))
        wavfile.write(root/'raw.wav',44100,wavfile.read(root/'release.wav')[1]*np.where(t<.5,1.,.65))
        fix.write(root/'receipt.json',setup.receipt)
        seal=delivery.selection.snapshot(setup.plan_path)
        fix.write(root/'seal.json',seal)
        run=delivery.transport.template()
        run.update(host='synthetic',project_version='test',sample_rate=44100,buffer_samples=512,
                   observed_dropouts=0,hangs=0,overload=0,project_sha256=seal['project_sha256'])
        for check in run['checks'].values():
            check.update(status='pass',evidence='fixture')
        fix.write(root/'run.json',run)
        row=dict(decisions='test',routing='test',actual_settings='test',matched_listening='test',
                 original_listening='test',bypass_checked=True)
        record=dict(selection='plan.json',seal='seal.json',receipt='receipt.json',transport='run.json',
                    layout=dict(midi='before.mid',mapping='mapping.json'),
                    preview_stage='mix',raw='raw.wav',mix='release.wav',master='master.wav',
                    release='master.wav',ceiling_dbtp=-1,project_sha256=seal['project_sha256'],
                    mix_evidence=row,master_evidence=row)
        def test(**changes):
            return delivery.verify(fix.write(root/'delivery.json',{**record,**changes}))
        connected=test()
        self.assertEqual(connected['result'],'records_consistent')
        self.assertEqual(connected['layout']['result'],'recognized_layout_consistent')
        with self.assertRaisesRegex(ValueError,'layout'):
            test(layout=None)
        with self.assertRaisesRegex(ValueError,'布局未通过'):
            test(layout=dict(midi='edit.mid',mapping='mapping.json'))
        with self.assertRaisesRegex(ValueError,'预设身份'):
            other=dict(mapping['voices'][0],preset='Different')
            fix.write(root/'other.json',dict(voices=[other]))
            test(layout=dict(midi='before.mid',mapping='other.json'))
        for edit in [dict(release='raw.wav'),dict(master='release.wav'),dict(preview_stage='master'),
                     dict(project_sha256='wrong'),dict(master_evidence=dict(row,bypass_checked=False))]:
            with self.assertRaises(ValueError):
                test(**edit)
        fix.write(root/'run.json',dict(run,hangs=1))
        with self.assertRaises(ValueError):
            test()

