"""Constructed slice failures, native-rate boundaries and direct synth preflight."""
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

SKILLS = Path(__file__).resolve().parents[1]/'skills'
with patch.object(sys, 'path', [str(SKILLS/'daw-audition/scripts'), str(SKILLS/'daw-synthesis/scripts')] + sys.path):
    import slices
    import synth


def clean(sr=48000, key=69):
    t = np.arange(sr)/sr
    u = np.clip(t-.04, 0, None)
    phase = 2*np.pi*440*2**((key-69)/12)*u
    wave = sum(.3/n*np.sin(n*phase) for n in range(1, 7))
    return wave*np.minimum(u*85,1)*np.clip((.8-t)*6,0,1)


class SliceTests(unittest.TestCase):
    def test_later_bright_attack_over_a_drum_body(self):
        for sr in (32000, 44100, 48000, 96000):
            with self.subTest(sr=sr):
                t = np.arange(round(.6*sr))/sr
                u = np.maximum(0., t-.04)
                body = .38*np.sin(2*np.pi*195*u)*np.exp(-u*12)
                hit = .16*np.sin(2*np.pi*9100*(t-.163))*np.exp(-60*np.maximum(t-.163,0))*(t>=.163)
                x = np.column_stack((body + hit, body - hit))
                original = x.copy()
                q = slices.inspect_probe(x, sr)
                self.assertTrue(q['issues'],q)
                self.assertAlmostEqual(q['bright_attack_ms'],163,delta=10)
                self.assertNotIn('second_attack_ms',q)
                np.testing.assert_array_equal(x,original)
                json.dumps(q,allow_nan=False)

    def test_clap_initial_cluster_and_broadband_decay_are_not_late_attacks(self):
        for sr in (22050, 44100, 96000):
            t = np.arange(sr)/sr
            u = np.maximum(0.,t-.04)
            envelope = np.exp(-9*u)*(t>.04) + np.exp(-((u-.025)/.004)**2)
            hit = .08*np.random.default_rng(sr).normal(size=sr)*envelope
            q = slices.inspect_probe(hit,sr)
            self.assertFalse(q['issues'],q)
            self.assertNotIn('bright_attack_ms',q)

    def test_control_notes_and_stereo_polarity(self):
        for sr,key in [(32000,33),(44100,59),(48000,85),(96000,72)]:
            x = clean(sr,key)
            x = np.column_stack((x,-x))*.04
            original = x.copy()
            q = slices.inspect_probe(x, sr, key)
            self.assertFalse(q['issues'],q)
            np.testing.assert_array_equal(x, original)
            json.dumps(q,allow_nan=False)

    def test_sustained_other_note_in_only_one_channel(self):
        a,b = clean(),clean(key=65)
        x = np.column_stack((a, -a+.3*b))
        r = slices.inspect_probe(x,48000,69)
        self.assertTrue(r['issues'])
        self.assertAlmostEqual(r['suspect_hz'],349.23,delta=4)
        self.assertTrue(slices.inspect_probe(a,48000,71)['issues'])

    def test_natural_attack_is_retained(self):
        x = clean()
        x[2000:3300] += np.random.default_rng(7).normal(0,.03,1300)
        self.assertFalse(slices.inspect_probe(x,48000,69)['issues'])

    def test_bass_bleed_versus_symmetric_vibrato(self):
        sr = 44100
        u = np.maximum(0., np.arange(sr)/sr-.04)
        env = .3*np.minimum(60*u,1)*np.clip((.81-u)*8,0,1)
        phase = 2*np.pi*41.203*u
        bass = env*np.sin(phase)
        vibrato = env*np.sin(phase+.2*np.sin(2*np.pi*4*u))
        for sound in [bass, vibrato]:
            q = slices.inspect_probe(sound, sr, 28)
            self.assertFalse(q['issues'],q)
        for freq, amount in [(55,.2), (46.3,.6)]:
            mixed = bass+amount*env*np.sin(2*np.pi*freq*u)
            q = slices.inspect_probe(mixed, sr, 28)
            self.assertTrue(q['issues'],q)
            self.assertAlmostEqual(q['suspect_hz'],freq,delta=1)

    def test_quieter_sustained_bleed_in_one_channel(self):
        a, b = clean(), clean(key=64)
        x = np.column_stack((a,-a+.09*b))
        q = slices.inspect_probe(x,48000,69)
        self.assertTrue(q['issues'],q)
        self.assertAlmostEqual(q['suspect_hz'],329.63,delta=4)
        x[3800:,1] = -a[3800:]
        self.assertFalse(slices.inspect_probe(x,48000,69)['issues'])

    def test_close_bass_pitches_need_duration(self):
        sr = 44100
        t = np.arange(round(sr*1.245))/sr
        u = np.maximum(0,t-.04)
        env = np.minimum(1,60*u)*np.clip((1.10-t)*8,0,1)
        x = .31*np.sin(2*np.pi*41.2034*u)
        bleed = .11*np.sin(2*np.pi*43.65*u)
        q = slices.inspect_probe((x+bleed)*env,sr,28)
        self.assertTrue(q['issues'],q)
        self.assertAlmostEqual(q['suspect_hz'],43.65,delta=1)
        short = (x*env*np.clip((.30-t)*8,0,1))[:sr//3]
        q = slices.inspect_probe(short,sr,28)
        self.assertFalse(q['issues'],q)
        self.assertTrue(any('半音' in w for w in q['warnings']),q)

    def test_floor_on_both_edges_versus_gated_or_attack_noise(self):
        sr = 48000
        rng = np.random.default_rng(12)
        noise = rng.normal(0,.007,sr)
        x = clean(sr)
        q = slices.inspect_probe(x+noise, sr, 69)
        self.assertTrue(any('底噪' in issue for issue in q['issues']),q)
        gated = x+noise*3*(x!=0)
        q = slices.inspect_probe(gated, sr, 69)
        self.assertFalse(q['issues'],q)
        self.assertTrue(any('宽带' in warning for warning in q['warnings']),q)
        q = slices.inspect_probe(x+noise*3*(x!=0)*(np.arange(sr)<4200),sr,69)
        self.assertFalse(q['issues'],q)
        self.assertFalse(any('宽带' in w for w in q['warnings']),q)

    def test_marked_trigger_versus_slow_attack(self):
        x = clean()
        t = np.arange(len(x))/48000
        q = slices.inspect_probe(x*np.clip((t-.04)*3,0,1),48000,69)
        self.assertFalse(q['issues'],q)
        q = slices.inspect_probe(x*np.clip((t-.45)*60,0,1),48000,69)
        self.assertTrue(any('触发' in issue for issue in q['issues']),q)

    def test_noise_hits_and_swept_kick_versus_bleed_with_quiet_edges(self):
        sr = 44100
        t = np.arange(sr)/sr
        u = np.maximum(0., t-.04)
        noise = np.random.default_rng(80).normal(0,.12,sr)
        kick = .5*np.sin(2*np.pi*(46*u+2.3*(1-np.exp(-70*u))))
        for hit,freq,amp in [(noise*np.exp(-20*u)*(u>0),146.83,.024),
                             (kick*np.exp(-8*u),293.66,.018)]:
            q = slices.inspect_probe(hit,sr)
            self.assertFalse(q['issues'],q)
            bleed = amp*np.sin(2*np.pi*freq*u)*np.clip((.85-t)*8,0,1)
            q = slices.inspect_probe(np.column_stack((hit+bleed,hit-bleed)),sr)
            self.assertTrue(q['issues'],q)
            self.assertGreater(q['steady_tail_ms'],120)
            self.assertAlmostEqual(q['steady_tail_hz'],freq,delta=7)

    def test_noise_hit_with_a_slow_natural_release(self):
        sr = 48000
        t = np.arange(2*sr)/sr
        u = np.maximum(0.,t-.04)
        noise = np.random.default_rng(21).normal(0,.08,len(t))*(u>0)
        edge = np.clip((2-t)*4,0,1)
        for decay in (.7,1.,2.):
            hit = noise*(np.exp(-u/.05)+.1*np.exp(-u/decay))*edge
            q = slices.inspect_probe(hit,sr)
            self.assertFalse(q['issues'],q)
        q = slices.inspect_probe(noise*(np.exp(-u/.05)+.1)*edge,sr)
        self.assertTrue(q['issues'],q)
        self.assertIn('steady_tail_ms',q)

    def test_minimum_duration_allows_a_partial_block(self):
        sr = 11100  # 5 ms rounds up to 56 frames, leaving 15 full blocks.
        x = np.zeros(round(.08*sr))
        x[444:532] = np.random.default_rng(19).normal(0,.1,88)
        q = slices.inspect_probe(x,sr)
        self.assertFalse(q['issues'],q)
        self.assertNotIn('steady_tail_ms',q)

    def test_quiet_preroll_tail_clipping_and_second_hit(self):
        hit = clean()*np.exp(-np.arange(48000)/3000)
        self.assertFalse(slices.inspect_probe(hit,48000)['issues'])
        for dirty in [hit+np.roll(hit,12500),hit+np.roll(hit,-3000),
                      hit[:5000],hit*9,hit*0]:
            self.assertTrue(slices.inspect_probe(dirty,48000)['issues'])

    def test_synth_cannot_learn_contaminated_reference_without_preflight(self):
        with tempfile.TemporaryDirectory() as d, patch.object(synth,'decode',return_value=np.column_stack(
                [clean(44100)+.3*clean(44100,65)]*2)):
            p = Path(d)/'ref.wav'
            p.touch()
            with self.assertRaisesRegex(ValueError, 'slices.py'):
                synth.probe(dict(file=p.name,key=69,velocity=100,hold=.5),p.parent)

    def test_export_keeps_source_time_stereo_and_skips_suspect(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p, out = root/'hits.wav',root/'new'
            hit = clean()*np.exp(-np.arange(48000)/3000)
            raw = np.r_[hit,hit+np.roll(hit,12500)]
            stereo = np.column_stack([raw,-raw]).astype('float32')
            wavfile.write(p,48000,stereo)
            original = p.read_bytes()
            args = [sys.executable,'-IB',slices.__file__,p,'--hit','--at','0.04','1.04','1.6',
                    '--seconds','1','--out',out]
            r = subprocess.run(args,capture_output=True)
            self.assertEqual(r.returncode,2,r.stderr)
            data = json.loads(r.stdout)
            self.assertEqual(data['exported'],1)
            self.assertEqual(len(list(out.glob('*.wav'))),1)
            row = data['candidates'][0]
            sr,x = wavfile.read(out/row['file'])
            self.assertEqual(sr,48000)
            self.assertEqual(row['source_frame']+row['trigger_frame'],1920)
            np.testing.assert_array_equal(x[48:-48],stereo[row['source_frame']+48:48000-48])
            self.assertFalse(x[[0,-1]].any())
            with self.assertRaises(FileExistsError):
                slices.extract(p,[.04],1,None,out)
            self.assertEqual(p.read_bytes(),original)


class SliceListeningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root/'source.wav'
        self.out = self.root/'out'

    def check_preview(self, row, sr):
        listen = row['listen']
        rate, clip = wavfile.read(self.out/row['file'])
        self.assertEqual(rate, sr)
        rate, audio = wavfile.read(self.out/listen['file'])
        self.assertEqual(rate, sr)
        self.assertEqual(len(audio), listen['frames'])
        self.assertLessEqual(abs(audio).max(), .940001)
        solo = listen['solo_frame']
        scale = listen['preview_gain']
        np.testing.assert_allclose(audio[solo:solo+len(clip)],clip*scale,atol=1e-7)
        replay = listen['replay_frame']
        summed = np.zeros_like(audio[replay:])
        for trigger in listen['replay_trigger_frames']:
            start = trigger-row['trigger_frame']-replay
            summed[start:start+len(clip)] += clip
        np.testing.assert_allclose(audio[replay:],summed*scale,atol=1e-7)
        self.assertAlmostEqual(listen['replay_peak_dbfs'],20*np.log10(abs(summed).max()),delta=.01)
        self.assertEqual(listen['context_trigger_frame']+listen['context_start_frame'],
                         row['source_frame']+row['trigger_frame'])
        return clip, audio

    def test_pcm_stereo_comparison_uses_mark_frames_with_preroll(self):
        sr = 44100
        marks = [.91236,.1051,.47991]
        t = np.arange(round(.20*sr))/sr
        sound = .72*np.sin(2*np.pi*180*t)*np.exp(-t*50)
        x = np.zeros(round(1.6*sr))
        for j,mark in enumerate(marks):
            i = round(mark*sr)
            x[i:i+len(t)] = (1-.12*j)*sound
        raw = (np.column_stack((x,-x))*32767).astype(np.int16)
        wavfile.write(self.source,sr,raw)
        original = self.source.read_bytes()
        result = slices.extract(self.source,marks,.25,None,self.out)
        self.assertEqual(result['previews'],3)
        pts = sorted(round(m*sr) for m in marks)
        for row in result['candidates']:
            listen = row['listen']
            self.assertEqual(listen['timing'],'source_marks')
            self.assertEqual(listen['source_mark_frames'],pts)
            np.testing.assert_array_equal(np.diff(listen['replay_trigger_frames']),np.diff(pts))
            clip, audio = self.check_preview(row,sr)
            at = round(row['at']*sr)
            lead, hit = row['trigger_frame'], listen['context_trigger_frame']
            self.assertEqual(at,lead+row['source_frame'])
            self.assertLess(lead,.004*sr)
            np.testing.assert_array_equal(audio[hit:hit+800],raw[at:at+800]/32768.)
            np.testing.assert_array_equal(clip[lead:lead+800],raw[at:at+800]/32768.)
            self.assertGreater(listen['original_plus_clip_peak_dbfs'],0)
        self.assertEqual(self.source.read_bytes(),original)

    def test_controlled_repeat_preserves_clip_but_attenuates_whole_preview(self):
        sr = 32000
        t = np.arange(sr)/sr
        env = np.clip((t-.04)*90,0,1)*np.clip((.89-t)*9,0,1)
        x = (.7*env*np.sin(2*np.pi*440*t)).astype(np.float32)
        wavfile.write(self.source,sr,np.r_[x,np.zeros(sr,dtype=np.float32),x])
        result = slices.extract(self.source,[.04,2.04],1,69,self.out)
        for row in result['candidates']:
            clip,audio = self.check_preview(row,sr)
            np.testing.assert_array_equal(clip,x)
            listen = row['listen']
            self.assertEqual(listen['timing'],'controlled_repeat')
            self.assertEqual(row['trigger_frame'],round(.04*sr))
            self.assertEqual(np.diff(listen['replay_trigger_frames']).tolist(),[sr//4]*2)
            self.assertAlmostEqual(listen['replay_peak_dbfs'],20*np.log10(2.1),delta=.01)
            self.assertAlmostEqual(listen['previous_tail_db'],20*np.log10(2.),delta=.01)
            self.assertLess(listen['preview_gain'],.5)
            self.assertTrue(any('过载' in n for n in listen['notes']))

    def test_bounds_duplicate_marks_and_rejected_audio(self):
        sr = 16000
        wavfile.write(self.source,sr,clean(sr).astype('float32'))
        result = slices.extract(self.source,[.04]*10+[2.],1,69,self.out)
        self.assertEqual(result['exported'],10)
        self.assertEqual(result['previews'],8)
        self.assertEqual(len(list((self.out/'listen').glob('*.wav'))),8)
        self.assertEqual(result['candidates'][0]['listen']['timing'],'controlled_repeat')
        self.assertIn('skipped',result['candidates'][8]['listen'])
        self.assertNotIn('listen',result['candidates'][-1])

    def test_rejected_mark_only_supplies_timing_and_total_duration_is_bounded(self):
        sr = 16000
        x = clean(sr)
        wavfile.write(self.source,sr,np.r_[x,x*8].astype('float32'))
        result = slices.extract(self.source,[.04,1.04],1,69,self.out)
        self.assertEqual(result['previews'],1)
        first, bad = result['candidates']
        self.assertNotIn('file',bad)
        self.assertNotIn('listen',bad)
        self.assertEqual(first['listen']['timing'],'source_marks')
        self.check_preview(first,sr)
        # Long auditions must not cut off the last release to fit the cap.
        y = np.tile(x,9).astype('float32')
        wavfile.write(self.source,sr,y)
        result = slices.extract(self.source,[i+.04 for i in range(8)],1,69,self.root/'long')
        infos = [c['listen'] for c in result['candidates']]
        self.assertLess(result['previews'],8)
        self.assertLessEqual(sum(m.get('frames',0) for m in infos),60*sr)
        self.assertIn('skipped',infos[-1])

    def test_invalid_audio_outside_the_probe_only_affects_preview(self):
        x = np.r_[clean(),np.nan].astype('float32')
        wavfile.write(self.source,48000,x)
        result = slices.extract(self.source,[.04],1,69,self.out)
        self.assertEqual(result['exported'],1)
        self.assertEqual(result['previews'],0)
        self.assertIn('skipped',result['candidates'][0]['listen'])
        self.assertFalse((self.out/'listen').exists())

    def test_click_hint_preserves_tapered_candidate(self):
        sr = 32000
        x = clean(sr).astype('float32')
        x[-28:-23] = .028*np.array([1,-1,1,-1,1])
        wavfile.write(self.source,sr,x)
        result = slices.extract(self.source,[.04],1,69,self.out)
        row = result['candidates'][0]
        clip,_ = self.check_preview(row,sr)
        self.assertTrue(any('咔哒' in n for n in row['listen']['notes']))
        taper = np.sin(np.linspace(0,np.pi/2,32))**2
        np.testing.assert_array_equal(clip[-32:],(x[-32:]*taper[::-1]).astype(np.float32))
