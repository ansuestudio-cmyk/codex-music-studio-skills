"""Use synthetic scores only. The test suite does not launch instruments or a DAW."""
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

ROOT = Path(__file__).resolve().parents[1]/'skills'/'daw-arrange'
with patch.object(sys, 'path', [str(ROOT/'scripts')] + sys.path):
    import performance
    import orchestra
    import score
    import transport
    import voicing


def note(track, key, duration=480, delay=0, channel=0, velocity=80):
    track.append(mido.Message('note_on', channel=channel, note=key, velocity=velocity, time=delay))
    track.append(mido.Message('note_on', channel=channel, note=key, velocity=0, time=duration))


class PerformanceTests(unittest.TestCase):
    def test_template_discovery_through_generic_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ('2026/交响模板.flp','2026/管弦/起点.flp','2026/备份/交响.flp','2026/更多/三级/交响.flp'):
                file = root/rel
                file.parent.mkdir(exist_ok=True, parents=True)
                file.touch()
            self.assertCountEqual(orchestra.candidates(root),
                                  [str(root/'2026/交响模板.flp'),str(root/'2026/管弦/起点.flp')])

    def test_dense_cc1_and_tempo_change(self):
        midi = mido.MidiFile(ticks_per_beat=480)
        track = midi.add_track()
        for delta, value in [(0,0), (10,7), (10,15), (10,23)]:
            track.append(mido.Message('control_change', control=1, value=value, time=delta))
        track.append(mido.MetaMessage('set_tempo', tempo=1000000))
        track.append(mido.Message('control_change', control=1, value=110, time=30))
        dyn = performance.review(midi, [], ['0:1'])['routes']['0:1']['dynamics']
        self.assertEqual([r['delta'] for r in dyn['review']], [15,23])
        self.assertEqual(dyn['review'][1]['tick'], 30)
        with self.assertRaises(ValueError):
            performance.review(midi, [], [], window_ms=float('nan'))

    def test_switch_threshold_and_atypical_time_order(self):
        midi = mido.MidiFile(ticks_per_beat=480)
        t = midi.add_track()
        for delta, value in [(0,64),(480,63),(10,127)]:
            t.append(mido.Message('control_change', control=64, value=value, time=delta))
        pedal = performance.review(midi, ['0:1'], [])['routes']['0:1']['pedal']
        self.assertEqual(pedal['held_tick_start_end_ms'], [[0,480,500.]])
        self.assertEqual(pedal['rapid_repedal_ticks'], [490])
        self.assertEqual(pedal['open_from_tick'], 490)
        self.assertEqual(list(performance.disagreements([(0,0,0,127),(0,0,0,0),(0,0,1,0)])), [0])

    def test_conflicting_tempos_and_asynchronous_files(self):
        midi = mido.MidiFile()
        for v in (500000,600000):
            midi.add_track().append(mido.MetaMessage('set_tempo', tempo=v))
        with self.assertRaises(ValueError):
            performance.decode(midi)
        with self.assertRaises(ValueError):
            performance.decode(mido.MidiFile(type=2))

    def test_record_is_not_self_certifying(self):
        d = transport.template()
        d.update(host='Test', project_version='1', sample_rate=48000, buffer_samples=512,
                 observed_dropouts=0, hangs=0, overload=0)
        for row in d['checks'].values():
            row.update(status='pass', evidence='fixture')
        self.assertEqual(transport.verify(d)['result'], 'record_complete')
        d.update(sample_rate=-1, buffer_samples=True, host=' ')
        d['checks']['open']['evidence'] = True
        self.assertCountEqual(transport.verify(d)['missing'], ['host','sample_rate','buffer_samples','open'])
        d.update(checks=None, hangs=1)
        self.assertEqual(transport.verify(d)['result'], 'issues')


class ScoreTests(unittest.TestCase):
    def test_pickup_three_four_six_eight_and_tempo(self):
        m = mido.MidiFile(ticks_per_beat=384)
        grid = m.add_track()
        grid.append(mido.MetaMessage('time_signature', numerator=3, denominator=4))
        grid.append(mido.MetaMessage('set_tempo', tempo=375000))
        grid.append(mido.MetaMessage('set_tempo', tempo=750000, time=384))
        grid.append(mido.MetaMessage('time_signature', numerator=6, denominator=8, time=1152))
        t = m.add_track()
        note(t, 52, 384)
        note(t, 53, 1152)
        note(t, 54, 1152)
        r = score.review(m, dict(pickup_ticks=384, sections={'A':[1,1],'B':[2,2]},compare=[['A','B']],
                                 parts=[dict(name='M',track=1,route='0:1',range=[53,53])]))
        self.assertEqual(r['sections']['B']['ticks'], [1536,2688])
        self.assertIn('skipped', r['comparisons'][0])
        ex = r['parts']['M']['examples']
        self.assertEqual([(n['bar'],n['sec']) for n in ex], [(0,0.),(2,2.625)])

    def test_crossings_and_same_tick_release(self):
        midi = mido.MidiFile()
        low, high = midi.add_track(), midi.add_track()
        note(low, 10, 1)
        note(low, 60, 479)
        note(low, 67)
        note(high, 65, 480, channel=1)
        note(high, 64, 480, channel=1)
        r = score.review(midi, dict(parts=[dict(name='L',track=0,route='0:1',skip=[10],mono=True),
                                           dict(name='H',track=1,route='0:2',mono=True)],
                                    order=[['L','H']]))
        self.assertEqual(r['order'][0]['inverted_pairs'], 1)
        self.assertEqual(r['order'][0]['examples'][0]['overlap_ticks'], 480)
        self.assertEqual(r['parts']['L']['largest_step']['semitones'], 7)
        self.assertEqual(r['parts']['L']['overlapping_entries'], 0)

    def test_partial_sections_and_held_entries(self):
        midi = mido.MidiFile()
        t = midi.add_track()
        note(t, 60, 2400)
        p = dict(sections={'A':[1,1], 'B':[2,2]}, compare=[['A','B']])
        r = score.review(midi,p)
        self.assertIn('skipped', r['comparisons'][0])
        self.assertEqual(r['sections']['B']['parts']['0@0:1'],dict(attacks=0,onset_positions=0,carry_in=1))
        t.append(mido.MetaMessage('end_of_track', time=1440))
        self.assertEqual(score.review(midi,p)['comparisons'][0]['parts']['0@0:1']['change'],'timing_or_texture')

    def test_shared_route_does_not_merge_tracks_or_ports(self):
        midi = mido.MidiFile()
        note(midi.add_track(), 60)
        t = midi.add_track()
        note(t, 60, delay=240)
        t.append(mido.Message('note_on', note=50))
        u = midi.add_track()
        u.append(mido.MetaMessage('midi_port',port=1))
        note(u, 60)
        r = score.review(midi)
        self.assertEqual(len(r['parts']),3)
        self.assertCountEqual([i['kind'] for i in r['pairing_examples']],['shared_route_overlap','missing_off'])

    def test_change_types(self):
        a = [(0,120,False,64,88)]
        self.assertEqual(score.compare(a,a)['change'],'same_notes')
        self.assertEqual(score.compare(a,[(0,120,False,64,99)])['change'],'velocity_only')
        self.assertEqual(score.compare(a,[(0,120,False,62,99)])['semitones'],-2)
        self.assertEqual(score.compare([],a)['change'],'enters')
        self.assertEqual(score.compare(a,[])['change'],'drops_out')
        self.assertEqual(score.compare([],[])['change'],'both_silent')
        shift = score.compare(a,[(1,121,False,64,88)])
        self.assertEqual(shift['max_start_delta_ticks'],1)
        self.assertEqual(shift['change'],'timing_same_key_sequence')


class VoicingTests(unittest.TestCase):
    def setUp(self):
        self.plan = json.loads((ROOT/'references/harmony.json').read_bytes())

    def test_dp_against_exhaustive_search(self):
        rng = random.Random(1927)
        for _ in range(100):
            voices = rng.randrange(1,5)
            layers = [[tuple(sorted(rng.sample(range(48,72), voices))) for _ in range(3)]
                      for _ in range(rng.randrange(1,5))]
            limit = rng.randrange(1,13)
            for wide in (True,False):
                def cost(path):
                    steps = [abs(a-b) for u,v in zip(path,path[1:]) for a,b in zip(u,v)]
                    if max(steps,default=0)>limit:
                        return None
                    span = sum(x[-1]-x[0] for x in path)
                    return (-span,sum(steps)) if wide else (sum(steps),span)
                expected = min((x for path in product(*layers) if (x:=cost(path)) is not None),default=None)
                if expected is None:
                    with self.assertRaises(ValueError):
                        voicing.solve(layers,limit,wide)
                else:
                    self.assertEqual(cost(voicing.solve(layers,limit,wide)),expected)

    def test_constraints_and_anchors(self):
        data = voicing.arrange(self.plan)
        self.assertTrue(data['distinct'])
        self.assertEqual([v['movement'] for v in data['options'].values()], [21,46])
        for path in data['options'].values():
            for c,row in zip(self.plan['chords'],path['notes']):
                self.assertEqual((row[0],row[-1]),(c['bass'],c['melody']))
                self.assertEqual(sorted(set(row)),row)
                self.assertEqual({n%12 for n in row},set(c['pcs']))
            self.assertLessEqual(path['max_step'],5)
        self.plan['chords'][0].update(melody=78,required=[0,7])
        self.assertEqual(voicing.arrange(self.plan)['outer_nonchord'],[dict(row=1,part='melody',note=78)])

    def test_infeasible_does_not_rewrite_chord(self):
        with self.assertRaises(ValueError):
            voicing.arrange(dict(self.plan, max_step=0))
        with self.assertRaises(ValueError):
            voicing.arrange(dict(self.plan, ppq=1,meter=[3,8]))
        self.plan['chords'][0]['pcs']=[0,2,4,5,7,9,11]
        with self.assertRaises(ValueError):
            voicing.arrange(self.plan)

    def test_export_and_readback_via_isolated_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            for choice in ('smooth','open'):
                path = Path(tmp)/(choice+'.mid')
                cmd = [sys.executable,'-IB',ROOT/'scripts/voicing.py',ROOT/'references/harmony.json',
                       '--choice',choice,'--midi',path]
                subprocess.run(cmd, capture_output=True, check=True)
                read = subprocess.run([sys.executable,'-IB',ROOT/'scripts/score.py',path,'--plan',
                                       ROOT/'references/score.json'],capture_output=True,check=True)
                report = json.loads(read.stdout)
                self.assertEqual(report['pairing_issues'],0)
                self.assertEqual(report['end_tick'],384*4*8)
                self.assertFalse(any(r['inverted_pairs'] for r in report['order']))
                diff = report['comparisons'][0]['parts']
                self.assertEqual(diff['旋律']['change'],'same_notes')
                self.assertEqual(diff['小提琴']['change'],'pitches' if choice=='smooth' else 'same_notes')
                self.assertNotEqual(subprocess.run(cmd,capture_output=True).returncode,0)

    def test_chinese_labels_and_fold_to_piano(self):
        self.plan['voices'] = {'中声部':[50,64],'高声部':[60,76]}
        result = voicing.arrange(self.plan)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'parts.mid'
            voicing.sketch(result,'smooth',path)
            m = mido.MidiFile(path)
            self.assertEqual(score.review(m)['lanes'][1]['label'],'中声部')
            piano = Path(tmp)/'piano.mid'
            voicing.sketch(result,'smooth',piano,piano=True)
            folded = mido.MidiFile(piano)
            self.assertEqual(folded.length, m.length)
            self.assertEqual(len(score.review(folded)['lanes']),1)
            self.assertEqual(score.review(folded)['pairing_issues'],0)
