"""Round-trip synthetic MIDI. No DAW, plugin, audio device or personal project."""
from pathlib import Path
from unittest.mock import patch
import json
import subprocess
import sys
import tempfile
import unittest

import mido

ROOT = Path(__file__).resolve().parents[1]/'skills/daw-arrange'
PLAN = ROOT/'references/groove.json'
with patch.object(sys, 'path', [str(ROOT/'scripts'), str(ROOT/'references')] + sys.path):
    import groove
    from groove_demo import example


def events(path, track):
    t = 0
    for msg in mido.MidiFile(path).tracks[track]:
        t += msg.time
        yield t, msg.copy(time=0)


class GrooveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.src, self.dest, self.out = (root/n for n in ('reference.mid','straight.mid','result.mid'))
        example(True).save(self.src)
        example(False).save(self.dest)
        self.plan = json.loads(PLAN.read_text(encoding='utf-8'))

    def apply(self):
        return groove.run(self.src, self.plan, self.dest, self.out)

    def test_cli_roundtrip_tempos_ppq_and_roles(self):
        old = self.dest.read_bytes()
        cmd = [sys.executable, '-IB', ROOT/'scripts/groove.py', self.src, PLAN, '--target', self.dest]
        preview = json.loads(subprocess.check_output(cmd))
        self.assertIsNone(preview['written'])
        r = json.loads(subprocess.check_output([*cmd, '--out', self.out]))
        self.assertEqual(r['roles'], preview['roles'])
        self.assertEqual(r['changed_notes'], 24)
        hats = r['roles']['Hat']
        src, tr = hats['profiles'][0], hats['transfer']
        self.assertAlmostEqual(src['center'], .05)
        self.assertAlmostEqual(src['first_share'], 2/3)
        self.assertEqual(src['pair_count'], 6)
        self.assertEqual(tr['before'][0]['first_share'], .5)
        self.assertEqual(tr['after'][0]['first_share'], .625)
        self.assertEqual({x['shift_ms'] for x in tr['examples']}, {0,62.5,78.125})
        self.assertEqual(mido.MidiFile(self.out).ticks_per_beat, 384)
        self.assertEqual(list(events(self.dest,0)), list(events(self.out,0)))
        on = [(t,m.velocity) for t,m in events(self.out,1) if m.type=='note_on']
        off = [(t,m.velocity) for t,m in events(self.out,1) if m.type=='note_off']
        self.assertEqual(on[:3], [(0,86),(240,74),(384,86)])
        self.assertEqual(off[:2], [(56,45),(296,45)])
        kick = [(t,m.velocity) for t,m in events(self.out,2) if m.type=='note_on']
        self.assertEqual(kick[:2], [(0,93),(384,83)])
        self.assertEqual(self.dest.read_bytes(), old)
        with self.assertRaises(FileExistsError):
            self.apply()

    def test_no_swing_from_global_offset_no_write(self):
        example(True, swing=False).save(self.src)
        example(False, lag=5).save(self.dest)
        self.plan['roles'] = self.plan['roles'][:1]
        hat = self.plan['roles'][0]
        hat.update(timing=1, velocity=0, duration=0)
        r = self.apply()
        self.assertAlmostEqual(r['roles']['Hat']['profiles'][0]['first_share'], .5)
        self.assertEqual(r['changed_notes'], 0)
        self.assertFalse(self.out.exists())
        hat['absolute'] = True
        r = self.apply()
        self.assertTrue(r['changed_notes'])
        self.assertEqual([t for t,m in events(self.out,1) if m.type=='note_on'][:2], [5,202])

    def test_weak_pickup_segment_and_controls_on_another_track(self):
        example(True, pickup=120).save(self.src)
        target = example(False, pickup=96)
        controls = target.add_track('CC')
        controls.append(mido.Message('control_change',control=64,value=100,channel=9,time=96+1536+212))
        controls.append(mido.Message('pitchwheel',pitch=128,channel=9,time=384))
        target.save(self.dest)
        self.plan['source']['pickup_ticks'] = 120
        self.plan['target'] = dict(pickup_ticks=96, bars=[2,2])
        r = self.apply()['roles']['Hat']['transfer']
        self.assertEqual(r['guarded_or_skipped']['control_guard'], 2)
        self.assertEqual(list(events(self.dest,3)), list(events(self.out,3)))
        old = [(t,m) for t,m in events(self.dest,1) if t<1632]
        self.assertEqual(old, [(t,m) for t,m in events(self.out,1) if t<1632])
        starts = [t-1632 for t,m in events(self.out,1) if t>=1632 and m.type=='note_on']
        self.assertEqual(starts[:6], [0,192,384,576,768,1008])

    def test_sparse_template_and_different_meter(self):
        self.plan['source']['bars'] = [1,1]
        r = self.apply()
        self.assertEqual(r['changed_notes'], 0)
        self.assertEqual(r['roles']['Hat']['transfer']['guarded_or_skipped']['no_matching_evidence'], 16)
        self.plan['source']['bars'] = [1,2]
        target = example(False)
        target.tracks[0][1].numerator = 3
        target.save(self.dest)
        self.plan['target']['bars'] = [1,2]
        self.assertEqual(self.apply()['changed_notes'], 0)

    def test_ambiguous_flam_and_adjacent_notes(self):
        self.plan['roles'][0]['duration'] = 0
        target = example(False)
        tr = target.tracks[1]
        tr[5].time -= 24
        tr.insert(5, mido.Message('note_on', note=42,velocity=0,channel=9,time=16))
        tr.insert(5, mido.Message('note_on', note=42,velocity=22,channel=9,time=8))
        tr[10].time += 108
        tr[11].time -= 108
        target.save(self.dest)
        r = self.apply()['roles']['Hat']['transfer']
        self.assertEqual(r['guarded_or_skipped']['multiple_attacks_in_cell'], 2)
        self.assertEqual(r['guarded_or_skipped']['boundary_or_overlap'], 1)
        on = [t for t,m in events(self.out,1) if m.type=='note_on' and m.velocity]
        self.assertEqual(on[:5], [0,192,264,384,576])

    def test_tempo_guard_and_chord_shape(self):
        target = example(False)
        target.tracks[0][3].time -= 220
        target.tracks[0].insert(3, mido.MetaMessage('set_tempo', tempo=400000, time=220))
        tr = target.tracks[1]
        tr.insert(9, tr[8].copy(note=46, time=0))
        tr.insert(7, tr[7].copy(note=46, time=tr[7].time,velocity=57))
        tr[8].time = 0
        target.save(self.dest)
        self.plan['roles'][0]['target']['only'] = [42,46]
        r = self.apply()['roles']['Hat']['transfer']
        self.assertEqual(r['guarded_or_skipped']['control_guard'], 1)
        self.assertEqual(list(events(self.dest,0)), list(events(self.out,0)))
        on = [(t,m.note,m.velocity) for t,m in events(self.out,1) if m.type=='note_on']
        self.assertEqual(on[1][0], 192)
        self.assertEqual([x[0] for x in on[3:5]], [624,624])
        self.assertEqual(on[4][2]-on[3][2], 23)

    def test_invalid_and_ambiguous_plans_are_rejected(self):
        role = self.plan['roles'][0]
        for bad in (1.1, True, float('nan')):
            role['timing'] = bad
            with self.assertRaises(ValueError):
                self.apply()
        role['timing'] = .75
        self.plan['roles'].append(dict(role, name='Accidental duplicate'))
        with self.assertRaises(ValueError):
            self.apply()
        self.plan['roles'].pop()
        m = example(False)
        m.tracks[1][2].note = 40
        m.save(self.dest)
        with self.assertRaises(ValueError):
            self.apply()
        self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()
