"""Controlled stems and score durations. No plug-ins or audio device."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import mido
import numpy as np
from scipy.io import wavfile

HOME=Path(__file__).resolve().parents[1]/'skills'
with patch.object(sys,'path',[str(HOME/'daw-audition/scripts'),str(HOME/'daw-synthesis/scripts')]+sys.path):
    import audition
    import synth


class FullStemTests(unittest.TestCase):
    def setUp(self):
        self.out=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.mid=self.out/'score.mid'
        self.sr=audition.SR
        midi=self.midi=mido.MidiFile(ticks_per_beat=480)
        grid=midi.add_track('Grid')
        grid.append(mido.MetaMessage('set_tempo',tempo=500000))
        grid.append(mido.MetaMessage('set_tempo',tempo=600000,time=480))
        grid.append(mido.MetaMessage('end_of_track',time=960))
        piano=midi.add_track('Piano')
        piano.append(mido.Message('note_on',note=60,time=120))
        piano.append(mido.Message('note_off',note=60,time=275))
        piano.append(mido.Message('note_on',note=64,time=85))
        piano.append(mido.Message('note_off',note=64,time=480))
        midi.save(self.mid)
        self.length=midi.length+2.8

    def test_preserve_lead_out_and_level_without_new_normalization(self):
        x=np.zeros((self.sr*2,2),dtype=np.float32)
        x[5500:6000]=[1.12,-1.09]
        x[25000:27500]=.5
        record=audition.write_stem(self.out,x,self.length,self.mid)
        sr,y=wavfile.read(self.out/'stem.wav')
        self.assertEqual(sr,self.sr)
        self.assertEqual(len(y),round(4.5*sr))
        np.testing.assert_array_equal(y[:len(x)],x)
        self.assertFalse(y[len(x):].any())
        self.assertEqual(record['padded_frames'],len(y)-len(x))
        with self.assertRaises(FileExistsError):
            audition.write_stem(self.out,x,self.length,self.mid)

    def test_do_not_pad_over_a_missing_last_key_or_cut_sounding_tail(self):
        x=np.zeros((5*self.sr,2),dtype=np.float32)
        x[6000:13000]=.1
        with self.assertRaisesRegex(ValueError,'最后一次触键'):
            audition.write_stem(self.out,x[:16000],self.length,self.mid)
        with self.assertRaisesRegex(ValueError,'长度不一致'):
            audition.write_stem(self.out,x,2.,self.mid)
        x[-4:]=.08
        with self.assertRaisesRegex(ValueError,'末端'):
            audition.write_stem(self.out,x,self.length,self.mid)
        self.assertFalse((self.out/'stem.wav').exists())

    def test_short_mode_and_full_mode_have_separate_limits(self):
        self.midi.tracks[0][-1].time=480*70
        self.midi.save(self.mid)
        with self.assertRaisesRegex(ValueError,'30 秒'):
            audition.notes(self.mid)
        events,length=audition.notes(self.mid,full=True)
        self.assertAlmostEqual(length,45.3)
        self.assertAlmostEqual(events[2][1],.5)
        self.midi.tracks[0][-1].time=480*1200
        self.midi.save(self.mid)
        with self.assertRaisesRegex(ValueError,'600 秒'):
            audition.notes(self.mid,full=True)

    def test_synth_full_mode_retains_float_peak_and_original_gain(self):
        x=np.zeros((round(self.sr*self.length),2),dtype=np.float32)
        x[5600:7000]=[1.04,-.55]
        x[24000:28000]=.5
        with patch.object(synth,'Instrument') as cls:
            cls.return_value.play.return_value=x
            cls.return_value.plugin.preset_data=b'fixture'
            cls.return_value.describe.return_value={}
            result=synth.render(dict(synth='vital',fixed={}),self.mid,self.out,stem=True)
        self.assertEqual(result['common_trim_db'],0.)
        self.assertFalse((self.out/'render.wav').exists())
        np.testing.assert_array_equal(wavfile.read(result['file'])[1],x)
