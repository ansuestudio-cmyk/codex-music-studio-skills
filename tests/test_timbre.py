"""Synthetic isolated-note comparisons. No host, plug-ins or user data."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np


SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/daw-audition/scripts'
with patch.object(sys, 'path', [str(SCRIPTS)] + sys.path):
    import timbre

SR = 44100
T = np.arange(SR) / SR


def tone(hz, t=T):
    return .2*np.sin(2*np.pi*hz*t)


class TimbreTests(unittest.TestCase):
    def setUp(self):
        self.x = tone(440)
        self.ref = timbre.features(self.x)

    def test_gain_delay_and_json_roundtrip(self):
        shifted = np.pad(self.x*.025, (4872, 0))
        original = shifted.copy()
        actual = timbre.features(shifted)
        np.testing.assert_equal(shifted, original)
        restored = json.loads(json.dumps(actual, allow_nan=False))
        self.assertEqual(timbre.distance(actual, restored), 0.)
        self.assertLess(timbre.distance(self.ref, restored), 1e-6)
        self.assertAlmostEqual(actual['onset_ms']-self.ref['onset_ms'], 4872*1000/SR, places=3)

    def test_rates_and_periods(self):
        for sr, f in ((32000, 55.), (44100, 98.), (48000, 440.), (96000, 1300.)):
            with self.subTest(sr=sr, f=f):
                x = tone(f, np.arange(sr)/sr)
                r = timbre.features(x, sr)
                self.assertAlmostEqual(r['f0_hz'], f, delta=.15)
                self.assertGreater(r['pitch_confidence'], .95)
                self.assertGreater(r['harmonic_fraction'], .97)

    def test_dominant_partial_is_not_treated_as_fundamental(self):
        rich = timbre.features(.04*tone(220) + tone(440) + .45*tone(660))
        self.assertAlmostEqual(rich['f0_hz'], 220., delta=.1)
        self.assertGreater(rich['partial_power'][1], rich['partial_power'][0])
        self.assertGreater(rich['partial_power'][2], rich['partial_power'][0])

    def test_signed_tuning_and_symmetry(self):
        for cents in (-30, 14, 80):
            candidate = timbre.features(tone(440*2**(cents/1200)))
            report = timbre.compare(self.ref, candidate)
            self.assertAlmostEqual(report['pitch_delta_cents'], cents, delta=.15)
            self.assertAlmostEqual(report['distance'], timbre.distance(candidate, self.ref))
            self.assertTrue(report['advice'])
            json.dumps(report, allow_nan=False)

    def test_noise_and_spectral_flatness(self):
        x = np.random.default_rng(2).normal(0, .05, size=SR)
        noise = timbre.features(x)
        self.assertIsNone(noise['f0_hz'])
        self.assertIsNone(noise['harmonic_fraction'])
        self.assertTrue(noise['warnings'])
        self.assertGreater(noise['flatness'], .35)
        self.assertGreater(timbre.distance(self.ref, noise),
                           timbre.distance(self.ref, timbre.features(self.x + .05*x)))

    def test_onset_and_sustain(self):
        slow = timbre.features(self.x*np.minimum(1, T/.15))
        self.assertAlmostEqual(slow['attack_ms'], 120., delta=15)
        self.assertGreater(timbre.compare(self.ref, slow)['components']['envelope'], .3)
        pluck = timbre.features(self.x*np.exp(-6*T))
        self.assertGreater(timbre.compare(self.ref, pluck)['components']['envelope'], .4)

    def test_first_stable_note_and_changing_timbre(self):
        phrase = timbre.features(np.where(T < .5, self.x, tone(660)))
        self.assertAlmostEqual(phrase['f0_hz'], 440., delta=.1)
        self.assertGreater(phrase['pitch_span_cents'], 600.)
        layer = self.x + np.where(T >= .32, tone(1320), 0.)
        r = timbre.compare(self.ref, timbre.features(layer))
        self.assertIn(r['spectrum_window_ms'], (400, 700))
        self.assertGreater(r['components']['spectrum'], .1)

    def test_antiphase_and_pan_do_not_confuse_pitch(self):
        opposite = timbre.features(np.column_stack((self.x, -self.x)))
        one_side = timbre.features(np.column_stack((self.x, self.x*0)))
        self.assertAlmostEqual(opposite['f0_hz'], 440., delta=.2)
        self.assertAlmostEqual(opposite['lr_correlation'], -1.)
        self.assertAlmostEqual(opposite['side_fraction'], 1.)
        self.assertIsNone(one_side['lr_correlation'])
        self.assertGreater(timbre.compare(self.ref, opposite)['components']['stereo'], .5)

    def test_invalid_audio(self):
        for x in (np.zeros(SR), np.ones(SR)*.25, np.array([np.inf]*SR),
                  self.x[:500], self.x.astype('int16'), np.ones((2, SR))):
            with self.assertRaises(ValueError):
                timbre.features(x)

    def test_cli_ranking_and_skips(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = [root / f'{name}.wav' for name in ('ref','different','near','silence')]
            for path, x in zip(files, (self.x, tone(660), self.x*.6, self.x*0)):
                with wave.open(str(path), 'wb') as f:
                    f.setparams((1, 2, SR, 0, 'NONE', 'NONE'))
                    f.writeframes((32767*x).astype('<i2').tobytes())
            command = [sys.executable, '-IB', SCRIPTS / 'timbre.py', *files, '--full']
            result = subprocess.run(command, capture_output=True)
            self.assertEqual(result.returncode, 2, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual([r['file'] for r in report['ranked']], [str(files[2]), str(files[1])])
            self.assertEqual(report['errors'][0]['file'], str(files[3]))
            self.assertEqual(len(report['band_edges_hz']), len(report['features']['spectra'][0]['bands'])+1)

    def run_cli(self, audio, *args):
        from scipy.io import wavfile
        with tempfile.TemporaryDirectory() as directory:
            files = [Path(directory)/f'{name}.wav' for name in audio]
            for path, clip in zip(files, audio.values()):
                wavfile.write(path,SR,clip.astype(np.float32))
            result = subprocess.run([sys.executable,'-IB',SCRIPTS/'timbre.py',*files,*args],capture_output=True)
            self.assertTrue(result.stdout,result.stderr)
            return result.returncode, json.loads(result.stdout)

    def test_cli_guarded_ranking_and_reference_rejection(self):
        env = np.clip((T-.04)*100,0,1)*np.clip((.92-T)*20,0,1)
        ref = self.x*env
        bleed = (self.x + .5*tone(585))*env
        code, result = self.run_cli(dict(ref=ref,dirty=bleed,clean=ref*.5),'--key','69','--noise-policy','auto')
        self.assertEqual(code,2)
        self.assertEqual(len(result['ranked']),1)
        self.assertFalse(result['slice_check']['issues'])
        self.assertTrue(result['errors'][0]['slice_check']['issues'])
        self.assertLess(result['ranked'][0]['raw_fit_distance'],1e-6)
        code, result = self.run_cli(dict(dirty=bleed,clean=ref),'--key','69')
        self.assertEqual(code,1)
        self.assertEqual(result['ranked'],[])
        self.assertTrue(result['slice_check']['issues'])

    def test_cli_recovers_a_color_change_between_v1_windows(self):
        # Between the old 400 and 700 ms frames, swap the fundamental
        # for a brighter harmonic while keeping the same nominal level.
        phase = 2*np.pi*np.arange(SR)/110
        env = np.clip((T-.04)*100,0,1)*np.clip((.92-T)*20,0,1)
        def note(delay=None):
            mix = np.full(SR,.02 if delay else 0.)
            if delay is not None:
                lo,hi = [round((edge+.04+delay)*SR/220)*220 for edge in (.48,.62)]
                mix[lo:hi] = .8
            return .2*env*(np.cos(mix)*np.sin(phase)+np.sin(mix)*np.sin(4*phase))
        code, report = self.run_cli(dict(ref=note(0),missing=note(),near=note(.005)),'--full')
        self.assertEqual(code,0)
        best, other = report['ranked']
        self.assertEqual(Path(best['file']).stem,'near')
        self.assertGreater(best['distance'],other['distance'])
        self.assertLess(best[report['rank_by']],other[report['rank_by']])
        self.assertTrue(470 <= other['motion']['peak_delta_ms'] <= 635)
