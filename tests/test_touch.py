import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import wave

import mido
import numpy as np
from scipy.io import wavfile

path = Path(__file__).resolve().parents[1]/'skills/daw-audition/scripts/touch.py'
spec = importlib.util.spec_from_file_location('studio_touch',path)
touch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(touch)


class TouchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.draft = self.folder/'draft.mid'
        seq = mido.MidiFile(ticks_per_beat=480)
        grid = seq.add_track('Tempo')
        grid.append(mido.MetaMessage('set_tempo',tempo=500000))
        grid.append(mido.MetaMessage('set_tempo',tempo=600000,time=960))
        notes = seq.add_track('Pitch draft')
        for i in range(8):
            notes.append(mido.Message('note_on',note=58+i,time=240,velocity=80))
            notes.append(mido.Message('note_off',note=58+i,time=240,velocity=0))
        seq.save(self.draft)
        self.notes = touch.read_draft(self.draft)[1]
        self.trials = self.folder/'trials'
        touch.prepare(self.draft,self.trials)
        self.ref = self.folder/'ref.wav'
        self.target = [58,80,92,80,80,68,80,102]
        self.audio(self.ref,self.target,trim=-5)
        self.fit = self.folder/'fit'
        for v in touch.LEVELS:
            self.render(self.trials/f'v{v}',self.trials/f'v{v}.mid',[v]*8)

    def audio(self,f,values,trim=0):
        sr=16000
        raw=np.zeros(sr*5)
        for (start,_,k),v in zip(self.notes,values):
            i=round(sr*start)
            t=np.arange(sr//6)/sr
            raw[i:i+len(t)]=.15*10**((.15*(v-80)+trim)/20)*np.sin(t*2*np.pi*(210+k))
        wavfile.write(f,sr,np.column_stack((raw,-raw)).astype('f'))

    def render(self,d,midi,values,identity='same'):
        d.mkdir(exist_ok=True)
        self.audio(d/'stem.wav',values)
        report=dict(id=identity,source_sha256=touch.digest(midi),sha256=touch.digest(d/'stem.wav'))
        (d/'report.json').write_text(json.dumps(report),encoding='utf8')

    def test_velocity_only_tempo_gains_and_recall(self):
        old=self.draft.read_bytes()
        result=touch.fit(self.draft,self.ref,self.trials,self.fit)
        self.assertEqual([e['velocity'] for e in result['events']],self.target)
        self.assertEqual(self.draft.read_bytes(),old)
        proposed=self.fit/'touch.mid'
        seq=mido.MidiFile(proposed)
        touch.velocities(seq,[80]*8)
        seq.save(self.folder/'restored.mid')
        self.assertEqual((self.folder/'restored.mid').read_bytes(),old)
        self.render(self.fit/'after',proposed,self.target)
        check=touch.fit(self.draft,self.ref,self.trials,self.folder/'check',self.fit/'after')
        self.assertLess(check['after_db'],.01)
        self.assertEqual(check['status'],'compare_by_ear')
        with self.assertRaises(FileExistsError):
            touch.fit(self.draft,self.ref,self.trials,self.fit)

    def test_nonresponsive_and_unreliable(self):
        for v in touch.LEVELS:
            self.render(self.trials/f'v{v}',self.trials/f'v{v}.mid',[v]*4+[80]*4)
        result=touch.fit(self.draft,self.ref,self.trials,self.fit)
        self.assertEqual(result['responsive'],4)
        self.assertFalse((self.fit/'touch.mid').exists())
        self.assertEqual(result['status'],'no_change')

    def test_worse_render_keeps_original(self):
        touch.fit(self.draft,self.ref,self.trials,self.fit)
        self.render(self.fit/'after',self.fit/'touch.mid',[160-v for v in self.target])
        result=touch.fit(self.draft,self.ref,self.trials,self.folder/'check',self.fit/'after')
        self.assertGreater(result['after_db'],result['before_db'])
        self.assertEqual(result['status'],'keep_original')

    def test_mismatched_preset_and_recording(self):
        self.render(self.trials/'v52',self.trials/'v52.mid',[52]*8,'wrong')
        with self.assertRaisesRegex(ValueError,'预设'):
            touch.fit(self.draft,self.ref,self.trials,self.fit)
        self.audio(self.trials/'v52/stem.wav',[71]*8)
        with self.assertRaisesRegex(ValueError,'不一致'):
            touch.fit(self.draft,self.ref,self.trials,self.fit)

    def test_refuse_user_dynamics_or_chords(self):
        seq=mido.MidiFile(self.draft)
        seq.tracks[1][1].velocity=81
        seq.save(self.folder/'user.mid')
        with self.assertRaisesRegex(ValueError,'强弱'):
            touch.prepare(self.folder/'user.mid',self.fit)
        seq.tracks[1][1].velocity=80
        seq.tracks[1].insert(2,mido.Message('note_on',note=72,velocity=80))
        seq.save(self.folder/'chord.mid')
        with self.assertRaisesRegex(ValueError,'复音'):
            touch.prepare(self.folder/'chord.mid',self.fit)

    def test_refuse_short_or_clipped_reference(self):
        for data in (np.zeros(100),np.ones(80000)):
            wavfile.write(self.ref,16000,data.astype('f'))
            with self.assertRaises(ValueError):
                touch.fit(self.draft,self.ref,self.trials,self.fit)

    def test_signed_pcm_positive_and_negative_limits(self):
        for size in (2,3,4):
            top=2**(8*size-1)-1
            for value in (top,-top-1,top-1,-top):
                with self.subTest(width=size, sample=value):
                    samples=bytearray(80000*size)
                    pos=round(self.notes[1][0]*16000)*size
                    samples[pos:pos+size]=value.to_bytes(size,'little',signed=True)
                    with wave.open(str(self.ref),'wb') as stream:
                        stream.setparams((1,size,16000,0,'NONE',''))
                        stream.writeframes(samples)
                    if value in (top,-top-1):
                        with self.assertRaisesRegex(ValueError,'满幅'):
                            touch.fit(self.draft,self.ref,self.trials,self.fit)
                        self.assertFalse(self.fit.exists())
                    else:
                        self.assertEqual(len(touch.measure(self.ref,self.notes)),8)
