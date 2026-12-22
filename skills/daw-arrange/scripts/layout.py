"""Plan one full-length FL Pattern per sound or explicit layer group. Never writes an FLP."""
import argparse
from collections import Counter, defaultdict
from io import BytesIO
from itertools import groupby
import json
from pathlib import Path
import struct
import sys

import mido

sys.path.insert(0, str(Path(__file__).resolve().parent))
from performance import decode
from prefs import dump, emit
from score import Bars


def scan(midi):
    _, names = decode(midi)  # Validate the common clock, including simultaneous tempo changes.
    end = Bars(midi, 0).end
    lanes = defaultdict(list)
    grid, unsupported = [], set()
    for track, messages in enumerate(midi.tracks):
        tick = port = 0
        for i, msg in enumerate(messages):
            tick += msg.time
            if msg.type == 'midi_port':
                port = msg.port
            elif not msg.is_meta and hasattr(msg, 'channel'):
                # Preserve the original order across MIDI channels of a single source track.
                lane = f'{track}@{port}:{msg.channel+1}'
                lanes[lane].append((tick, track, i, lane, msg))
                if msg.type == 'program_change' or getattr(msg, 'control', None) in (0, 32):
                    unsupported.add(f'{lane} Bank/Program')
            elif msg.type in ('set_tempo', 'time_signature', 'key_signature', 'marker', 'cue_marker', 'smpte_offset'):
                grid.append((tick, msg))
            elif msg.type not in ('track_name', 'instrument_name', 'end_of_track',
                                  'copyright', 'lyrics', 'text', 'sequence_number'):
                unsupported.add(msg.type)
    grid.sort(key=lambda p: p[0])
    report = dict(ppq=midi.ticks_per_beat, end_tick=end, unsupported=sorted(unsupported),
                  sources={k: dict(name=names[v[0][1]], events=Counter(e[-1].type for e in v))
                           for k, v in lanes.items()})
    return report, lanes, grid


def field(row, name):
    val = row.get(name)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f'{name} 需填实际名称')
    return val.strip()


def route(lane):
    return lane.split('@', 1)[1]


def controller(msg):
    if msg.type == 'control_change':
        return f'CC{msg.control}'
    if msg.type == 'polytouch':
        return f'polytouch.{msg.note}'
    return msg.type


def groups(spec, lanes):
    """First appearance determines order and the merged rack label."""
    if not isinstance(spec, dict) or set(spec) != {'voices'} or not isinstance(spec['voices'], list):
        raise ValueError('方案需包含 voices 列表')
    sounds = {}
    for row in spec['voices']:
        if not isinstance(row, dict) or set(row) - {'name', 'plugin', 'preset', 'sources', 'layer', 'shared_controls'}:
            raise ValueError('声部含未知字段')
        name, plugin, preset = (field(row, k) for k in ('name', 'plugin', 'preset'))
        layer = field(row, 'layer') if 'layer' in row else None
        voice = sounds.setdefault((plugin.casefold(), preset.casefold()),
                                  dict(name=name, plugin=plugin, preset=preset, sources=[], layer=None))
        if 'shared_controls' in row:
            shared = row['shared_controls']
            if (not isinstance(shared, list) or not all(isinstance(k, str) for k in shared)
                    or len(shared) != len(set(shared))):
                raise ValueError(f'{name} shared_controls 应列出共用的控制器名称')
            if 'shared_controls' in voice and voice['shared_controls'] != sorted(shared):
                raise ValueError(f'{name} 同一预设的 shared_controls 声明不一致')
            voice['shared_controls'] = sorted(shared)
        if layer:
            if voice['layer'] and voice['layer'] != layer:
                raise ValueError(f'{name} 同一预设不能拆给两个叠层组')
            voice['layer'] = layer
        if not isinstance(row.get('sources'), list) or not row['sources']:
            raise ValueError(f'{name} 缺少来源轨')
        for lane in row['sources']:
            if not isinstance(lane, str) or lane not in lanes or lane in voice['sources']:
                raise ValueError(f'{name} 来源不存在或重复 {lane}')
            voice['sources'].append(lane)

    result, used, labels = {}, {}, set()
    controls = defaultdict(set)
    for lane, events in lanes.items():
        if any(e[-1].type not in ('note_on', 'note_off') for e in events):
            controls[route(lane)].add(lane)
    for voice in sounds.values():
        name, layer = voice['name'], voice.pop('layer')
        group = layer or name
        if name.casefold() in labels or name.casefold().startswith('bus / '):
            raise ValueError(f'通道重名或与总线重名 {name}')
        labels.add(name.casefold())
        if group in result and (not layer or not result[group]['layered']):
            raise ValueError(f'独立音色与叠层组重名 {group}')
        for lane in voice['sources']:
            has_keys = any(e[-1].type in ('note_on', 'note_off') for e in lanes[lane])
            if used.setdefault(lane, group) != group and has_keys:
                raise ValueError(f'{lane} 同一演奏用于多个音色时请写明同一 layer')
            missing = controls[route(lane)].difference(voice['sources'])
            if has_keys and missing:
                raise ValueError(f'{name} {lane} 拆分后缺同端口通道的控制轨 {sorted(missing)}，请核对路由')
        result.setdefault(group, dict(layered=bool(layer), voices=[]))['voices'].append(voice)
    if not result or set(lanes) != set(used):
        raise ValueError(f'须覆盖全曲音符和控制轨，遗漏 {sorted(set(lanes)-set(used))}')
    if len({k.casefold() for k in result}) != len(result):
        raise ValueError('组名仅大小写不同')
    return result


def ordered(events, held):
    """Keep per-lane order. At a shared boundary, release the old key before retriggering."""
    for tick, simultaneous in groupby(events, key=lambda e: e[0]):
        batch = list(simultaneous)
        order = list(range(len(batch)))
        for i, (_, _, _, lane, msg) in enumerate(batch):
            if msg.type != 'note_on' or not msg.velocity or msg.note not in held:
                continue
            old = held[msg.note][1]
            if lane == old:
                continue
            before = []
            for j in order[order.index(i)+1:]:
                _, _, _, other, off = batch[j]
                if other != old:
                    continue
                before.append(j)
                if (off.type == 'note_off' or (off.type == 'note_on' and not off.velocity)) and off.note == msg.note:
                    # Keep control events preceding this note-off on its source lane.
                    keep = set(before)
                    order = [k for k in order if k not in keep]
                    pos = order.index(i)
                    order[pos:pos] = before
                    break
        for j in order:
            yield batch[j]


def check_controls(voice, sequence):
    """Compare per-port MIDI states to the single destination through attacks, holds and pedal tails."""
    shared = set(voice.get('shared_controls', ()))
    allowed = {'pitchwheel', 'aftertouch'} | {f'CC{i}' for i in range(120)}
    if shared - allowed:
        raise ValueError(f'未知的 shared_controls {sorted(shared-allowed)}')
    if len({route(src) for src in voice['sources']}) < 2:
        return
    # Unspecified controllers have no safe assumed initial value.
    initial = {'pitchwheel': 0, 'aftertouch': 0, 'CC1': 0, 'CC11': 127, 'CC64': 0}
    local, merged = defaultdict(dict), {}
    pressed, sustained = set(), set()

    def check(lane, note, keys):
        source = route(lane)
        for key in keys:
            if key in shared or key.startswith('polytouch.') and key != f'polytouch.{note}':
                continue
            expected = local[source].get(key, initial.get(key))
            value, origin = merged[key]
            if expected != value:
                before = '未设置' if expected is None else expected
                raise ValueError(f"{voice['name']} tick {tick} 跨通道控制冲突，{origin} 的 {key} "
                                 f"会改变 {lane} 键 {note}（{before} → {value}），请核对独立演奏控制")

    for tick, batch in groupby(sequence, key=lambda e: e[0]):
        changed = set()
        pedal_cuts = set()
        for _, lane, msg in batch:
            source = route(lane)
            if msg.type in ('note_on', 'note_off'):
                check(lane, msg.note, merged)
                key = lane, msg.note
                if msg.type == 'note_on' and msg.velocity:
                    pressed.add(key)
                else:
                    pressed.remove(key)
                    if merged.get('CC64', (0,))[0] >= 64:
                        sustained.add(key)
                continue
            # These messages are stateful across different CC numbers or change key lifetimes.
            if msg.type == 'control_change' and (msg.control in (6, 38, 66) or
                                                 96 <= msg.control <= 101 or msg.control >= 120):
                raise ValueError(f'{lane} tick {tick} CC{msg.control} 跨通道合并需先核对参数或按键状态')
            key = controller(msg)
            value = msg.pitch if key == 'pitchwheel' else msg.value
            local[source][key] = value
            merged[key] = value, lane
            changed.add(key)
            if key == 'CC64' and value < 64:
                if key in shared:
                    sustained.clear()
                else:
                    sustained = {k for k in sustained if route(k[0]) != source}
                    pedal_cuts.update(sustained)
        # Re-pedalling within one tick restores the value but cannot restore lost tails.
        if pedal_cuts & sustained:
            lane, note = min(pedal_cuts & sustained)
            raise ValueError(f'{lane} tick {tick} 跨通道控制冲突，CC64 换踏会截断键 {note} 的延音')
        # Matching curves on separate routes may contain identical messages at this tick.
        if changed:
            keys = sorted(changed)
            for lane, note in sorted(pressed | sustained):
                check(lane, note, keys)


def merge(voice, lanes, channel):
    events = sorted((event for lane in voice['sources'] for event in lanes[lane]), key=lambda e: e[:3])
    notes, held, controls, output = [], {}, {}, []
    sequence = []
    for tick, _, _, lane, msg in ordered(events, held):
        sequence.append((tick, lane, msg))
        if msg.type in ('note_on', 'note_off'):
            if msg.type == 'note_on' and msg.velocity:
                if msg.note in held:
                    raise ValueError(f'{lane} tick {tick} 合并后同键 {msg.note} 重叠，先核对重触与收音')
                held[msg.note] = (tick, lane, msg.velocity)
            else:
                start, src, vel = held.pop(msg.note, (None, None, None))
                if src != lane or tick == start:
                    raise ValueError(f'{lane} tick {tick} 键 {msg.note} 起止配对异常')
                notes.append((start, tick-start, msg.note, vel))
        else:
            key = (tick, msg.type, getattr(msg, 'control', None), getattr(msg, 'note', None))
            prior = controls.setdefault(key, {})
            value = tuple(msg.bytes()[1:])
            prior.setdefault(lane, set()).add(value)
            if len(prior) > 1 and any(v != {value} for v in prior.values()):
                raise ValueError(f'{lane} 合并后同刻控制冲突 {key}')
        output.append((tick, msg.copy(channel=channel)))
    if held or not notes:
        raise ValueError(f"{voice['name']} 无完整音符或仍有未释放的键 {sorted(held)}")
    check_controls(voice, sequence)
    return output, notes


def track(midi, name, events, end):
    # Preserve the original SMF text bytes; encode new rack names as UTF-8.
    t = midi.add_track(name.encode('utf-8').decode('latin1'))
    last = 0
    for tick, msg in events:
        t.append(msg.copy(time=tick-last))
        last = tick
    t.append(mido.MetaMessage('end_of_track', time=end-last))


def encode(midi, label):
    data = BytesIO()
    midi.save(file=data)
    copy = mido.MidiFile(file=BytesIO(data.getvalue()))
    if copy.ticks_per_beat != midi.ticks_per_beat or copy.tracks != midi.tracks:
        raise ValueError(f'{label} 导出后音符、控制或时间轴读回不一致')
    return data.getvalue()


def plan(midi, spec, *, parts=False):
    info, lanes, grid = scan(midi)
    if info['unsupported']:
        raise ValueError(f"先在副本核对并处理换库或特殊事件 {info['unsupported']}")
    groups_out, files, expected = [], {}, {}
    for i, (name, group) in enumerate(groups(spec, lanes).items(), 1):
        voices = group['voices']
        if len(voices) > 16:
            raise ValueError(f'{name} 超过单端口 16 路，请在宿主核实多端口布置')
        bus = 'BUS / ' + name if len(voices) > 1 else None
        part = mido.MidiFile(type=1, ticks_per_beat=info['ppq'])
        track(part, name, grid, info['end_tick'])
        for j, voice in enumerate(voices):
            events, notes = merge(voice, lanes, j)
            track(part, voice['name'], events, info['end_tick'])
            expected[voice['name']] = notes
            voice.update(midi_channel=j+1, insert=voice['name'], notes=len(notes),
                         control_events=len(events)-2*len(notes), first_tick=events[0][0],
                         last_tick=events[-1][0])
        filename = f'pattern-{i:03d}.mid'
        files[filename] = encode(part, name)
        if parts:
            # Copy the finished rack track, including leading and trailing rests.
            for j, voice in enumerate(voices, 1):
                solo = mido.MidiFile(type=1, ticks_per_beat=info['ppq'])
                solo.tracks.append(part.tracks[0])
                solo.tracks.append(mido.MidiTrack(
                    msg if msg.is_meta else msg.copy(channel=0) for msg in part.tracks[j]))
                voice['part'] = f'parts/part-{i:03d}-{j:02d}.mid'
                files[voice['part']] = encode(solo, voice['name'])
        groups_out.append(dict(pattern=name, playlist_row=i, start_tick=0, length_ticks=info['end_tick'],
                               placements=1, midi=filename, bus=bus, channels=voices))
    return dict(ppq=info['ppq'], groups=groups_out,
                scope='分组与导入用 MIDI 预演。预设身份按方案，未写入 FLP，未验证音源、路由或发声。'), files, expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for action in ('scan', 'plan', 'verify'):
        p = sub.add_parser(action)
        p.add_argument('midi', type=Path)
        if action != 'scan':
            p.add_argument('mapping', type=Path)
        if action == 'plan':
            p.add_argument('--out', type=Path)
            p.add_argument('--parts', action='store_true', help='在 --out 下附加逐层单通道 MIDI，仅用于离线核对')
        if action == 'verify':
            p.add_argument('flp', type=Path)
    args = parser.parse_args()
    midi = mido.MidiFile(args.midi)
    if args.action == 'scan':
        emit(scan(midi)[0])
        return 0
    result, files, notes = plan(midi, json.loads(args.mapping.read_bytes()),
                                parts=args.action == 'plan' and args.parts)
    if args.action == 'verify':
        from layout_flp import verify
        check = verify(args.flp, result, notes)
        emit(check)
        return 2 if check['issues'] else 3 if check['warnings'] else 0
    if args.out:
        args.out.mkdir()
        if args.parts:
            (args.out/'parts').mkdir()
        for name, data in files.items():
            with (args.out/name).open('xb') as f:
                f.write(data)
        with (args.out/'layout.json').open('xb') as f:
            f.write(dump(result))
    emit(result)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, IndexError, EOFError, KeyError, struct.error) as err:
        emit({'error': str(err)})
        sys.exit(1)
