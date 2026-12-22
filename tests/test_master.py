"""Synthetic host mix, offline WAV pipeline, no licensed processors during unit tests."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

SCRIPTS = Path(__file__).resolve().parents[1]/'skills/daw-mixer/scripts'
with patch.object(sys, 'path', [str(SCRIPTS)]+sys.path):
    import delivery
    import finish
    import master


class MasterTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.mix, self.plan, self.out = root/'mix.wav', root/'plan.json', root/'new'
        self.rate = 48000
        self.x = np.random.default_rng(21).normal(0, .04, (self.rate, 2)).astype(np.float32)
        self.x[self.rate//2:] *= 2
        wavfile.write(self.mix, self.rate, self.x)
        self.stamp = finish.digest(self.mix)
        self.spec = dict(master=[dict(effect='limit')], ceiling_dbtp=-2)
        finish.save(self.plan, self.spec)

    def test_invalid_recipe_and_source_lock(self):
        for part in (dict(stems=[]), dict(master=[]), dict(master=[dict(effect='eq')]),
                     dict(master=[dict(effect='max'), dict(effect='limit')]),
                     dict(master=[dict(effect='max', settings={'bypass':False})]),
                     dict(ceiling_dbtp=float('nan')), dict(preview_seconds=.2),
                     dict(preview_start_s=.8), dict(source_sha256='wrong')):
            with self.subTest(part=part), self.assertRaises(ValueError):
                finish.save(self.plan, self.spec | part)
                master.render(self.mix, self.plan, self.out)
        self.assertFalse(self.out.exists())
        finish.save(self.plan, self.spec)
        with self.assertRaises(FileExistsError):
            master.render(self.mix, self.plan, self.mix.parent)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_same_axis_delivery_and_readback(self):
        def process(spec, x, sr, stage, out, records):
            self.assertEqual((spec['effect'], sr, stage), ('limit', self.rate, 'master'))
            np.testing.assert_array_equal(x, self.x)
            state = out/'states/01-limit.vstpreset'
            state.write_bytes(b'synthetic')
            records.append(dict(state='states/'+state.name, sha256=finish.digest(state)))
            return np.tanh(14*x)
        with patch.object(finish, 'apply_effect', side_effect=process):
            report = master.render(self.mix, self.plan, self.out)
        self.assertTrue(report['passed'], report['warnings'])
        self.assertEqual(report['result'], 'master_only')
        self.assertEqual(set(report['stages']), {'mix','master'})
        self.assertEqual(finish.digest(self.mix), self.stamp)
        self.assertEqual(report['stages']['mix']['sha256'], self.stamp)
        self.assertEqual(json.loads((self.out/'recipe.json').read_bytes())['source_sha256'], self.stamp)
        self.assertLess(report['master_trim_db'], 0)
        self.assertTrue((self.out/report['matched']).is_file())
        self.assertFalse((self.out/'mix.wav').exists())
        raw = self.mix.parent/'raw.wav'
        wavfile.write(raw,self.rate,self.x*np.array([1., .5],dtype=np.float32))
        result = delivery.stages(dict(raw=raw, mix=self.mix, master=self.out/'master.wav'), -2)
        self.assertEqual(result['stages']['master'], report['stages']['master'])
        self.assertEqual(result['frames'], len(self.x))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_gain_alone_and_latency_require_review(self):
        for tag, output, reason in [('gain', self.x*1.2, '只拉响'), ('delay', np.roll(self.x,50,axis=0), '错位')]:
            with self.subTest(tag=tag), patch.object(finish, 'apply_effect', return_value=output):
                report = master.render(self.mix, self.plan, self.out/tag)
                self.assertFalse(report['passed'])
                self.assertIn(reason, ' '.join(report['warnings']))
                self.assertTrue((self.out/tag/report['matched']).is_file())

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_source_changed_during_processing(self):
        def process(*args):
            wavfile.write(self.mix, self.rate, self.x*.9)
            return self.x*.7
        with patch.object(finish, 'apply_effect', side_effect=process), self.assertRaisesRegex(ValueError,'发生变化'):
            master.render(self.mix, self.plan, self.out)
        self.assertFalse((self.out/'report.json').exists())
