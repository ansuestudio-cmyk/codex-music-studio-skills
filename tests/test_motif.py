"""Purely synthetic motif, timeline, pitch search and MIDI round-trip tests."""
from itertools import product
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import mido

ROOT = Path(__file__).resolve().parents[1] / 'skills' / 'daw-arrange'
DEMO = ROOT / 'references' / 'motif.json'
with patch.object(sys, 'path', [str(ROOT / 'scripts')] + sys.path):
    import motif
    import score


def keys(phrase):
    return [n['key'] for n in phrase['notes']]


class MotifTests(unittest.TestCase):
    def setUp(self):
        self.plan = json.loads(DEMO.read_bytes())

    def test_development_and_anchor_evidence(self):
        data = motif.develop(self.plan)
        original, sequence, fragment, shorter, answer = data['phrases']
        source = self.plan['source']['notes']
        self.assertEqual([[n['tick'], n['ticks'], n['key'], n['velocity']] for n in original['notes']], source)
        self.assertEqual(keys(sequence), [65,69,71,74,71,69])
        self.assertEqual(sequence['adjusted_indices'], [0])
        self.assertEqual([n['tick']-fragment['at'] for n in fragment['notes']], [0,96,192,384])
        self.assertEqual(keys(shorter), keys(fragment)[:3])
        self.assertEqual(shorter['rest_after_ticks'], 438)
        self.assertEqual(keys(answer), [64,67,65,64,62,60])
        self.assertEqual(answer['rest_after_ticks'], 36)
        self.assertEqual([n['lock'] for n in answer['notes']], ['keep','keep',None,'ending','ending','ending'])
        self.assertEqual(data['max_actual_step'], 7)
        self.assertEqual(len(data['review']), 7)

    def test_midi_excerpt_and_exact_ppq_conversion(self):
        midi = mido.MidiFile(ticks_per_beat=480)
        midi.add_track()
        t = midi.add_track('Top')
        t.append(mido.MetaMessage('midi_port', port=2))
        t.append(mido.Message('control_change', channel=3, control=1, value=60))
        for note, length, delay in [(38,480,0),(10,60,0),(64,210,0),(67,240,30),(69,240,0)]:
            t.append(mido.Message('note_on', channel=3, note=note, velocity=71, time=delay))
            t.append(mido.Message('note_on', channel=3, note=note, velocity=0, time=length))
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            midi.save(folder / 'line.mid')
            window = dict(midi='line.mid', track=1, route='2:4', start_tick=480, ticks=540, skip=[10])
            plan = dict(self.plan, source=window, phrases=[dict(at=0, mode='statement')])
            result = motif.develop(plan, folder)
            self.assertEqual(result['source_notes'], [[48,168,64,71],[240,192,67,71]])
            self.assertEqual(result['source']['ignored_controls'], ['control_change'])
            for invalid in [dict(start_tick=479), dict(ticks=539), dict(route='0:1'), dict(start_tick=481)]:
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    motif.develop(dict(plan, source=dict(window, **invalid)), folder)

    def test_accented_tension_requires_explicit_decision(self):
        self.plan['source']['notes'][0][2] = 65
        self.plan['phrases'] = [dict(at=0, mode='statement')]
        with self.assertRaisesRegex(ValueError, 'tick 0'):
            motif.develop(self.plan)
        self.plan['phrases'][0]['allow_tension'] = [0]
        data = motif.develop(self.plan)
        self.assertEqual(data['review'][0], dict(tick=0, key=65, chord=1, reason='nonchord_attack'))
        self.plan['range'][1] = 64
        with self.assertRaises(ValueError):
            motif.develop(self.plan)

    def test_pickup_and_held_note_over_change(self):
        plan = dict(self.plan, meter=[6,8], accents=[0,576], pickup_ticks=192,
                    source={'notes':[[0,120,64,85],[192,720,67,72]]},
                    chords=[dict(ticks=768,pcs=[0,4,7]),dict(ticks=576,pcs=[2,5,9])],
                    phrases=[dict(at=0,mode='statement')])
        result = motif.develop(plan)
        self.assertEqual([(n['bar'], n['accent']) for n in result['phrases'][0]['notes']], [(0,False),(1,True)])
        self.assertEqual(result['review'], [dict(tick=768, key=67, chord=2, reason='held_across_change')])
        self.assertEqual(result['phrases'][0]['rest_after_ticks'], 432)

    def test_no_rounding_overwrite_or_silent_relaxation(self):
        for phrase in [dict(at=0,mode='answer',head=5,ending=[62,60]),
                       dict(at=0,mode='sequence',shift=2,allow_tension=[1]),
                       dict(at=0,mode='fragment',ratio=[1,3]),
                       dict(at=0,mode='statement',hold_ticks=40),
                       dict(at=6000,mode='statement')]:
            with self.subTest(phrase=phrase), self.assertRaises(ValueError):
                motif.develop(dict(self.plan,phrases=[phrase]))
        with self.assertRaisesRegex(ValueError, 'max_step'):
            motif.develop(dict(self.plan,max_step=1))
        self.plan['phrases'][1]['at'] = 100
        with self.assertRaisesRegex(ValueError, '重叠'):
            motif.develop(self.plan)
        self.plan['source']['notes'][0][1] = 220
        with self.assertRaisesRegex(ValueError, '单旋律'):
            motif.develop(self.plan)

    def test_pitch_search_matches_exhaustive_paths(self):
        rng = random.Random(224)
        for _ in range(60):
            goals = [rng.randrange(58,72) for i in range(4)]
            layers = [sorted(rng.sample(range(58,72),3)) for i in goals]
            limit = rng.randrange(1,7)
            events = [dict(tick=i,goal=g) for i,g in enumerate(goals)]
            def objective(path):
                actual = [b-a for a,b in zip(path,path[1:])]
                wanted = [b-a for a,b in zip(goals,goals[1:])]
                if max(map(abs,actual)) > limit:
                    return None
                sign = lambda v: (v > 0) - (v < 0)
                return (sum(abs(x-y) for x,y in zip(path,goals)),
                        sum(sign(x)!=sign(y) for x,y in zip(actual,wanted)),
                        sum(abs(x-y) for x,y in zip(actual,wanted)))
            best = min((x for path in product(*layers) if (x:=objective(path)) is not None), default=None)
            if best is None:
                with self.assertRaises(ValueError):
                    motif.solve(events,layers,limit)
            else:
                self.assertEqual(objective(motif.solve(events,layers,limit)),best)

    def test_cli_roundtrip_and_output_protection(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'乐句.mid'
            cmd = [sys.executable,'-IB',ROOT/'scripts/motif.py',DEMO,'--midi',path]
            run = subprocess.run(cmd, capture_output=True, check=True)
            result = json.loads(run.stdout)
            self.assertEqual(result['readback']['verified_notes'], 25)
            self.assertEqual(result['readback']['end_tick'], 6144)
            raw = path.read_bytes()
            self.assertNotEqual(subprocess.run(cmd,capture_output=True).returncode,0)
            self.assertEqual(raw,path.read_bytes())
            m = mido.MidiFile(path)
            reviewed = score.review(m, dict(sections={'call':[1,1],'answer':[4,4]},compare=[['call','answer']]))
            self.assertEqual(reviewed['pairing_issues'],0)
            self.assertEqual(reviewed['lanes'][0]['route'],'0:1')
            self.assertAlmostEqual(m.length,9.6)
