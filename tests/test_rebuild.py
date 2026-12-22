"""Synthetic rebuild comparisons only. No reference tracks or DAW required."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

SCRIPTS = Path(__file__).resolve().parents[1]/'skills/daw-audition/scripts'
with patch.object(sys,'path',[str(SCRIPTS)]+sys.path):
    import rebuild

SR = rebuild.SR


def music(edited=False):
    t = np.arange(15*SR)/SR
    low = np.where(edited & (t>=2.1) & (t<3),110.,82.4)
    mid = np.where(edited & (t>=7.1) & (t<8),523.25,440.)
    x = .09*np.sin(2*np.pi*t*low)+.085*np.sin(2*np.pi*t*mid)
    burst = np.arange(round(.13*SR))/SR
    hit = .45*np.sin(2*np.pi*1800*burst)*np.exp(-burst*80)
    for onset in np.arange(.5,15,.5):
        i = round((onset+(.045 if edited and onset==12.5 else 0))*SR)
        x[i:i+len(hit)] += hit
    # Deliberate cancellation under naive channel summing.
    return np.column_stack((x,-x)).astype(np.float32)


def drums(times,levels=None,frequency=2369,decay=90):
    x = np.zeros(round(3.2*SR))
    t = np.arange(round(.14*SR))/SR
    hit = np.sin(2*np.pi*frequency*t)*np.exp(-t*decay)*np.minimum(1,(.14-t)/.01)
    for onset,gain in zip(times,levels or [.4]*len(times),strict=True):
        i = round(SR*onset)
        x[i:i+len(hit)] += gain*hit
    return np.column_stack((x,-.8*x)).astype(np.float32)


class RebuildTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.ref,self.new,self.out = [self.root/name for name in ('a.wav','b.wav','results')]
        self.x = music()
        wavfile.write(self.ref,SR,self.x)

    def test_find_three_local_changes_and_export_aligned_audio(self):
        wavfile.write(self.new,SR,music(True)*.5)
        report = rebuild.run(self.ref,self.new,self.out)
        clips = {r['focus_s']:r for r in report['clips']}
        self.assertEqual(set(clips),{2.,7.,12.})
        self.assertAlmostEqual(clips[2.]['cues']['low_peak']['rebuild_hz'],110.,delta=2)
        self.assertIn('pitch_classes',clips[7.]['cues'])
        self.assertAlmostEqual(clips[12.]['cues']['mid_high_attack']['offset_ms'],45,delta=3)
        packet = json.loads((self.out/'report.json').read_bytes())
        self.assertEqual(len(packet['windows']),15)
        for item in clips.values():
            sr,x = wavfile.read(self.out/item['file'])
            self.assertEqual((sr,x.shape),(SR,(round(8.45*SR),2)))
            self.assertEqual(abs(x[4*SR:round(4.45*SR)]).max(),0)
            self.assertGreater(abs(x[:4*SR]).max(),100)
            self.assertGreater(abs(x[round(4.45*SR):]).max(),100)
        with self.assertRaises(ValueError):
            rebuild.run(self.ref,self.new,self.out)

    def test_gain_only_does_not_create_errors(self):
        wavfile.write(self.new,SR,self.x*.25)
        report = rebuild.run(self.ref,self.new,self.out,start=1.,seconds=5.)
        self.assertAlmostEqual(report['original_rms_delta_db'],-12.041,places=3)
        self.assertFalse(any(w['cues'] for w in json.loads((self.out/'report.json').read_bytes())['windows']))
        self.assertEqual(len(report['clips']),1)
        _,x = wavfile.read(self.out/report['clips'][0]['file'])
        np.testing.assert_array_equal(x[:4*SR],x[-4*SR:])

    def test_local_dynamics_preserved_and_silence_on_one_side(self):
        y = self.x.copy()
        y[3*SR:4*SR] = 0.
        wavfile.write(self.new,SR,y)
        report = rebuild.run(self.ref,self.new,self.out,start=2.,seconds=4.,top=1)
        section = report['clips'][0]
        self.assertEqual(section['focus_s'],3.)
        self.assertEqual(section['cues']['relative_level']['silent'],'rebuild')
        _,x = wavfile.read(self.out/section['file'])
        self.assertGreater(abs(x[SR:2*SR]).max(),100)
        self.assertEqual(abs(x[round(5.45*SR):round(6.45*SR)]).max(),0)

    def test_mismatched_duration_and_empty_evidence(self):
        wavfile.write(self.new,SR,self.x[:-100])
        with self.assertRaises(ValueError):
            rebuild.run(self.ref,self.new,self.out)
        self.assertFalse(self.out.exists())
        noise = np.zeros((3*SR,2))
        noise[10000:10600] = np.random.default_rng(71).normal(0,.05,(600,2))
        wavfile.write(self.ref,SR,noise)
        wavfile.write(self.new,SR,noise)
        report = rebuild.run(self.ref,self.new,self.out)
        self.assertTrue(any('和声' in w for w in report['warnings']))

    def windows(self,x,y):
        with patch.object(rebuild,'decode',side_effect=[x,y]):
            rows,pulses,power,_,n = rebuild.read(self.ref,self.new,0,len(x)/SR)
        return rebuild.compare(rows,pulses,power,0,n/SR)[0]

    def test_neighbour_survives_missing_or_added_triplet(self):
        # 960 PPQ, 500 ms/quarter changing to 640 ms at tick 3360.
        times = [1+2/3,1.75,1.75+.64/6,1.75+.64/3]
        original = drums(times)
        for missing in range(4):
            with self.subTest(missing=missing):
                edited = drums([t-.012 for i,t in enumerate(times) if i!=missing])
                cue = self.windows(original,edited)[1]['cues']['mid_high_attack']
                self.assertEqual(cue['unpaired'],'reference')
                self.assertAlmostEqual(cue['time_s'],times[missing],delta=.002)
        extra = drums([times[0]-.082,*times],[.06,.4,.4,.4,.4])
        cue = self.windows(original,extra)[1]['cues']['mid_high_attack']
        self.assertEqual(cue['unpaired'],'rebuild')
        self.assertAlmostEqual(cue['time_s'],times[0]-.082,delta=.002)

    def test_soft_phrase_keeps_actual_shifts_and_missing_hits_in_both_bands(self):
        axis = [.32,.74,2.18,2.60,2.92]
        for band,hz,decay in [('low',74,35),('mid_high',2369,90)]:
            def phrase(times):
                return drums(times,[.4,.4]+[.004]*(len(times)-2),hz,decay)
            x = phrase(axis)
            for ms in (32,55,78):
                with self.subTest(band=band,ms=ms):
                    y = phrase([*axis[:3],2.6+ms/1000,2.92])
                    hit = self.windows(x,y)[2]['cues'][band+'_attack']
                    self.assertAlmostEqual(hit['time_s'],2.60,delta=.012)
                    self.assertAlmostEqual(hit['offset_ms'],ms,delta=2)
            y = phrase([*axis[:3],2.92])
            self.assertEqual(self.windows(x,y)[2]['cues'][band+'_attack']['unpaired'],'reference')

    def test_competing_neighbour_on_shared_clock_and_declining_tail(self):
        # One side suppresses the close second peak during detection, but
        # that neighbour still rises at the same instant in both envelopes.
        a = rebuild.Hit(.19,.12,18,.12,.01,0)
        b = rebuild.Hit(.268,.12,20,.12,.01,0)
        shared = rebuild.Hit(.327,.06,18,.06,.06,17)
        power = [1.,1.]
        self.assertEqual(list(rebuild.pair_hits([a,shared],[b],power)),[(a,b),(shared,None)])
        self.assertEqual(list(rebuild.pair_hits([b],[a,shared],power)),[(b,a),(None,shared)])
        tail = rebuild.Hit(.191,.01,-1,.01,.12,18)
        self.assertEqual(list(rebuild.pair_hits([a],[tail],power)),[(a,None),(None,tail)])

    def test_shared_rise_or_short_valley_on_echo_stays_available_for_review(self):
        t = np.arange(3*SR)/SR
        def note(start,attack=.005):
            age = t-start
            return .4*np.sin(2*np.pi*440*age)*np.clip(np.minimum(age/attack,(.41-age)/.06),0,1)
        def take(attack=.005,echo=False,delay=0.):
            times = [.04+delay+i*.65 for i in range(4)]
            z = sum(note(a,attack) for a in times)
            if echo:
                z += 10**(-9/20)*sum(note(a+.09) for a in times)
            return np.column_stack((z,z)).astype(np.float32)
        original = take()
        for other in (take(.075),take(echo=True)):
            windows = self.windows(original,other)
            self.assertFalse(any('mid_high_attack' in w['cues'] for w in windows))
            uncertain = [q for w in windows for q in w.get('uncertain_attacks',[])]
            self.assertTrue(uncertain)
            hit = uncertain[0]
            self.assertIn('same_time_lead_db',hit[hit['unpaired']])
        shifted = self.windows(original,take(delay=.07))
        self.assertAlmostEqual(shifted[0]['cues']['mid_high_attack']['offset_ms'],70,delta=2)

    def test_repeat_render_different_decays_keep_audition_and_flag_real_shift(self):
        times = [.28,.52,.91,1.38,2.21,2.5]
        def take(seed,shift=0.):
            hits = [*times[:-1],times[-1]+shift]
            x = drums(hits)
            for t in hits:
                j = round(t*SR)
                k = j+round(.03*SR)
                age = np.arange(round(.56*SR))/SR
                rng = np.random.default_rng(seed+j)
                x[k:k+len(age)] += rng.normal(0,.048,(len(age),2))*np.exp(-7*age[:,None])
            return x
        x,y = take(517),take(274)
        wavfile.write(self.ref,SR,x)
        wavfile.write(self.new,SR,y)
        report = rebuild.run(self.ref,self.new,self.out,seconds=3.2)
        self.assertEqual(len(report['clips']),1)
        self.assertFalse(report['clips'][0]['cues'])
        self.assertTrue(report['clips'][0]['uncertain_attacks'])
        self.assertTrue(any('uncertain_attacks' in w for w in report['warnings']))
        self.assertTrue((self.out/report['clips'][0]['file']).is_file())
        edited = self.windows(x,take(274,.057))
        self.assertAlmostEqual(edited[2]['cues']['mid_high_attack']['offset_ms'],57,delta=2)
