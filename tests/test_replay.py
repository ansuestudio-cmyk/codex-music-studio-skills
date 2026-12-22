"""Held tones and deliberately faulty runs on a tempo-changing clock."""
from argparse import Namespace
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import mido
import numpy as np
from scipy.io import wavfile

HERE = Path(__file__).resolve().parents[1]/'skills/daw-audition/scripts'
with patch.object(sys,'path',[str(HERE)]+sys.path):
    import replay


def melody(keys,sr=44100):
    t = np.arange(sr*3)/sr
    line = t*0
    for i,key in enumerate(keys):
        if key is None:
            continue
        u = np.clip(t-.2-i*.5,0,.34)
        phase = 2*np.pi*440*2**((key-69)/12)*u
        tone = .25*np.sin(phase)+.13*np.sin(2*phase)
        line += tone*np.clip(u*200,0,1)*np.clip((.34-u)*40,0,1)
    return np.column_stack([line,-line])


class ReplayTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.args = Namespace(midi=root/'grid.mid',reference=root/'ref.wav',render=None,
                              offset=0.,start=0.,seconds=3.,lane=None,draft=True,pickup_ticks=0,out=root/'first')
        grid = mido.MidiFile(ticks_per_beat=960)
        t = grid.add_track()
        t.append(mido.MetaMessage('time_signature',numerator=3,denominator=4))
        t.append(mido.MetaMessage('set_tempo',tempo=500000))
        t.append(mido.MetaMessage('set_tempo',time=2880,tempo=600000))
        grid.save(self.args.midi)
        self.keys = [60,62,65,67,67]
        wavfile.write(self.args.reference,44100,melody(self.keys))

    def test_clean_notes_and_bass_repeat_with_channel_inversion(self):
        for keys,sr in [([35,38,41,36,37],32000),(self.keys,48000)]:
            audio = melody(keys,sr)
            original = audio.copy()
            events = replay.trace(audio,sr)['events']
            self.assertEqual([r['key'] for r in events],keys)
            np.testing.assert_allclose([r['time'] for r in events],np.arange(5)*.5+.2,atol=.02)
            np.testing.assert_array_equal(original,audio)

    def test_tempo_and_beat_preserved_draft_round_trip(self):
        a = self.args
        r = replay.run(a)
        self.assertFalse(r['needs_review'],r)
        a.midi,a.lane,a.draft = a.out/'draft.mid','1@0:1',False
        a.out=a.out.parent/'roundtrip'
        check = replay.run(a)
        self.assertFalse(check['needs_review'],check)
        events = check['midi']['events']
        self.assertEqual(events[3]['position']['bar'],2)
        self.assertAlmostEqual(events[3]['position']['beat'],1+1/3,places=5)
        self.assertEqual(events[0]['actual']['tick'],384)
        with self.assertRaises(FileExistsError):
            replay.run(a)

    def test_one_pitch_error_one_missing_one_extra_one_late(self):
        a = self.args
        replay.run(a)
        a.midi,a.lane,a.draft = a.out/'draft.mid','1@0:1',False
        midi = mido.MidiFile(a.midi)
        notes = [m for m in midi.tracks[1] if m.type in ('note_on','note_off')]
        notes[2].note=notes[3].note=63
        notes[6].time += 96
        notes[7].time -= 96
        midi.save(a.midi)
        a.render = a.out.parent/'real.wav'
        wavfile.write(a.render,44100,melody([60,62,None,67,67]))
        a.out=a.out.parent/'review'
        check = replay.run(a)
        self.assertTrue(check['needs_review'])
        self.assertEqual(check['midi']['flags'],{'pitch':1,'timing':1})
        self.assertEqual(check['midi']['events'][3]['onset_ms'],60)
        self.assertEqual(check['render']['flags'],{'missing':1})
        a.reference,a.render = a.render,a.reference
        a.out=a.out.parent/'reversed'
        self.assertEqual(replay.run(a)['render']['flags'],{'extra':1})

    def test_noise_is_uncertain_and_cannot_be_silently_transcribed(self):
        a=self.args
        wavfile.write(a.reference,44100,np.random.default_rng(1234).normal(0,.1,3*44100))
        report=replay.run(a)
        self.assertTrue(report['needs_review'])
        self.assertTrue(report['reference']['uncertain_s'])
        self.assertFalse((a.out/'draft.mid').exists())

    def test_low_bass_and_missing_fundamental_are_distinguished(self):
        keys = [23,24,26,28,31]
        events = replay.trace(melody(keys,32000),32000)['events']
        self.assertEqual([e['key'] for e in events],keys)
        np.testing.assert_allclose([e['time'] for e in events],.2+np.arange(5)*.5,atol=.02)
        sr = 16000
        p = 2*np.pi*30.8677*np.arange(sr)/sr
        x = .25*np.sin(2*p)+.18*np.sin(3*p)
        result = replay.trace(x,sr)
        self.assertEqual([e['key'] for e in result['events']],[23])
        self.assertEqual(result['cautions'][0]['kind'],'weak_fundamental')

    def test_common_period_of_two_tones_does_not_create_a_bass_draft(self):
        a = self.args
        sr = 24000
        p = 2*np.pi*110*np.arange(3*sr)/sr
        wavfile.write(a.reference,sr,.16*(np.sin(4*p)+np.sin(5*p)))
        report = replay.run(a)
        self.assertTrue(report['needs_review'])
        self.assertEqual(report['reference']['events'],[])
        self.assertEqual(report['reference']['cautions'][0]['kind'],'unsupported_period')
        self.assertFalse((a.out/'draft.mid').exists())

    def test_reattacks_and_legato_without_rests(self):
        sr = 32000
        t = np.arange(round(.27*sr))/sr
        keys = [62,62,67,67,72,67]
        notes = []
        for key in keys:
            phase = 2*np.pi*440*2**((key-69)/12)*t
            y = .2*np.sin(phase)+.08*np.sin(2*phase)
            notes.append(y*np.minimum(t/.009,1)*np.minimum((.27-t)/.018,1))
        x = np.concatenate(notes)
        result = replay.trace(np.column_stack([x,-x]),sr)
        self.assertEqual([e['key'] for e in result['events']],keys)
        self.assertEqual(sum(c['kind']=='reattack' for c in result['cautions']),2)
        np.testing.assert_allclose([e['time'] for e in result['events']],np.arange(6)*.27,atol=.02)

    def test_ducked_note_near_semitone_boundary_is_not_retriggered(self):
        sr = 24000
        t = np.arange(2*sr)/sr
        r = t%.5
        gain = .1+.9*np.clip(np.minimum((r-.04)/.06,(.50-r)/.012),0,1)
        env = np.clip((t-.12)/.006,0,1)*np.clip((1.9-t)/.025,0,1)
        for hz in (80,220):
            result = replay.trace(.24*np.sin(2*np.pi*hz*t)*gain*env,sr)
            self.assertEqual(len(result['events']),1)
            self.assertEqual(result['cautions'],[])

    def test_glide_review_in_render_and_stable_endpoints_only(self):
        a = self.args
        sr = 24000
        t = np.arange(3*sr)/sr
        keys = 57+5*np.clip((t-.55)/.75,0,1)
        a.render = a.out.parent/'bend.wav'
        wavfile.write(a.render,sr,.22*np.sin(np.cumsum(2*np.pi*440*2**((keys-69)/12)/sr)))
        report = replay.run(a)
        rendered = report['render']
        self.assertTrue(any(c['kind']=='glide' for c in rendered['cautions']))
        self.assertTrue(rendered['uncertain_s'])
        self.assertEqual([e['actual']['key'] for e in rendered['events'] if e['actual']],[57,62])

    def test_offset_pickup_meter_and_actual_beat_across_tempo_change(self):
        a = self.args
        grid = mido.MidiFile(ticks_per_beat=960)
        t = grid.add_track()
        t.append(mido.MetaMessage('time_signature',numerator=6,denominator=8))
        t.append(mido.MetaMessage('set_tempo',tempo=500000))
        t.append(mido.MetaMessage('set_tempo',time=3360,tempo=640000))
        lane = grid.add_track()
        lane.append(mido.Message('note_on',note=69,velocity=80,time=3360))
        lane.append(mido.Message('note_off',note=69,time=480))
        grid.save(a.midi)
        a.lane,a.draft,a.offset,a.pickup_ticks = '1@0:1',False,.1,480
        sr = 24000
        t = np.arange(3*sr)/sr
        wavfile.write(a.reference,sr,.2*np.sin(2*np.pi*440*t)*((t>=1.80)&(t<2.17)))
        result = replay.run(a)['midi']
        row = result['events'][0]
        self.assertEqual(result['flags'],{'timing':1})
        self.assertEqual(row['onset_ms'],50)
        self.assertAlmostEqual(row['actual']['off'],2.17)
        self.assertLessEqual(abs(row['end_ms']),10)  # One hop of acoustic edge uncertainty.
        self.assertEqual((row['position']['bar'],row['position']['beat']),(1,6.8))
        self.assertEqual((row['actual_position']['bar'],row['actual_position']['beat']),(2,1))
