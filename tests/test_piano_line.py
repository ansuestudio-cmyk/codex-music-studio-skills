"""Deterministic mechanical-piano stressors. No presets, score input or host."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

HERE = Path(__file__).resolve().parents[1]/'skills/daw-audition/scripts'
with patch.object(sys,'path',[str(HERE)]+sys.path):
    import piano_line


def phrase(keys, gains, sr, *, missing=False):
    """Inharmonic struck tones, short attack noise and damped overlapping tails."""
    rng = np.random.default_rng(8537)
    t = np.arange(sr)/sr
    samples = np.zeros(round((1.2+.25*len(keys))*sr))
    for i,(key,gain) in enumerate(zip(keys,gains)):
        start = round((.15+.25*i)*sr)
        hz = 440*2**((key-69)/12)
        tone = .1*rng.normal(size=len(t))*np.exp(-220*t)
        for order,level in enumerate([0 if missing else 1.,1.,.52,.42,.26,.25,.23,.16],1):
            partial = order*hz*np.sqrt(1+.00045*(order**2-1))
            tone += level*np.sin(2*np.pi*partial*t)*np.exp(-t*(1+.4*order))
        envelope = np.minimum(1,t/.003)*np.exp(-np.maximum(0,t-.14)/.11)
        samples[start:start+len(t)] += gain*tone*envelope
    return samples


class PianoLineTests(unittest.TestCase):
    def test_second_partial_dominates_stretched_bass(self):
        keys = [23,28,33,37,41,47]
        x = phrase(keys,[.12]*len(keys),24000,missing=True)
        result = piano_line.trace(x,24000)
        self.assertEqual([n['key'] for n in result['events']],keys)
        self.assertTrue(any(c['kind']=='weak_fundamental' for c in result['cautions']))

    def test_same_key_new_stroke_and_octave_jump_with_channel_inversion(self):
        keys = [57,57,69,57]
        x = phrase(keys,.2*(np.array([37,108,88,77])/108)**1.4,44100)
        stereo = np.column_stack([x,-x])
        original = stereo.copy()
        result = piano_line.trace(stereo,44100,start=1.6)
        events = result['events']
        self.assertEqual(result['mode'],'piano_line')
        self.assertEqual([n['key'] for n in events],keys)
        np.testing.assert_allclose([n['time'] for n in events],1.75+np.arange(4)*.25,atol=.015)
        self.assertTrue(all(n['length_estimated'] and n['off']>n['time'] for n in events))
        self.assertTrue(all(a['off']<=b['time'] for a,b in zip(events,events[1:])))
        np.testing.assert_array_equal(original,stereo)

    def test_beating_bass_tail_is_not_a_new_key(self):
        sr = 24000
        t = np.arange(3*sr)/sr
        for key in (21,23,28,33):
            with self.subTest(key=key):
                p = 2*np.pi*440*2**((key-69)/12)*t
                x = .2*np.sin(p)+.14*np.sin(1.003*p)+.12*np.sin(2.001*p)+.08*np.sin(3.003*p)
                x *= np.clip((t-.1)/.002,0,1)*np.exp(-t*.8)
                events = piano_line.trace(x,sr)['events']
                self.assertEqual([e['key'] for e in events],[key])

    def test_clicks_and_unpitched_hammer_are_not_notes(self):
        sr = 24000
        t = np.arange(sr)/sr
        noise = np.random.default_rng(95431).normal(0,.12,len(t))
        for x in (noise,noise*np.exp(-t*40),.2*(np.arange(sr)%4800==0)):
            result = piano_line.trace(x,sr)
            self.assertFalse(result['events'])
            self.assertTrue(result['uncertain_s'])

    def test_high_common_partials_alone_cannot_imply_a_bass(self):
        t = np.arange(24000)/24000
        x = .2*(np.sin(2*np.pi*440*t)+np.sin(2*np.pi*550*t))
        result = piano_line.trace(x,24000)
        self.assertFalse(result['events'])
        self.assertTrue(result['uncertain_s'])

    def test_reject_invalid_shapes_and_nonfinite_audio(self):
        for x in (np.empty(0), np.zeros((12000,3)), np.zeros((12000,1,1)), np.full(12000,np.inf)):
            with self.assertRaises(ValueError):
                piano_line.trace(x,12000)
