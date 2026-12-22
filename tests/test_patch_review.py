"""Controlled stereo, timing, pitch and level checks. No host or presets."""
from pathlib import Path
import json
import sys
import unittest
from unittest.mock import patch

import numpy as np


SCRIPTS = Path(__file__).resolve().parents[1] / 'skills'
with patch.object(sys, 'path', [str(SCRIPTS/'daw-synthesis/scripts'),
                                str(SCRIPTS/'daw-audition/scripts')] + sys.path):
    import matching
    import timbre


class PatchReviewTests(unittest.TestCase):
    sr = 44100

    def setUp(self):
        self.t = np.arange(self.sr) / self.sr - .04
        self.env = np.clip(self.t / .005, 0, 1) * np.clip((.86-self.t)/.05, 0, 1)

    def tone(self, *, pan=0., harmonic=0., bend=0., hz=330.):
        t = self.t
        event = np.exp(-((t-.54)/.04)**4)
        phase = np.cumsum(2*np.pi*hz/self.sr * 2**(bend*event/1200))
        x = .2 * self.env * (np.sin(phase) + harmonic*np.sin(4*phase))
        angle = np.pi/4 + pan*np.sin(2*np.pi*5*t)
        return np.column_stack((x*np.cos(angle), x*np.sin(angle)))

    def profile(self, x):
        return matching.profile(x, self.sr)

    def test_reverse_pan_sweep_cannot_hide_in_average_channel_power(self):
        x = self.tone(pan=.64)
        a = self.profile(x)
        other = self.profile(x[:, ::-1])
        near = self.profile(self.tone(pan=.64, harmonic=.035))
        self.assertLess(timbre.distance(a, other), timbre.distance(a, near))
        self.assertLess(matching.score(a, near), matching.score(a, other))
        result = matching.comparison(a, other)
        self.assertGreater(result['motion']['spatial'], .1)
        self.assertAlmostEqual(result['single_note_v1'], timbre.distance(a, other))
        self.assertAlmostEqual(result['distance'], matching.score(a, other))
        json.dumps(result, allow_nan=False)

    def test_width_and_polarity_invariant_to_global_gain_and_sign(self):
        x = self.tone()[:, 0]
        a = self.profile(x)
        mono = self.profile(np.column_stack((-x, -x)) * .2)
        flipped = self.profile(np.column_stack((x, -x)))
        self.assertAlmostEqual(matching.score(a, mono), 0., places=8)
        self.assertGreater(matching.movement(a, flipped)['spatial'], .1)
        self.assertAlmostEqual(a['peak_frame_rms_dbfs'], flipped['peak_frame_rms_dbfs'])

    def test_channel_swap_with_equal_power_and_stereo_width(self):
        for sr, hz, lag in ((44100, 220., 24), (48000, 440., -26)):
            t = np.arange(sr)/sr - .04
            angle = 2*np.pi*hz*t
            env = .2*np.clip(t/.012,0,1)*np.clip((.84-t)/.08,0,1)

            def delayed(harmonic):
                x = env*(np.sin(angle)+.1*np.sin(2*angle)+harmonic*np.sin(4*angle))
                return np.column_stack((x, np.roll(x, lag)))

            x = delayed(0.)
            ref = matching.profile(x, sr)
            close = matching.profile(delayed(.02), sr)
            reversed_lr = matching.profile(x[:, ::-1], sr)
            self.assertAlmostEqual(ref['side_fraction'], reversed_lr['side_fraction'])
            result = matching.comparison(ref, reversed_lr, triggered=True)
            self.assertLess(matching.score(ref, close, triggered=True), result['distance'])
            self.assertGreater(result['motion']['phase'], .5)
            self.assertFalse(result['motion']['phase_uncertain'])
            self.assertAlmostEqual(matching.score(reversed_lr, ref, triggered=True), result['distance'])
            self.assertAlmostEqual(matching.score(ref, matching.profile(-x*.2,sr)), 0., places=8)
            json.dumps(result, allow_nan=False)

    def test_ambiguous_phase_does_not_steer_fit(self):
        t = self.t
        left = .2*self.env*np.sin(2*np.pi*330*t)
        right = .2*self.env*np.cos(2*np.pi*330*t)
        for case, stereo in (
                ('detune', np.column_stack((left, .2*self.env*np.cos(2*np.pi*336*t)))),
                ('faint', np.column_stack((left, .04*right))),
                ('short', np.column_stack((left, right))*np.clip((.08-t[:,None])/.01,0,1)),
                ('independent', np.random.default_rng(5741).normal(0,.1,(len(t),2)))):
            with self.subTest(case=case):
                ref, other = self.profile(stereo), self.profile(stereo[:, ::-1])
                result = matching.comparison(ref, other)
                motion = result['motion']
                self.assertIsNone(motion['phase'])
                self.assertTrue(motion['phase_uncertain'])
                self.assertTrue(any('未计相位差' in s for s in result['warnings']))
                expected = result['single_note_v1'] + timbre.WEIGHTS['envelope'] * (
                    motion['level'] - result['components']['envelope'])
                self.assertAlmostEqual(result['base_adjusted'], expected)

    def test_pan_and_polarity_are_not_quadrature(self):
        x = self.tone()[:,0]
        for gain in (.4, -1., 0.):
            a = np.column_stack((x, x*gain))
            result = matching.comparison(self.profile(a), self.profile(a[:, ::-1]))
            motion = result['motion']
            self.assertFalse(motion['phase_uncertain'])
            self.assertAlmostEqual(motion['phase'] or 0., 0., places=9)
            self.assertEqual(any('负相关' in s for s in result['warnings']), gain < 0)

    def test_bend_and_return_between_sparse_windows(self):
        a = self.profile(self.tone(bend=62.))
        near = self.profile(self.tone(bend=62., harmonic=.025))
        flat = self.profile(self.tone())
        self.assertLess(matching.score(a, near), matching.score(a, flat))
        motion = matching.movement(a, flat)
        self.assertGreater(motion['bend'], .05)
        self.assertAlmostEqual(motion['peak_delta_ms'], 540., delta=50.)
        for hz in (55., 1320.):
            note = self.profile(self.tone(hz=hz))
            self.assertIsNone(matching.movement(note, note)['bend'])

    def test_onset_offset_only_matters_with_a_shared_trigger(self):
        x = self.tone()
        n = round(.08*self.sr)
        a, late = self.profile(x), self.profile(np.pad(x[:-n], ((n,0),(0,0))))
        near = self.profile(self.tone(harmonic=.024))
        self.assertLess(matching.score(a, late), matching.score(a, near))
        fit = matching.evaluate([dict(target=a, info={})], [late])
        self.assertGreater(fit['distance'], matching.score(a, near, triggered=True))
        self.assertAlmostEqual(fit['distance'], matching.score(late, a, triggered=True))
        detail = matching.comparison(a, late, triggered=True)
        self.assertAlmostEqual(detail['motion']['onset_delta_ms'], 80., delta=.1)
        self.assertAlmostEqual(detail['distance'], fit['distance'])

    def test_stereo_delay_hidden_by_mono_fold_down(self):
        x = self.tone(hz=440.)
        wet = x.copy()
        for channel, delay in enumerate((.09, .09+.5/440)):
            k = round(delay*self.sr)
            wet[k:, channel] += 10**(-9/20) * x[:-k, channel]
        echo = wet-x
        self.assertLess(np.std(echo.mean(axis=1)), .1*np.std(echo))
        ref = self.profile(x)
        near = self.profile(self.tone(hz=440., harmonic=.02))
        self.assertLess(matching.score(ref, near), matching.score(ref, self.profile(wet)))

    def test_velocity_mapping_requires_a_second_register_and_hard_strikes(self):
        infos, near, swapped = [], [], []
        for i, (key, velocity) in enumerate(((57,37),(69,37),(57,108),(69,108))):
            hz = 440*2**((key-69)/12)
            level = velocity / 127
            low = .4 if velocity > 90 and key == 57 else 0.
            high = .4 if velocity > 90 and key == 69 else 0.
            def note(amount):
                return self.profile(level*self.tone(hz=hz, harmonic=amount))
            infos.append(dict(target=note(low), info=dict(key=key, velocity=velocity,
                              file='take.wav', start=i, seconds=1, hold=.81)))
            near.append(note(low+.012))
            swapped.append(note(high))
        def loss(group, count):
            return matching.evaluate(infos[:count], group[:count])['distance']
        self.assertLess(loss(swapped,2), loss(near,2))
        self.assertGreater(loss(swapped,4), loss(near,4))

    def test_late_accent_does_not_redefine_an_identical_note_attack(self):
        x = self.tone()
        late = np.exp(-((self.t-.56)/.035)**4)[:,None]
        a = self.profile(x*(1+.105*late))
        b = self.profile(x*(1+.12*late))
        result = matching.comparison(a, b)
        self.assertGreater(abs(result['attack_delta_ms']), 400.)
        self.assertLess(result['distance'], matching.score(a, self.profile(x)))
        self.assertLess(result['base_adjusted'], result['single_note_v1'])

    def test_frame_peak_parseval_including_coincident_low_band_edges(self):
        for sr in (32000, 44100, 48000, 64000, 96000):
            x = .25 * np.sin(2*np.pi*93.75*np.arange(sr)/sr)
            value = matching.profile(x, sr)
            half = round(.016*sr)
            window = np.hanning(2*half)
            y = np.pad((x-x.mean())[round(value['onset_ms']*sr/1000):], half)
            centers = np.rint(np.arange(0, len(y)-2*half, .008*sr)).astype(int)
            power = max(np.sum((y[i:i+2*half]*window)**2) for i in centers)/np.sum(window**2)
            self.assertAlmostEqual(value['peak_frame_rms_dbfs'], 10*np.log10(power), places=8)
