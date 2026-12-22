"""Reference weighting regressions without loading a commercial instrument."""
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np


ROOT = Path(__file__).resolve().parents[1]/'skills'/'daw-synthesis'
with patch.object(sys, 'path', [str(ROOT/'scripts')]+sys.path):
    import synth


def note(hz=330., polarity=1):
    t = np.arange(synth.SR)/synth.SR
    env = np.clip((t-.04)*40, 0, 1) * np.clip((.82-t)*8, 0, 1)
    x = env*sum(.15/i*np.sin(2*np.pi*hz*i*t) for i in range(1, 13))
    return np.column_stack((x, polarity*x))


class NoiseGuardTests(unittest.TestCase):
    def setUp(self):
        self.white = np.random.default_rng(19831).normal(0, .009, (synth.SR, 2))

    def test_sustained_hiss_does_not_win_exact_match(self):
        for hz, sign in ((196., 1), (330., -1), (659.25, 1)):
            with self.subTest(hz=hz, sign=sign):
                clean = note(hz, sign)
                noisy = clean + self.white
                original = noisy.copy()
                raw = synth.features(noisy)
                target, log = synth.reference_target(noisy, synth.SR, raw)
                self.assertTrue(log['weighted'])
                self.assertLess(synth.distance(target, synth.features(clean)), synth.distance(target, raw))
                np.testing.assert_array_equal(noisy, original)
                self.assertAlmostEqual(target['f0_hz'], hz, delta=1.)

    def test_transient_bow_bright_tone_and_unpitched_noise_are_not_processed(self):
        bow = note()
        bow[1700:4600] += self.white[1700:4600]*5
        for x in (bow, note(740.), self.white):
            raw = synth.features(x)
            target, log = synth.reference_target(x, synth.SR, raw)
            self.assertIs(target, raw)
            self.assertFalse(log['weighted'])

    def test_fit_uses_weighted_target_but_auditions_original_recording(self):
        clean, hiss = note(), self.white.copy()
        hiss[:round(.04*synth.SR)] = 0
        recording = clean+hiss

        class Voice:
            def __init__(self, _, preset=None):
                self.plugin = self
                self.level = float(preset.read_bytes()) if preset else 0.

            def param(self, _):
                return SimpleNamespace(raw_value=self.level)

            def describe(self, _):
                return {'Level': {'raw': self.level}}

            @property
            def preset_data(self):
                return str(self.level).encode()

            def play(self, values, events, duration):
                self.level = values.get('Level', self.level)
                return clean+self.level*hiss

        for mode in ('auto', 'intentional'):
            signal = dict(info=dict(key=64, velocity=85), audio=recording, target=synth.features(recording),
                          duration=1., events=[])
            plan = dict(synth='vital', fixed={}, search={'Level':[0,1]}, initial={'Level':1},
                        budget=20, noise_policy=mode)
            with tempfile.TemporaryDirectory() as tmp, patch.object(synth, 'Instrument', Voice), \
                    patch.object(synth, 'examples', return_value=([signal],[])), \
                    patch.object(synth, 'export', return_value={'issues':[]}) as export:
                out = Path(tmp)
                result = synth.fit_patch(plan, out, out)
                np.testing.assert_array_equal(export.call_args.args[2][0], recording)
                self.assertEqual(result['comparisons'][0]['noise_weighted'], mode=='auto')
                report = json.loads((out/'report.json').read_bytes())
                self.assertEqual('raw_distances' in report['notes'][0], mode=='auto')
                level = report['requested']['Level']
                if mode == 'auto':
                    self.assertLess(level, .25)
                else:
                    self.assertEqual(level, 1.)

    def test_explicit_intentional_noise_and_invalid_policy(self):
        x = note() + self.white
        raw = synth.features(x)
        target, log = synth.reference_target(x, synth.SR, raw, 'intentional')
        self.assertIs(target, raw)
        self.assertFalse(log['weighted'])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'fit.json'
            for mode in ('intentional', 'auto', 'off', None, False):
                path.write_text(json.dumps(dict(synth='vital', noise_policy=mode)))
                if mode in ('intentional', 'auto'):
                    self.assertEqual(synth.read_plan(path)['noise_policy'], mode)
                else:
                    with self.assertRaises(ValueError):
                        synth.read_plan(path)
