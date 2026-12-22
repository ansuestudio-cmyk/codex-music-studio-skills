"""Synthetic MIDI and stereo signals. No DAW, VST or user library needed."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mido
import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / 'skills' / 'daw-audition' / 'scripts'
with patch.object(sys, 'path', [str(SCRIPTS)] + sys.path):
    import audition
    import compare

SR = audition.SR


def tone(hz, duration=2, amplitude=.1, phase=0):
    t = np.arange(round(SR * duration)) / SR
    y = amplitude * np.sin(2 * np.pi * hz * t + phase)
    return np.column_stack([y, y]).astype('float32')


class PhraseTests(unittest.TestCase):
    def read(self, *messages):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'phrase.mid'
            midi = mido.MidiFile(ticks_per_beat=480)
            midi.add_track().extend(messages)
            midi.save(path)
            return audition.notes(path)

    def test_tempo_change_and_expression(self):
        ev, length = self.read(
            mido.Message('note_on', note=60, channel=1),
            mido.MetaMessage('set_tempo', tempo=1000000, time=480),
            mido.Message('control_change', channel=1, control=1, value=60, time=120),
            mido.Message('pitchwheel', channel=1, pitch=1024, time=120),
            mido.Message('note_on', note=60, channel=1, velocity=0, time=240))
        self.assertEqual([s for _, s in ev], [0, .75, 1, 1.5])
        self.assertEqual([m[0] for m, _ in ev], [0x91, 0xb1, 0xe1, 0x91])
        self.assertAlmostEqual(length, 4.3)

    def test_other_routes_and_preset_changes_rejected(self):
        for msg in [mido.Message('control_change', control=64, channel=1),
                    mido.MetaMessage('midi_port', port=1),
                    mido.Message('program_change'), mido.Message('sysex'),
                    mido.Message('control_change', control=0),
                    mido.Message('control_change', control=32)]:
            with self.subTest(msg=msg), self.assertRaises(ValueError):
                self.read(mido.Message('note_on'), msg, mido.Message('note_off', time=480))

    def test_invalid_phrase(self):
        for messages in [[mido.Message('note_on')], [mido.Message('note_off')],
                         [mido.Message('note_on'), mido.Message('note_off', time=28801)],
                         [mido.MetaMessage('set_tempo', tempo=0), mido.Message('note_on'),
                          mido.Message('note_off', time=480)]]:
            with self.subTest(messages=messages), self.assertRaises(ValueError):
                self.read(*messages)

    def test_non_audio_rejected(self):
        for x in [np.zeros((10, 2)), np.ones((10, 2)) * .01, np.array([[0., np.nan]])]:
            with self.assertRaises(ValueError):
                audition.stats(x)


@unittest.skipUnless(shutil.which('ffmpeg'), 'requires FFmpeg loudnorm')
class MeterTests(unittest.TestCase):
    def test_attack_at_sample_zero_preserves_spectrum(self):
        x = np.zeros((8193, 2))
        x[0] = .5
        a = compare.measure(x)
        b = compare.measure(x[::-1])
        self.assertGreater(sum(a['band_power_percent'].values()), 90.)
        self.assertEqual(a['band_power_percent'], b['band_power_percent'])
        self.assertEqual(a['relative_onset_ms'], 0)

    def test_ebu_reference_and_intersample_peak(self):
        # EBU Tech 3341 stereo reference tone and fs/4, 45-degree peak test.
        level, _ = audition.loudness(tone(1000, amplitude=10**(-23/20)))
        self.assertAlmostEqual(level, -23., delta=.11)
        x = tone(SR / 4, amplitude=.5, phase=np.pi/4)
        ramp = np.linspace(0, 1, SR // 100)[:, None]
        x[:len(ramp)] *= ramp
        x[-len(ramp):] *= ramp[::-1]
        r = compare.measure(x)
        self.assertAlmostEqual(r['peak_dbfs'], -9.03, delta=.02)
        self.assertAlmostEqual(r['true_peak_dbtp'], -6.02, delta=.2)

    def test_antiphase_and_one_sided(self):
        x = tone(1000)
        x[:, 1] *= -1
        r = compare.measure(x)
        self.assertEqual(r['lr_correlation'], -1)
        self.assertEqual(r['mono_rms_delta_db'], -160)
        x[:, 1] = 0
        r = compare.measure(x)
        self.assertIsNone(r['lr_correlation'])
        self.assertAlmostEqual(r['mono_rms_delta_db'], -3.01, places=2)

    def test_short_clip_falls_back_for_every_candidate(self):
        records = [dict(name='long'), dict(name='short')]
        clips = [tone(50), tone(4000, duration=.2)]
        issues = []
        info = audition.balance(clips, records, issues)
        self.assertEqual(issues, [])
        self.assertEqual(info['metric'], 'RMS dBFS')
        self.assertIn('fallback', info)
        self.assertIsNone(records[1]['pre_gain_lufs_i'])
        for r in records:
            self.assertAlmostEqual(r['output_rms_dbfs'], info['target'], delta=.02)

    def test_no_limiting_on_a_high_crest_factor_signal(self):
        x = tone(1000, amplitude=.002)
        x[100] = .96
        records = [dict(name='crest')]
        issues = []
        info = audition.balance([x], records, issues)
        self.assertLess(info['target'], -21)
        self.assertLess(records[0]['output_true_peak_dbtp'], -1)
        self.assertEqual(issues, [])

    def test_post_quantization_correction_requires_actual_improvement_and_headroom(self):
        for meter,accept in [((-21.1,-11),True),((-20,-11),False),((-21.,-.5),False)]:
            x=np.linspace(-.2,.2,44100,dtype='float32').reshape(-1,2)
            original=x.copy()
            row=dict(name='synth')
            issues=[]
            with patch.object(audition,'loudness',side_effect=[(-21.,-10),(-21.5,-10),meter]):
                audition.balance([x],[row],issues,fade_tail=False)
            self.assertEqual(bool(issues),not accept)
            self.assertEqual(row['gain_db'],.5 if accept else 0.)
            np.testing.assert_allclose(x,original*10**(row['gain_db']/20),rtol=1e-6)

    def test_compare_local_renders_end_to_end(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'paired'
            files = [Path(folder) / f'{hz}.wav' for hz in (50, 1000, 4000)]
            for f in files:
                audition.write(f, tone(int(f.stem)))
            cmd = [sys.executable, '-IB', SCRIPTS / 'compare.py', *files, '--match-out', out]
            p = subprocess.run(cmd, capture_output=True, check=True)
            report = json.loads((out / 'report.json').read_bytes())
            self.assertEqual(json.loads(p.stdout), report)
            self.assertEqual(report['level'], 'LUFS-I')
            self.assertEqual(report['issues'], [])
            self.assertTrue((out / 'compare.wav').exists())
            clips = report['clips']
            self.assertEqual(len({r['raw_rms_dbfs'] for r in clips}), 1)
            self.assertGreater(np.ptp([r['source_metrics']['lufs_i'] for r in clips]), 7.5)
            self.assertLess(np.ptp([r['output_lufs_i'] for r in clips]), .25)
            for i, r in enumerate(clips, 1):
                signal = audition.decode(out / f'{i:02d}-clip.wav', 3)
                self.assertEqual(audition.loudness(signal)[0], r['output_lufs_i'])
            refusal = subprocess.run(cmd, capture_output=True)
            self.assertEqual(refusal.returncode, 1)
            self.assertIn('error', json.loads(refusal.stdout))
