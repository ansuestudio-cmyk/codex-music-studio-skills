"""Protocol, concealment and score tests. No fixed answer set in the distribution."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

with patch.object(sys, 'path', [str(Path(__file__).parent.resolve()), *sys.path]):
    import listening_bench as bench


class BenchTests(unittest.TestCase):
    def test_balance_and_seed(self):
        rows = bench.cases(np.random.default_rng(123))
        self.assertEqual(rows, bench.cases(np.random.default_rng(123)))
        self.assertNotEqual(rows, bench.cases(np.random.default_rng(456)))
        for category in bench.CLASSES:
            group = [delta for c, delta in rows if c == category]
            self.assertEqual(len(group), 4)
            if category in bench.CHANGES:
                self.assertEqual(sum(d[category] > 0 for d in group), 2)
                self.assertEqual(len({abs(d[category]) for d in group}), 4)

    def test_pcm_trials_and_private_key_separation(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'trials'
            bench.generate(out, 'holdout', 300)
            key = bench.read_json(out / 'private' / 'key.json')
            for uid, row in key['trials'].items():
                target = out / 'public' / uid
                plan = bench.read_json(target / 'plan.json')
                self.assertEqual(set(plan), {'a', 'b', 'tempo'})
                self.assertEqual(set(plan['a']['stems']), set(bench.STEMS))
                self.assertEqual(len(list(target.iterdir())), 9)
                for role in ('mix', *bench.STEMS):
                    pair = [wavfile.read(target / f'{s}-{role}.wav')[1] for s in 'ab']
                    path = out / 'audio' / 'single' / f'{uid}-{role}.wav'
                    sr, ab = wavfile.read(path)
                    self.assertEqual(sr, 24000)
                    self.assertEqual(ab.dtype, np.int16)
                    np.testing.assert_array_equal(ab, bench.concatenate(pair, .35))
                    changed = 'gain' in row['deltas'] or role in row['deltas']
                    if role == 'mix':
                        changed = bool(row['deltas'])
                    self.assertEqual(not np.array_equal(*pair), changed)
                    if role == 'snare':
                        first = [np.flatnonzero(x)[0] / 24 for x in pair]
                        np.testing.assert_allclose(first, row['snare_ms'][0], atol=.25)
                self.assertTrue((out / 'audio' / 'single' / f'{uid}-hat-bass.wav').is_file())
            with self.assertRaises(FileExistsError):
                bench.generate(out, 'dev', 1)

            # No private answer required even to produce a complete batch.
            def analyze(path):
                self.assertNotIn('stems', bench.read_json(path)['a'])
                return {'predictions': []}
            dummy = SimpleNamespace(analyze=analyze)
            with patch.dict(sys.modules, listen=dummy), patch.object(sys, 'path', sys.path.copy()):
                reports = Path(folder) / 'reports'
                bench.measure(out / 'public', reports, mix_only=True)
                answers = bench.read_json(reports / 'answers.json')
                result = bench.score(key, answers)
                self.assertEqual(result['total']['correct'], 4)
                self.assertEqual(result['total']['missed'], 20)
                self.assertEqual(result['n_heard'], 0)

    def test_confusions_and_abstention(self):
        trials = {'01': dict(category='same', deltas={}, snare_ms=[]),
                  '02': dict(category='combo', deltas={'snare': -8, 'bass': .2}, snare_ms=[[90, 82]]),
                  '03': dict(category='hat', deltas={'hat': 2}, snare_ms=[])}
        result = bench.score({'trials': trials}, {'01': 'gain+', '02': 'snare+ bass-', '_heard': ['01']})
        self.assertEqual(result['by_class']['same']['false_alarm'], 1)
        self.assertEqual(result['total']['wrong_direction'], 1)
        self.assertEqual(result['total']['missed'], 1)
        self.assertEqual(result['total']['abstained'], 1)
        self.assertEqual(result['total']['n'], 3)
        self.assertIsNone(result['total']['onset_median_abs_ms'])
        self.assertEqual(result['n_heard'], 1)
        self.assertEqual(bench.parse('hat+')[0], {'hat+'})
        for invalid in ('same snare+', 'gain- bass+', 'hat- hat+', 'typo'):
            with self.assertRaises(ValueError):
                bench.parse(invalid)

    def test_event_matching(self):
        truth = dict(category='snare', deltas={'snare': 20}, snare_ms=[[100, 120], [400, 420]])
        result = bench.automatic([dict(role='snare', value=20, events=[
            dict(a=.4, b=.421), dict(a=.099, b=.12), dict(a=.102, b=.131), dict(a=1, b=1.02)])])
        metrics = bench.summarize([bench.assess(truth, result)])
        self.assertEqual(metrics['correct'], 1)
        self.assertEqual(metrics['snare_matched'], 2)
        self.assertAlmostEqual(metrics['onset_median_abs_ms'], .5)
        self.assertAlmostEqual(metrics['shift_median_abs_ms'], 1)
        self.assertEqual(bench.matched_errors([[100, 120]], [[181, 120]]), ([], []))


if __name__ == '__main__':
    unittest.main()
