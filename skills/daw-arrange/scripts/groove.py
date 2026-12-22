"""Extract per-role MIDI timing and accents, preview a transfer, optionally save a new MIDI."""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from statistics import median
import argparse
import json
import sys

import mido

sys.path.insert(0, str(Path(__file__).resolve().parent))
from performance import decode
from prefs import emit
from score import Bars, pitch, read_notes


def fields(obj, allowed):
    if not isinstance(obj, dict) or set(obj) - set(allowed.split()):
        raise ValueError('请检查字段，可用 ' + allowed)


def strength(role, key, default):
    v = role.get(key, default)
    if type(v) not in (int, float) or not 0 <= v <= 1:
        raise ValueError(key + ' 需为 0–1 的数值')
    return v


class Piece:
    def __init__(self, midi, spec):
        fields(spec, 'pickup_ticks bars')
        self.midi = midi
        self.bars = Bars(midi, spec.get('pickup_ticks', 0))
        self.left, self.right = self.bars.pickup, self.bars.end
        if 'bars' in spec:
            first, last = spec['bars']
            if type(last) is not int or type(first) is not int or first > last:
                raise ValueError('bars 需为起止小节，含末小节')
            self.left, self.right = self.bars.start(first), self.bars.start(last+1)
            if self.right > self.bars.end:
                raise ValueError('选段未完整导出，请保留尾部休止或缩小范围')
        routes, _ = decode(midi)
        self.notes, self.issues = read_notes(routes, self.bars)
        self.messages, self.controls, self.seconds = {}, defaultdict(list), {}
        for route, events in routes.items():
            for t, sec, track, msg in events:
                if msg.type in ('note_on', 'note_off'):
                    on = msg.type == 'note_on' and msg.velocity > 0
                    self.messages[track, route, msg.note, t, on] = id(msg)
                    self.seconds[t] = sec
                else:
                    self.controls[route].append(t)
        self.ends, self.fixed = [], []
        for track in midi.tracks:
            t = 0
            for msg in track:
                t += msg.time
                if msg.type in ('midi_port', 'sysex', 'set_tempo', 'time_signature'):
                    self.fixed.append(t)
            self.ends.append(t)
        self.fixed.sort()

    def crosses_control(self, route, before, after):
        if before == after:
            return False
        a, b = sorted((before, after))
        return any(bisect_right(ts, b) > bisect_left(ts, a)
                   for ts in (self.fixed, self.controls[route]))


@dataclass
class Hit:
    bar: int
    slot: int
    notes: list
    offset: float
    velocity: float
    gate: float
    previous_end: int
    next_start: int


def groups(piece, lane, grid):
    fields(lane, 'track route only skip')
    ti, route = lane['track'], lane['route']
    if type(ti) is not int or (ti, route) not in piece.notes:
        raise ValueError(f'请用 score.py 核实轨号与路由 {ti}@{route}')
    only = set(map(pitch, lane.get('only', range(128)))) - set(map(pitch, lane.get('skip', [])))
    for i in piece.issues:
        if i['route'] == route and i['key'] in only and (ti == i['track'] or ti in i.get('other_tracks', [])):
            raise ValueError(f'请先处理同键配对或共用路由歧义 {ti}@{route} tick {i["tick"]}')
    step, rem = divmod(piece.bars.ppq*4, grid)
    if rem or not step:
        raise ValueError('PPQ 不能整除所选网格')
    attacks = defaultdict(list)
    for n in piece.notes[ti, route]:
        if n.key in only:
            attacks[n.start].append(n)
    starts = sorted(attacks)
    cells, skipped = defaultdict(list), Counter()
    end = 0
    for i, t in enumerate(starts):
        ns = attacks[t]
        prev = end
        end = max(end, *(n.end for n in ns))
        if not piece.left <= t < piece.right:
            continue
        loc = piece.bars.location(t)
        bar, pos = loc['bar'], loc['tick_in_bar']
        bi = bisect_right(piece.bars.ticks, t)-1
        length = piece.bars.lengths[bi]
        slot = round(pos/step)
        offset = (pos-slot*step)/step
        if length % step or piece.bars.start(bar+1)-piece.bars.start(bar) != length:
            skipped['partial_meter'] += 1
        elif abs(offset) > .4000001 or slot*step >= length:
            skipped['ambiguous_grid'] += 1
        else:
            nxt = starts[i+1] if i+1 < len(starts) else piece.ends[ti]+1
            cells[piece.bars.meters[bi], bar, slot].append(Hit(
                bar, slot, ns, offset, median(n.velocity for n in ns),
                median(n.end-t for n in ns)/step, prev, nxt))
    by_meter = defaultdict(list)
    for (meter, _, _), hits in cells.items():
        if len(hits) == 1:
            by_meter[meter].append(hits[0])
        else:
            skipped['multiple_attacks_in_cell'] += len(hits)
    if not by_meter:
        raise ValueError(f'{ti}@{route} 没有可用落点，核对选段、键位和网格 {dict(skipped)}')
    return step, by_meter, skipped


def profile(hits, grid, meter):
    slots = defaultdict(list)
    points = {}
    for h in hits:
        slots[h.slot].append(h)
        points[h.bar, h.slot] = h.slot+h.offset
    even = [h.offset for h in hits if h.slot % 2 == 0]
    center = median(even or [h.offset for h in hits])
    level = median(h.velocity for h in hits)
    # Measure actual within-bar triples, so a common phase shift cancels out.
    ratios = []
    if grid >= 2*meter[1]:
        for (bar, slot), a in points.items():
            if slot % 2 == 0 and (bar, slot+1) in points and (bar, slot+2) in points:
                ratios.append((points[bar, slot+1]-a)/(points[bar, slot+2]-a))
    rows = {}
    for i, group in sorted(slots.items()):
        offset = median(h.offset for h in group)
        rows[i] = dict(count=len(group), offset=offset, relative=offset-center,
                       mad=median(abs(h.offset-offset) for h in group),
                       accent=median(h.velocity for h in group)-level, gate=median(h.gate for h in group))
    return dict(meter=meter, center=center, velocity_center=level, even_hits=len(even),
                pair_count=len(ratios), first_share=median(ratios) if ratios else None, slots=rows)


def transfer(piece, role, grid, minimum, templates, edits, claimed):
    lane = role.get('target', role['source'])
    step, by_meter, skipped = groups(piece, lane, grid)
    ti, route = lane['track'], lane['route']
    timing = strength(role, 'timing', .5)
    velocity = strength(role, 'velocity', 0)
    duration = strength(role, 'duration', 0)
    locks = role.get('lock_slots', [0])
    if not isinstance(locks, list) or any(type(s) is not int or s < 0 for s in locks):
        raise ValueError('lock_slots 需为从 0 起的网格序号数组')
    absolute = role.get('absolute', False)
    if type(absolute) is not bool:
        raise ValueError('absolute 需为布尔值')
    changed, examples, before = 0, [], []
    for meter, hits in by_meter.items():
        previous = 0
        current = profile(hits, grid, meter)
        before.append(summary(current))
        template = templates.get(meter)
        # Use the same positions on both sides. A sparse offbeat-only target
        # provides no independent anchor for inferring how late the offbeats are.
        cells = current['slots']
        common = [i for i in cells if template and i in template['slots']
                  and template['slots'][i]['count'] >= minimum]
        anchors = [i for i in common if not i%2] or common
        phase = median(cells[i]['offset']-template['slots'][i]['offset'] for i in anchors) if anchors else 0
        for h in hits:
            t = h.notes[0].start
            ids = [(piece.messages[ti, route, n.key, t, True],
                    piece.messages[ti, route, n.key, n.end, False]) for n in h.notes]
            for on, _ in ids:
                if on in claimed:
                    raise ValueError(f'{role["name"]} 与其他角色重复选择同一音符')
                claimed.add(on)
            ref = template and template['slots'].get(h.slot)
            if not ref or ref['count'] < minimum:
                skipped['no_matching_evidence'] += 1
                continue
            goal = ref['offset'] if absolute else ref['offset'] + phase
            shift = round(timing*(goal-h.offset)*step)
            if h.slot in locks:
                shift = 0
            elif (ref['mad'] > .1 or abs(shift) > .4*step or
                  abs(h.offset+shift/step) > .4000001) and shift:
                skipped['uncertain_timing'] += 1
                shift = 0
            dv = round(velocity*(ref['accent']+current['velocity_center']-h.velocity))
            dv = max(1-min(n.velocity for n in h.notes), min(dv, 127-max(n.velocity for n in h.notes)))
            length = 0
            if duration and len({n.end for n in h.notes}) == 1 and max(h.gate, ref['gate']) <= 2:
                length = round(duration*(ref['gate']-h.gate)*step)
            tail = max(n.end for n in h.notes)
            on_tick, off_tick = t+shift, tail+shift+length
            if shift or length:
                if (min(t, on_tick) < max(piece.bars.start(h.bar), h.previous_end, previous) or
                    max(tail, off_tick) > min(piece.right, h.next_start, piece.ends[ti]) or
                    off_tick <= on_tick or (h.previous_end == t and t > 0 and shift) or
                    (tail == h.next_start and shift+length)):
                    skipped['boundary_or_overlap'] += 1
                    shift = length = 0
                elif piece.crosses_control(route, t, on_tick) or any(
                        piece.crosses_control(route, n.end, n.end+shift+length) for n in h.notes):
                    skipped['control_guard'] += 1
                    shift = length = 0
            previous = tail+shift+length
            if not (shift or length or dv):
                continue
            for n, (on, off) in zip(h.notes, ids):
                edits[on] = t+shift, n.velocity+dv
                edits[off] = n.end+shift+length, None
                changed += 1
            if len(examples) < 12:
                examples.append(dict(bar=h.bar, slot=h.slot, tick=t, shift_ticks=shift,
                                     velocity_delta=dv, duration_delta_ticks=length))
    return dict(changed_notes=changed, guarded_or_skipped=dict(skipped), before=before, examples=examples)


def summary(p):
    return {k:p[k] for k in ('meter','center','velocity_center','pair_count','first_share')}


def render(piece, edits):
    """Rebuild delta times without altering the input. Verify the serialized event stream."""
    m = piece.midi
    out = mido.MidiFile(type=m.type, ticks_per_beat=m.ticks_per_beat, charset=m.charset)
    for track in m.tracks:
        t, last, timeline = 0, 0, []
        for msg in track:
            t += msg.time
            tick, velocity = edits.get(id(msg), (t, None))
            timeline.append((tick, msg if velocity is None else msg.copy(velocity=velocity)))
        result = out.add_track()
        for tick, msg in sorted(timeline, key=lambda x: x[0]):
            result.append(msg.copy(time=tick-last))
            last = tick
    data = BytesIO()
    out.save(file=data)
    data.seek(0)
    check = mido.MidiFile(file=data, charset=m.charset)
    if check.tracks != out.tracks:
        raise ValueError('MIDI 读回事件与计划不一致，未写入')
    actual = Piece(check, dict(pickup_ticks=piece.bars.pickup))
    actual.left, actual.right = piece.left, piece.right
    if actual.issues != piece.issues:
        raise ValueError('修改将改变音符配对或共用路由重叠情况，未写入')
    return data.getvalue(), actual


def run(source, plan, target=None, out=None):
    fields(plan, 'source target roles')
    if not isinstance(plan['roles'], list) or not plan['roles']:
        raise ValueError('需指定至少一个角色')
    if out and not target:
        raise ValueError('写出需要 --target')
    original = Piece(mido.MidiFile(source), plan.get('source', {}))
    dest = Piece(mido.MidiFile(target), plan.get('target', {})) if target else None
    report = dict(source_ppq=original.bars.ppq, source_warnings=original.bars.warnings, roles={},
                  scope='偏移与时长以网格为单位。first_share 只描述连续三次起音。按角色与同拍号匹配，不推断风格或音频时差。')
    edits, claimed = {}, set()
    for role in plan['roles']:
        fields(role, 'name source target grid min_hits timing velocity duration lock_slots absolute')
        name = role['name']
        grid, minimum = role.get('grid', 16), role.get('min_hits', 2)
        if not isinstance(name, str) or not name.strip() or name in report['roles']:
            raise ValueError('角色名称须非空且唯一')
        if type(grid) is not int or grid not in (4, 8, 16, 32) or type(minimum) is not int or minimum < 1:
            raise ValueError('grid 支持 4、8、16、32，min_hits 是正整数')
        _, hits, skipped = groups(original, role['source'], grid)
        templates = {m: profile(h, grid, m) for m, h in hits.items()}
        row = dict(grid=grid, profiles=list(templates.values()), source_skipped=dict(skipped))
        if dest:
            row['transfer'] = transfer(dest, role, grid, minimum, templates, edits, claimed)
        report['roles'][name] = row
    if dest:
        data, actual = render(dest, edits)
        for role in plan['roles']:
            row = report['roles'][role['name']]
            _, observed, _ = groups(actual, role.get('target', role['source']), row['grid'])
            r = row['transfer']
            r['after'] = [summary(profile(h, row['grid'], m)) for m,h in observed.items()]
            for change in r['examples']:
                t = change['tick']
                change['shift_ms'] = round((actual.seconds[t+change['shift_ticks']]-dest.seconds[t])*1000, 3)
        report.update(target_ppq=dest.bars.ppq, target_warnings=dest.bars.warnings,
                      changed_notes=len(edits)//2, readback=True, written=None)
        if out and edits:
            with Path(out).open('xb') as f:
                f.write(data)
            report['written'] = str(out)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('--target', type=Path)
    parser.add_argument('--out', type=Path, help='仅在有变化时写入新文件')
    args = parser.parse_args()
    try:
        emit(run(args.source, json.loads(args.plan.read_text(encoding='utf-8-sig')), args.target, args.out))
    except (ValueError, TypeError, KeyError, AttributeError, OSError, EOFError, IndexError) as err:
        emit(dict(error=str(err)))
        sys.exit(1)
