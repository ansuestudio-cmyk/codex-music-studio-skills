"""Tempo maps and section attribution without a host, external audio or existing MIDI."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

import mido

HERE = Path(__file__).resolve().parents[1] / 'skills' / 'daw-audition' / 'scripts'
with patch.object(sys, 'path', [str(HERE)] + sys.path):
    from listen_score import analyze_score, position


def add(track, key, delay=0, length=120, velocity=72, channel=0):
    track.append(mido.Message('note_on', note=key, velocity=velocity, time=delay, channel=channel))
    track.append(mido.Message('note_off', note=key, time=length, channel=channel))


def score():
    m = mido.MidiFile(ticks_per_beat=480)
    conductor = m.add_track()
    conductor.append(mido.MetaMessage('set_tempo', tempo=500000))
    conductor.append(mido.MetaMessage('time_signature', numerator=4, denominator=4))
    return m


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def analyze(self, midi=None, plan=None, start=0, end=10, **track):
        if midi:
            target = self.root / '时差.mid'
            midi.save(target)
            track['midi'] = target.name
            old = target.read_bytes()
        data = analyze_score(plan or {}, track, self.root, start, end)
        if midi:
            self.assertEqual(target.read_bytes(), old)
        return json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False))

    def test_unmarked_has_no_guessed_beats_or_trigger(self):
        result = self.analyze(plan=dict(sections=[dict(name='唱段', start=1, end=8)]), start=2)
        self.assertIsNone(position(result, 2))
        self.assertIsNone(result['midi'])
        self.assertFalse(result['sections'][0]['complete'])
        self.assertEqual(result['comparisons'], [])
        result = self.analyze(plan=dict(tempo=[dict(time=0, bpm=120)]))
        self.assertIsNone(position(result, 2))
        m = mido.MidiFile()
        add(m.add_track(), 48)
        result = self.analyze(m)
        self.assertIsNone(position(result, 0))
        self.assertTrue(result['warnings'])

    def test_absolute_tempo_map_including_mid_beat_tempo_change(self):
        rows = [dict(time=2, bar=0, beat=4, numerator=4, denominator=4, bpm=120),
                dict(time=2.75, bpm=60),
                dict(time=6.25, bar=2, beat=1, numerator=6, denominator=8, bpm=90)]
        result = self.analyze(plan=dict(tempo=rows), start=4)
        self.assertIsNone(position(result, 1.9))
        self.assertEqual(position(result, 2.5)['bar'], 1)
        self.assertEqual(position(result, 3.25)['beat'], 2)
        self.assertEqual(position(result, 6.25 + 2/3)['beat'], 3)
        self.assertEqual(position(result, 8.25)['bar'], 3)

    def test_midi_pickup_and_meter_change_carry_and_control(self):
        m = score()
        grid = m.tracks[0]
        grid.append(mido.MetaMessage('set_tempo', tempo=1000000, time=240))
        grid.append(mido.MetaMessage('time_signature', numerator=6, denominator=8, time=2160))
        t = m.add_track()
        add(t, 60, length=480)
        t.append(mido.Message('control_change', control=64, value=112))
        add(t, 61, length=1920)
        add(t, 62, length=480)
        result = self.analyze(m, pickup_ticks=480, midi_offset=2, start=2.1, end=8)
        events = result['midi']['events']
        self.assertTrue(events[0]['carry_in'])
        self.assertEqual(events[0]['position']['beat'], 4)
        self.assertEqual(events[1]['time'], 2.75)
        self.assertEqual(result['midi']['controls'][0]['time'], 2.75)
        self.assertEqual(position(result, 2.75)['bar'], 1)
        self.assertEqual(position(result, 7.25),
                         dict(bar=2, beat=2, numerator=6, denominator=8))
        self.assertIsNone(position(result, 7.7501))
        self.assertIsNone(position(result, 1.99))

    def test_invalid_geometry(self):
        anchor = dict(time=0, bar=1, beat=1, numerator=4, denominator=4, bpm=120)
        for changes in [dict(bar=False), dict(bpm=0), dict(time=float('nan')), dict(beat=5),
                        dict(denominator=3), dict(bpm=float('inf'))]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.analyze(plan=dict(tempo=[anchor | changes]))
        with self.assertRaises(ValueError):
            self.analyze(plan=dict(tempo=[anchor, anchor]))
        with self.assertRaises(ValueError):
            self.analyze(plan=dict(sections=[dict(name='A', start=1, end=1)]))
        with self.assertRaises(ValueError):
            self.analyze(start=3, end=2)

    def test_midi_motif_entrance_replies_and_accents(self):
        m = score()
        grid = m.tracks[0]
        lead, reply = m.add_track(), m.add_track()
        phrases = [[60, 64, 62], [60, 64, 62], [62, 66, 64], [62, 66], [62, 66, 64], [62, 66, 60]]
        tick = 0
        for i, keys in enumerate(phrases):
            grid.append(mido.MetaMessage('marker', text=str(i), time=1920 if i else 0))
            for j, key in enumerate(keys):
                length = 120 if i == 3 else 240
                at = 1920*i + j*2*length
                add(lead, key, at - tick, length, 110 if j == 1 else 70)
                tick = at + length
        add(reply, 71, 1920*2 + 1440, 120, channel=1)
        grid.append(mido.MetaMessage('end_of_track', time=1920))
        result = self.analyze(m, end=12, midi_parts=[dict(track=1, route='0:1', name='主唱'),
                                                     dict(track=2, route='0:2', name='应答')],
                              midi_lead='主唱')
        a, b, c, d, e = result['comparisons']
        self.assertEqual(a['parts']['主唱']['candidate'], '原样重复（仅按键）')
        self.assertEqual(b['parts']['主唱']['semitones'], 2)
        self.assertEqual(b['parts']['应答']['change'], 'enters')
        self.assertEqual(c['parts']['主唱']['duration_ratio'], .5)
        self.assertEqual(c['parts']['应答']['change'], 'drops_out')
        self.assertEqual(e['parts']['主唱']['ending_keys'], [64, 60])
        sec = result['sections'][2]
        self.assertEqual(sec['parts']['主唱']['accent_ticks'], [480])
        self.assertEqual(sec['parts']['主唱']['relative_semitones'], [4, -2])
        self.assertEqual(sec['response_candidates'][0]['time'], 5.5)
        self.assertEqual(sec['response_candidates'][0]['position']['beat'], 4)

    def test_half_open_range_held_notes_and_incomplete_sections(self):
        m = score()
        t = m.add_track()
        add(t, 51, length=960)
        add(t, 52, length=480)
        add(t, 53, length=240)
        rows = [dict(name='A', start=.25, end=1.0), dict(name='B', start=1, end=2)]
        result = self.analyze(m, plan=dict(sections=rows), start=.25, end=1.5)
        self.assertEqual([n['key'] for n in result['midi']['events']], [51, 52])
        part = result['sections'][0]['parts']['1@0:1']
        self.assertEqual((part['attacks'], part['carry_in']), (0, 1))
        self.assertIn('skipped', result['sections'][1])
        self.assertFalse(result['comparisons'])

    def test_unpaired_notes_and_conflicting_grid(self):
        m = score()
        t = m.add_track()
        add(t, 62, length=240)
        t.append(mido.Message('note_on', time=240, note=72, velocity=95))
        t.append(mido.MetaMessage('end_of_track', time=1440))
        plan = dict(tempo=[dict(time=0, bar=5, beat=1, numerator=4, denominator=4, bpm=120)],
                    sections=[dict(name='A', start=0, end=1), dict(name='B', start=1, end=2)])
        result = self.analyze(m, plan)
        self.assertEqual(result['midi']['events'][0]['position']['bar'], 5)
        self.assertEqual(result['midi']['pairing_issues'][0]['kind'], 'missing_off')
        self.assertTrue(any('冲突' in msg for msg in result['warnings']))
        self.assertFalse(result['comparisons'])

    def test_grid_with_same_first_beat_but_different_tempo(self):
        m = score()
        add(m.add_track(), 72, length=1440)
        point = dict(time=0, bar=1, beat=1, numerator=4, denominator=4, bpm=100)
        result = self.analyze(m, dict(tempo=[point]))
        self.assertTrue(any('冲突' in msg for msg in result['warnings']))
        self.assertEqual(result['midi']['events'][0]['off'], 1.5)
