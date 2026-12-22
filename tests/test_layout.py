"""Use synthetic MIDI and FL event fragments. Never launch a DAW or modify an FLP."""
from io import BytesIO
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import mido

ROOT = Path(__file__).resolve().parents[1]/'skills'/'daw-arrange'
MAP = ROOT/'references/layout.json'
with patch.object(sys, 'path', [str(ROOT/'scripts')] + sys.path):
    import layout
    import layout_flp


def music():
    midi = mido.MidiFile(ticks_per_beat=480)
    grid = midi.add_track('Grid')
    grid.append(mido.MetaMessage('time_signature', numerator=3, denominator=4))
    grid.append(mido.MetaMessage('set_tempo', tempo=600000))
    grid.append(mido.MetaMessage('set_tempo', tempo=550000, time=1440))
    grid.append(mido.MetaMessage('marker', text='B'))
    grid.append(mido.MetaMessage('end_of_track', time=1440))
    for i, (delay, ch, key) in enumerate([(0,0,48), (120,0,60), (1440,1,64), (1920,2,72)]):
        t = midi.add_track(str(i))
        if i == 1:
            t.append(mido.MetaMessage('midi_port', port=1))
        if i == 0:
            t.append(mido.Message('control_change', control=64, value=127))
        t.append(mido.Message('note_on', note=key, velocity=70+i, channel=ch, time=delay))
        t.append(mido.Message('note_off', note=key, velocity=33, channel=ch, time=480))
        if i == 0:
            t.append(mido.Message('control_change', control=64, value=0, time=240))
        if i == 3:
            t.append(mido.Message('pitchwheel', channel=ch, pitch=172, time=20))
    return midi


def duet(change, start, end, reset=None, shared=()):
    midi = mido.MidiFile(ticks_per_beat=960)
    a, b = midi.add_track('A'), midi.add_track('B')
    a.append(mido.Message('note_on', note=48, velocity=71))
    a.append(change.copy(time=120))
    if reset:
        a.append(reset.copy(time=180))
    a.append(mido.Message('note_off', note=48, time=180 if reset else 360))
    b.append(mido.Message('note_on', channel=1, note=65, velocity=92, time=start))
    b.append(mido.Message('note_off', channel=1, note=65, time=end-start))
    spec = {'voices': [dict(name='A', plugin='P', preset='Tone', sources=['0@0:1'], shared_controls=list(shared)),
                       dict(name='B', plugin='p', preset='tone', sources=['1@0:2'])]}
    return midi, spec


def event(tag, value):
    if tag < 192:
        return bytes([tag])+value.to_bytes(1 << (tag//64), 'little')
    if isinstance(value, str):
        value = (value+'\0').encode('utf-16le')
    length = len(value)
    size = bytes([length]) if length < 128 else bytes([128 | (length & 127), length >> 7])
    return bytes([tag])+size+value


def fixture(path, *, split=False, duplicate=False, stack=False, cropped=False,
            shifted=False, no_bus=False, reroute=False, wrong_preset_host=False, flat=False, width=60,
            renamed=False, reversed_rows=False, muted_note=False):
    body = event(199, b'26.0')
    for i, (label, plugin) in enumerate([('钢琴','Pianoteq 9'), ('主奏主体','Serum 2'),
                                         ('主奏音头','Sampler' if wrong_preset_host else 'Vital')]):
        body += event(64,i)+event(21,2)+event(203,label)+event(201,plugin)+event(104,i+1)
    # Half PPQ. Note starts and note lengths must be scaled without moving the pickup.
    def note(rack, tick, key):
        velocity = 0 if muted_note and key == 60 else 80 if flat else key
        return struct.pack('<IHHIHH8B', tick, 0, rack, 240, key, 0, 120,0,64,0,64,velocity,0,0)
    body += event(65,1)+event(193,'钢琴')+event(224,note(0,0,48)+note(0,60,60)+note(0,720,64))
    body += event(65,2)+event(193,'其他' if renamed else '主奏')+event(224,note(1,960+int(shifted),72))
    body += event(65,3 if split else 2)+event(224,note(2,960,72))

    def clip(pid, row):
        return struct.pack('<IHHIHHHHIII',0,20480,20480+pid,1100 if cropped else 1440,
                           row,0,120,64,0,0,0)+bytes(width-32)
    body += event(233,clip(1,497 if reversed_rows else 499)+clip(2,499 if stack else 498)+(clip(1,497) if duplicate else b''))
    for i, label in enumerate(['Master', '钢琴', '主奏主体', '主奏音头', 'Other' if no_bus else 'BUS / 主奏']):
        body += event(204,label)+event(236,bytes(12))
        body += event(235,bytes([0,0,0,0,1] if i in (2,3) and not reroute else [1,0,0,0,0]))
    path.write_bytes(b'FLhd'+struct.pack('<IHHH',6,0,3,240)+b'FLdt'+struct.pack('<I',len(body))+body)


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.midi = music()
        self.spec = json.loads(MAP.read_bytes())

    def test_grouped_notes_controls_and_full_timeline(self):
        info, files, expected = layout.plan(self.midi, self.spec)
        self.assertEqual([g['pattern'] for g in info['groups']], ['钢琴','主奏'])
        piano, lead = info['groups']
        self.assertEqual(len(piano['channels']), 1)
        self.assertEqual(lead['bus'], 'BUS / 主奏')
        self.assertEqual(expected['钢琴'], [(0,480,48,70),(120,480,60,71),(1440,480,64,72)])
        midi = mido.MidiFile(file=BytesIO(files[piano['midi']]))
        self.assertEqual([m.value for m in midi.tracks[1] if m.type=='control_change'], [127,0])
        self.assertEqual([m.tempo for m in midi.tracks[0] if m.type=='set_tempo'], [600000,550000])
        midi = mido.MidiFile(file=BytesIO(files[lead['midi']]))
        for i, t in enumerate(midi.tracks[1:]):
            self.assertEqual(sum(m.time for m in t), 2880)
            self.assertEqual([m.time for m in t if m.type=='note_on'], [1920])
            self.assertEqual([m.channel for m in t if m.type=='pitchwheel'], [i])
            self.assertEqual([m.velocity for m in t if m.type=='note_off'], [33])

    def test_identity_includes_plugin_and_explicit_layer(self):
        self.spec['voices'][1]['plugin'] = 'Another plugin'
        self.assertEqual(len(layout.plan(self.midi, self.spec)[0]['groups']), 3)
        del self.spec['voices'][-1]['layer']
        with self.assertRaisesRegex(ValueError, 'layer'):
            layout.plan(self.midi, self.spec)

    def test_incomplete_and_duplicate_assignments(self):
        for lanes in (['1@0:1'], ['1@0:1','1@0:1'], ['1@0:1','2@0:1']):
            self.spec['voices'][0]['sources'] = lanes
            with self.assertRaises(ValueError):
                layout.plan(self.midi, self.spec)

    def test_conflicting_controls_and_held_notes(self):
        t = self.midi.tracks[2]
        t.insert(2, mido.Message('control_change', control=64, value=0))
        with self.assertRaisesRegex(ValueError, '控制冲突'):
            layout.plan(self.midi, self.spec)
        t.pop(2)
        t[2].note = 48
        with self.assertRaisesRegex(ValueError, '重叠'):
            layout.plan(self.midi, self.spec)
        t[2].note = 60
        t.pop()
        with self.assertRaisesRegex(ValueError, '未释放'):
            layout.plan(self.midi, self.spec)

    def test_no_silent_program_change_or_special_event_loss(self):
        for message in (mido.Message('program_change'), mido.Message('sysex'),
                        mido.MetaMessage('channel_prefix'), mido.Message('control_change', control=32)):
            self.midi.tracks[2].append(message)
            with self.assertRaisesRegex(ValueError, '特殊事件'):
                layout.plan(self.midi, self.spec)
            self.midi.tracks[2].pop()

    def test_adjacent_same_key_from_reversed_source_tracks(self):
        t, u = self.midi.tracks[1], self.midi.tracks[3]
        t[2].time = 480
        u[1].time = 0
        u[1].note = u[2].note = 48
        u.insert(2, mido.Message('control_change', channel=1, control=1, value=50, time=480))
        u[3].time = 0
        with self.assertRaisesRegex(ValueError, 'CC1'):
            layout.plan(self.midi, self.spec)
        # A shared expression curve is intentional in this boundary-order test.
        self.spec['voices'][0]['shared_controls'].append('CC1')
        _, files, _ = layout.plan(self.midi, self.spec)
        piano = mido.MidiFile(file=BytesIO(files['pattern-001.mid']))
        tick, boundary = 0, []
        for msg in piano.tracks[1]:
            tick += msg.time
            if tick == 480:
                boundary.append(msg.type)
        self.assertEqual(boundary, ['control_change', 'note_off', 'note_on'])

    def test_controls_during_overlap_and_after_a_rest(self):
        for change, reset in (
            (mido.Message('pitchwheel', pitch=2048), dict(pitch=0)),
            (mido.Message('aftertouch', value=79), dict(value=0)),
            (mido.Message('control_change', control=64, value=110), dict(value=0)),
            (mido.Message('control_change', control=11, value=32), dict(value=127)),
            (mido.Message('control_change', control=1, value=57), dict(value=0)),
        ):
            with self.subTest(change=change):
                restored = change.copy(**reset)
                with self.assertRaisesRegex(ValueError, 'tick 120.*控制冲突'):
                    layout.plan(*duet(change, 30, 450, restored))
                with self.assertRaisesRegex(ValueError, 'tick 960.*控制冲突'):
                    layout.plan(*duet(change, 960, 1200))
                for start, end in [(12,108), (320,380), (960,1200)]:
                    info, _, _ = layout.plan(*duet(change, start, end, restored))
                    self.assertEqual(len(info['groups']), 1)
                    self.assertEqual(info['groups'][0]['channels'][0]['notes'], 2)

    def test_shared_pedal_sustains_voices_but_cannot_share_bends(self):
        pedal = mido.Message('control_change', control=64, value=127)
        midi, spec = duet(pedal, 150, 210, pedal.copy(value=0), ['CC64'])
        layout.plan(midi, spec)
        midi.tracks[0].insert(3, mido.Message('pitchwheel', pitch=660, time=120))
        with self.assertRaisesRegex(ValueError, 'tick 240.*pitchwheel'):
            layout.plan(midi, spec)
        # A conflicting pedal change still fails even if the plan says to share it.
        midi.tracks[1].insert(1, pedal.copy(channel=1, time=120, value=0))
        with self.assertRaisesRegex(ValueError, '同刻控制冲突'):
            layout.plan(midi, spec)

    def test_equal_curves_and_per_key_pressure(self):
        touch = mido.Message('polytouch', note=48, value=80)
        layout.plan(*duet(touch, 30, 450))
        with self.assertRaisesRegex(ValueError, 'polytouch'):
            layout.plan(*duet(touch.copy(note=65), 30, 450))
        bend = mido.Message('pitchwheel', pitch=-140)
        midi, spec = duet(bend, 30, 450)
        midi.tracks[1].insert(2, bend.copy(channel=1, time=90))
        layout.plan(midi, spec)
        spec['voices'][0]['shared_controls'] = ['CC644']
        with self.assertRaisesRegex(ValueError, 'shared_controls'):
            layout.plan(midi, spec)
        for cc in (6, 38, 66, 96, 101, 120, 121, 123):
            with self.assertRaisesRegex(ValueError, f'CC{cc}'):
                layout.plan(*duet(mido.Message('control_change', control=cc), 480, 600))

    def test_same_tick_repedal_cannot_silence_a_different_route(self):
        pedal = mido.Message('control_change', control=64, value=127)
        midi, spec = duet(pedal, 150, 210, pedal.copy(value=0))
        midi.tracks[1].insert(1, pedal.copy(channel=1, time=120))
        midi.tracks[1][2].time = 30
        midi.tracks[0].insert(4, pedal.copy())
        with self.assertRaisesRegex(ValueError, 'tick 300.*截断'):
            layout.plan(midi, spec)
        midi.tracks[0].pop(4)
        midi.tracks[1].append(pedal.copy(channel=1, time=90, value=0))
        layout.plan(midi, spec)

    def test_interleaved_channels_in_one_track_keep_event_order(self):
        midi = mido.MidiFile(type=0)
        lane = midi.add_track('A')
        lane.append(mido.Message('note_on', note=52))
        lane.append(mido.Message('control_change', control=1, value=66, time=80))
        lane.append(mido.Message('note_on', channel=1, note=57))
        lane.append(mido.Message('note_off', note=52, time=100))
        lane.append(mido.Message('note_off', channel=1, note=57))
        spec = {'voices':[dict(name='P', plugin='P', preset='T', sources=['0@0:1','0@0:2'],
                               shared_controls=['CC1'])]}
        _, parts, _ = layout.plan(midi, spec)
        merged = mido.MidiFile(file=BytesIO(parts['pattern-001.mid'])).tracks[1]
        self.assertEqual([m.type for m in merged[1:-1]], [m.type for m in lane[1:]])

    def test_same_route_control_track_must_follow_split_instruments(self):
        midi = mido.MidiFile()
        midi.add_track('CC').append(mido.Message('control_change', control=11, value=40))
        voices = []
        for i in (1, 2):
            t = midi.add_track(str(i))
            t.append(mido.Message('note_on', note=60+i))
            t.append(mido.Message('note_off', note=60+i, time=240))
            voices.append(dict(name=str(i), plugin='P', preset=str(i), sources=[f'{i}@0:1', '0@0:1']))
        _, parts, _ = layout.plan(midi, {'voices':voices})
        for data in parts.values():
            self.assertEqual(mido.MidiFile(file=BytesIO(data)).tracks[1][1].value, 40)
        voices[1]['sources'].pop()
        with self.assertRaisesRegex(ValueError, '控制轨'):
            layout.plan(midi, {'voices':voices})

    def test_full_overlapping_phrases_and_tail_rest(self):
        midi = mido.MidiFile(ticks_per_beat=960)
        g = midi.add_track('Map')
        g.append(mido.MetaMessage('set_tempo', tempo=500000))
        g.append(mido.MetaMessage('set_tempo', tempo=640000, time=3360))
        g.append(mido.MetaMessage('end_of_track', time=2880))
        rows = []
        for j in (0, 1):
            lane = midi.add_track(str(j))
            for i, key in enumerate([57,57,69,57]):
                lane.append(mido.Message('note_on', channel=j, note=key+7*j, velocity=[37,108,88,77][i],
                                         time=0 if i else 3200))
                lane.append(mido.Message('note_on', channel=j, note=key+7*j, velocity=0, time=160))
            rows.append(dict(name=str(j), plugin='P', preset='T', sources=[f'{j+1}@0:{j+1}']))
        result, data, notes = layout.plan(midi, {'voices':rows})
        self.assertEqual(len(result['groups']), 1)
        self.assertEqual(len(notes['0']), 8)
        self.assertIn((3360,160,57,108), notes['0'])
        self.assertEqual(sum(m.time for m in mido.MidiFile(file=BytesIO(data['pattern-001.mid'])).tracks[1]), 6240)
        midi.tracks[2][5].note = 69
        with self.assertRaisesRegex(ValueError, '重叠'):
            layout.plan(midi, {'voices':rows})

    def test_mixer_order_group_leaks_and_missing_bus_output(self):
        labels = {1:'Master',2:'P',3:'L1',4:'L2',5:'BUS / L'}
        targets = [(1,'P',None),(2,'L1','BUS / L'),(3,'L2','BUS / L')]
        direct, bus = bytes([1,0,0,0,0]), bytes([0,0,0,0,1])
        routes = {2:direct, 3:bus, 4:bus, 5:direct}
        issues, warnings = [], []
        layout_flp.check_mixer(targets, labels, routes, issues, warnings)
        self.assertEqual(issues+warnings, [])
        routes.update({3:bytes([0,1,0,0,1]), 5:bytes(5)})
        labels[6] = 'p'
        layout_flp.check_mixer(targets[::-1], labels, routes, issues, warnings)
        for text in ('重名', '顺序', '侧链', '未识别到输出'):
            self.assertIn(text, ' '.join(issues+warnings))

    def test_static_layout_checks(self):
        plan, _, expected = layout.plan(self.midi, self.spec)
        path = self.root/'demo.flp'
        for width in (32,60):
            fixture(path, width=width)
            self.assertEqual(layout_flp.verify(path, plan, expected)['result'], 'recognized_layout_consistent')
        for option, text in [('split','一个 Pattern'),('duplicate','一次'),('stack','共用'),
                             ('cropped','曲尾'),('shifted','时值'),('no_bus','总线'),
                             ('reroute','Master'),('wrong_preset_host','音源'),('flat','力度'),
                             ('renamed','名称不符'),('reversed_rows','行顺序'),('muted_note','力度')]:
            with self.subTest(option=option):
                fixture(path, **{option:True})
                report = layout_flp.verify(path, plan, expected)
                self.assertIn(text, ' '.join(report['issues']+report['warnings']))

    def test_parts_preserve_group_bytes_and_complete_timeline(self):
        # Initial silence on the two layers, then a long rest after the last control.
        self.midi.tracks[0][-1].time += 480*60
        plain, group_files, expected = layout.plan(self.midi, self.spec)
        plan, files, notes = layout.plan(self.midi, self.spec, parts=True)
        self.assertEqual(notes, expected)
        self.assertEqual(len(files), 5)
        for i, group in enumerate(plan['groups'], 1):
            name = group['midi']
            self.assertEqual(files[name], group_files[name])
            source = mido.MidiFile(file=BytesIO(files[name]))
            for j, voice in enumerate(group['channels'], 1):
                path = voice.pop('part')
                self.assertEqual(path, f'parts/part-{i:03d}-{j:02d}.mid')
                part = mido.MidiFile(file=BytesIO(files[path]))
                self.assertEqual(layout.scan(part)[0]['sources'].keys(), {'1@0:1'})
                self.assertEqual(part.ticks_per_beat, source.ticks_per_beat)
                self.assertEqual(len(part.tracks), 2)
                self.assertEqual(part.tracks[0], source.tracks[0])
                self.assertEqual(part.tracks[1], [m if m.is_meta else m.copy(channel=0)
                                                   for m in source.tracks[j]])
                self.assertGreater(part.length, 30.)
                self.assertEqual(part.length, source.length)
                self.assertEqual(sum(m.time for m in part.tracks[1]), group['length_ticks'])
        self.assertEqual(plan, plain)

    def test_cli_does_not_overwrite(self):
        mid, folder, flp = self.root/'score.mid', self.root/'grouped', self.root/'project.flp'
        self.midi.save(mid)
        def run(*args):
            return subprocess.run([sys.executable,'-IB',ROOT/'scripts/layout.py',*args], capture_output=True)
        self.assertEqual(len(json.loads(run('scan',mid).stdout)['sources']), 4)
        args = ('plan',mid,MAP,'--out',folder)
        out = run(*args)
        self.assertEqual(out.returncode, 0, out.stdout+out.stderr)
        self.assertEqual(len(list(folder.glob('*.mid'))),2)
        self.assertFalse((folder/'parts').exists())
        parts = self.root/'with-parts'
        out = run('plan',mid,MAP,'--parts','--out',parts)
        self.assertEqual(out.returncode, 0, out.stdout+out.stderr)
        listing = json.loads((parts/'layout.json').read_bytes())
        self.assertEqual(listing, json.loads(out.stdout))
        self.assertEqual(len(list((parts/'parts').glob('*.mid'))), 3)
        for group in listing['groups']:
            self.assertEqual((parts/group['midi']).read_bytes(), (folder/group['midi']).read_bytes())
            for voice in group['channels']:
                self.assertTrue((parts/voice['part']).is_file())
        self.assertEqual(run(*args).returncode, 1)
        fixture(flp)
        self.assertEqual(run('verify',mid,MAP,flp).returncode, 0)
        fixture(flp,duplicate=True)
        self.assertEqual(run('verify',mid,MAP,flp).returncode, 2)


if __name__ == '__main__':
    unittest.main()
