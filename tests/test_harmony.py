"""Independent keyboard spectra, tempo change, wrong inner note and no DAW."""
from argparse import Namespace
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

import mido
import numpy as np
from scipy.io import wavfile

HOME=Path(__file__).resolve().parents[1]/'skills/daw-audition/scripts'
with patch.object(sys,'path',[str(HOME)]+sys.path):
    import replay
    import harmony


def chord(keys,sr):
    t=np.arange(sr)/sr
    x=sum(np.sin(2*np.pi*440*2**((k-69)/12)*t+i*.37) for i,k in enumerate(keys))
    return x*.1*np.minimum(1,np.minimum(t*60,(1-t)*12))


class HarmonyChecks(unittest.TestCase):
    def setUp(self):
        self.dir=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.a=(48,55,64)
        self.b=(50,57,65)
        self.c=(50,57,66)

    def test_independent_of_gain_channels_and_inversion(self):
        x=chord(self.a,44100)
        self.assertFalse(harmony.compare(x,np.column_stack([-x,x])*.4,44100))
        with self.assertRaises(ValueError):
            harmony.compare(x,x[1:],44100)

    def test_missing_inner_and_added_note(self):
        for sr in [32000,44100,48000]:
            x=chord(self.b,sr)
            for alternate,side,expected in [((50,65),'reference',57),((*self.b,71),'render',71)]:
                result=harmony.compare(x,chord(alternate,sr),sr,12.)
                self.assertEqual([(r['side'],r['key']) for r in result],[(side,expected)])
                self.assertGreater(result[0]['start_s'],12.)

    def test_tempo_map_lane_and_clips_and_error_cases(self):
        d=self.dir
        mid=mido.MidiFile(ticks_per_beat=480)
        grid=mid.add_track('grid')
        grid.append(mido.MetaMessage('time_signature',numerator=2,denominator=4))
        grid.append(mido.MetaMessage('set_tempo',tempo=500000))
        grid.append(mido.MetaMessage('set_tempo',tempo=600000,time=960))
        tr=mid.add_track('chords')
        for keys in [self.a,self.c]:
            for k in keys:
                tr.append(mido.Message('note_on',note=k,velocity=75))
            for i,k in enumerate(keys):
                tr.append(mido.Message('note_off',note=k,time=960 if not i else 0))
        mid.save(d/'grid.mid')
        for f,keys,sr in [('ref',self.b,44100),('take',self.c,48000)]:
            wavfile.write(d/(f+'.wav'),sr,np.r_[chord(self.a,sr),chord(keys,sr)].astype('float32'))
        args=Namespace(start=0.,seconds=2.,midi=d/'grid.mid',offset=0.,pickup_ticks=0,
                       render=d/'take.wav',reference=d/'ref.wav',lane='1@0:1',chords=True,
                       draft=False,out=d/'out')
        report=replay.run(args)
        self.assertEqual(report,json.loads((args.out/'review.json').read_bytes()))
        self.assertTrue(report['needs_review'])
        self.assertEqual(report['chords']['flags'],dict(reference=1,render=1))
        for r in report['chords']['events']:
            self.assertEqual(r['position']['bar'],2)
            self.assertEqual([n['key'] for n in r['active_midi']],list(self.c))
        rate,wav=wavfile.read(args.out/report['clips'][0]['file'])
        self.assertEqual(rate,44100)
        self.assertEqual(wav.shape,(round(4.45*rate),2))
        with self.assertRaises(FileExistsError):
            replay.run(args)
        for option in [dict(lane='7@0:1'),dict(draft=True),dict(piano_line=True),dict(render=None)]:
            with self.assertRaises(ValueError):
                replay.run(Namespace(**{**vars(args),**option}))
