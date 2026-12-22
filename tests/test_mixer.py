"""Synthetic checks only. No FL Studio, VST instance, sound device or user project."""
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

MIXER = Path(__file__).resolve().parents[1] / "skills/daw-mixer"
sys.path.insert(0, str(MIXER / "scripts"))
import fx
import inspect_flp
import overlap
import routing

SR = overlap.SR


def tone(hz, phase=0):
    x = .5 * np.sin(2 * np.pi * hz * np.arange(SR) / SR + phase)
    return np.column_stack((x, x))


class OverlapTests(unittest.TestCase):
    def test_reference_powers(self):
        a = tone(80)
        frame = overlap.measure(a, a)["max_delta"]
        self.assertAlmostEqual(frame["a_dbfs"], -9.031, places=3)
        self.assertAlmostEqual(frame["sum_dbfs"], -3.010, places=3)
        self.assertAlmostEqual(frame["delta_db"], 3.010, places=3)
        self.assertEqual(overlap.measure(a, -a)["min_delta"]["delta_db"], -120)
        self.assertEqual(overlap.measure(a, tone(80, np.pi/2))["max_delta"]["delta_db"], 0)
        # Opposite cross terms in L and R cancel in the stereo power sum.
        self.assertEqual(overlap.measure(a, a * [1, -1])["max_delta"]["delta_db"], 0)

    def test_band_and_time_are_local(self):
        a = tone(80)
        b = a.copy()
        b[SR//2:] *= -1
        r = overlap.measure(a, b, start=12)
        self.assertEqual(r["min_delta"]["start_s"], 12.5)
        self.assertEqual(r["max_delta"]["start_s"], 12)
        self.assertEqual(r["both_active"], 17)
        self.assertEqual(overlap.measure(a, tone(800))["both_active"], 0)
        self.assertEqual(overlap.measure(a, a*.001)["both_active"], 0)
        with self.assertRaises(ValueError):
            overlap.measure(a[:-1], b)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg unavailable")
    def test_cli_on_wav(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d)/"a.wav", Path(d)/"b.wav"
            fx.write(a, tone(80))
            fx.write(b, -tone(80))
            out = subprocess.check_output([sys.executable, "-IB", MIXER/"scripts/overlap.py",
                                           a, b, "--seconds", ".5", "--start", ".25"])
            r = json.loads(out)
            self.assertEqual(r["windows"], 7)
            self.assertEqual(r["min_delta"]["delta_db"], -120)


class ReturnTests(unittest.TestCase):
    def test_slow_dry_decay_and_discrete_delay_have_separate_evidence(self):
        t=np.arange(SR*4)/SR
        c=np.column_stack([np.sin(2*np.pi*341*t),np.sin(2*np.pi*338*t)])
        dry=c*np.exp(-t[:,None]/.25)
        wet=c[:,::-1]*np.exp(-t[:,None]/.29)
        r,issues=fx.inspect_return(dry,wet)
        self.assertFalse(r['active_after_60ms'])
        self.assertTrue(r['decay']['sustained_extension'])
        self.assertFalse(issues)
        self.assertTrue(fx.inspect_return(dry,np.roll(dry,SR//50,axis=0))[1])
        x=np.zeros_like(dry)
        x[10]=1
        packet=np.roll(x,SR//5,axis=0)
        self.assertTrue(fx.inspect_return(x,packet)[1])
        self.assertFalse(fx.inspect_return(x,packet,delay=True)[1])
        # Marking a slot as a delay should not excuse unrelated late noise.
        noise=np.roll(dry,SR//50,axis=0)
        noise[SR*3:SR*3+3500]+=np.random.default_rng(911).normal(0,.001,(3500,2))
        self.assertTrue(fx.inspect_return(dry,noise,delay=True)[1])
        repeat=np.roll(dry,SR//5,axis=0)
        self.assertFalse(fx.inspect_return(dry,repeat,delay=True)[1])
        repeat[SR*3,0]=.02
        self.assertTrue(fx.inspect_return(dry,repeat,delay=True)[1])

    def test_trailing_rest_is_part_of_the_observation(self):
        dry = np.zeros((SR*3, 2))
        dry[SR//2] = 1
        wet = np.zeros_like(dry)
        wet[SR//2:SR] = np.exp(-np.arange(SR//2)/(SR*.08))[:, None]
        info, warnings = fx.inspect_return(dry, wet)
        self.assertTrue(info["active_after_60ms"])
        self.assertFalse(info["active_at_boundary"])
        self.assertFalse(warnings)

    def test_brief_delay_cut_and_dry_copy(self):
        dry = np.zeros((SR, 2))
        dry[0] = .4
        wet = np.roll(dry, SR//100, axis=0)
        info, warnings = fx.inspect_return(dry, wet)
        self.assertFalse(info["active_after_60ms"])
        self.assertTrue(warnings)
        wet[-1] = .1
        self.assertTrue(fx.inspect_return(dry, wet)[0]["active_at_boundary"])
        self.assertIsNone(fx.inspect_return(dry[:500], wet[:500])[0]["active_after_60ms"])
        with self.assertRaises(ValueError):
            fx.inspect_return(dry, -.25 * dry)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.plan = json.loads((MIXER/"references/plan.json").read_text(encoding="utf-8-sig"))

    def test_group_send_can_be_deliberate(self):
        self.assertFalse(routing.check(self.plan)["warnings"])
        self.plan["sends"].append({"from": "Music", "to": "Chamber", "db": -15})
        report = routing.check(self.plan)
        self.assertTrue(report["ok"])
        self.assertEqual(len(report["warnings"]), 1)
        self.plan["sends"][-1]["db"] = True
        self.assertFalse(routing.check(self.plan)["ok"])

    def test_sidechain_must_be_unambiguous(self):
        self.plan["tracks"][1]["plugins"].append("Pro-C 2")
        self.assertFalse(routing.check(self.plan)["ok"])
        self.plan["tracks"][1]["plugins"].pop()
        self.plan["sidechains"] *= 2
        self.assertFalse(routing.check(self.plan)["ok"])

    def test_cycle(self):
        self.plan["tracks"][3]["out"] = "Music"
        self.assertFalse(routing.check(self.plan)["ok"])


class FaderTests(unittest.TestCase):
    def test_baseline_detects_static_only_change(self):
        # Minimal artificial event stream exercising only the existing tag layout.
        def fixture(value):
            body = bytes([199, 4]) + b"26.0"
            if value is not None:
                body += bytes([225, 12]) + struct.pack("<III", 0, 0x20001fc0, value)
            return b"FLhd" + struct.pack("<IHHH", 6, 0, 0, 96) + b"FLdt" + struct.pack("<I", len(body)) + body

        with tempfile.TemporaryDirectory() as d:
            base, new = Path(d)/"base.flp", Path(d)/"new.flp"
            base.write_bytes(fixture(50))
            self.assertEqual(inspect_flp.audit(base, base)["status"], "unchanged_detected_targets")
            new.write_bytes(fixture(60))
            r = inspect_flp.audit(new, base)
            self.assertEqual(r["status"], "review_faders")
            self.assertEqual(r["changed_static_inserts"], [0])
            new.write_bytes(fixture(None))
            self.assertEqual(inspect_flp.audit(new, new)["status"], "partial")


if __name__ == "__main__":
    unittest.main()
