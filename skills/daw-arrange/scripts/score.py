"""Read-only note and section evidence for synchronous PPQ files. Never quantizes MIDI."""
import argparse
from bisect import bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass
import json
from pathlib import Path
import sys

import mido

sys.path.insert(0, str(Path(__file__).resolve().parent))
from performance import decode
from prefs import emit


class Bars:
    """Piecewise bar map. A shortened bar at a meter change is explicitly reported."""
    def __init__(self, midi, pickup):
        self.ppq, self.pickup = midi.ticks_per_beat, pickup
        self.warnings, self.end = [], 0
        signatures = {}
        for track in midi.tracks:
            tick = 0
            for msg in track:
                tick += msg.time
                if msg.type == 'time_signature':
                    sig = msg.numerator, msg.denominator
                    if msg.notated_32nd_notes_per_beat != 8 or not sig[0]:
                        raise ValueError('请先核对非常规拍号或记谱单位')
                    if tick in signatures and signatures[tick] != sig:
                        raise ValueError(f'tick {tick} 拍号冲突')
                    signatures[tick] = sig
            self.end = max(self.end, tick)
        if 0 not in signatures:
            signatures[0] = (4, 4)
            self.warnings.append('起点未写拍号，暂用 4/4')
        if type(pickup) is not int or pickup < 0:
            raise ValueError('pickup_ticks 需为非负整数')
        self.ticks, self.numbers, self.lengths, self.meters = [], [], [], []
        bar = 1
        for tick, (num, den) in sorted(signatures.items()):
            if self.meters and (num, den) == self.meters[-1]:
                continue
            length, rem = divmod(self.ppq * 4 * num, den)
            if not length or rem:
                raise ValueError('当前 PPQ 不能用整数 tick 表示小节长度')
            if not tick:
                if pickup >= length:
                    raise ValueError('弱起需短于一个完整小节')
                tick = pickup
            else:
                if tick < pickup:
                    raise ValueError('弱起中途变拍，请先确认首个强拍')
                full, short = divmod(tick - self.ticks[-1], self.lengths[-1])
                bar += full + bool(short)
                if short:
                    self.warnings.append(f'tick {tick} 中途变拍，前一小节按短小节计')
                if tick == pickup:
                    self.ticks.clear()
                    self.numbers.clear()
                    self.lengths.clear()
                    self.meters.clear()
            self.ticks.append(tick)
            self.numbers.append(bar)
            self.lengths.append(length)
            self.meters.append((num, den))

    def start(self, bar):
        if type(bar) is not int or bar < 1:
            raise ValueError('小节号从 1 起')
        i = bisect_right(self.numbers, bar) - 1
        return self.ticks[i] + (bar - self.numbers[i]) * self.lengths[i]

    def location(self, tick):
        i = bisect_right(self.ticks, tick) - 1
        if i < 0:
            return dict(bar=0, tick_in_bar=tick)
        count, offset = divmod(tick - self.ticks[i], self.lengths[i])
        return dict(bar=self.numbers[i]+count, tick_in_bar=offset)

    def grid(self, first, last):
        """Describe the meter map over an interval without expanding every bar."""
        start = self.start(first)
        i = bisect_right(self.numbers, first) - 1
        changes = [(b-first, t-start, m) for b,t,m in
                   zip(self.numbers,self.ticks,self.meters) if first < b <= last]
        return last-first, self.start(last+1)-start, self.meters[i], changes


@dataclass(frozen=True)
class Note:
    start: int
    end: int
    key: int
    velocity: int
    seconds: float


def read_notes(routes, bars):
    tracks = defaultdict(list)
    issues = []
    for route, events in routes.items():
        active = defaultdict(deque)
        sounding = defaultdict(set)
        for tick, sec, ti, msg in events:
            if msg.type not in ('note_on', 'note_off'):
                continue
            lane = ti, route
            held = active[ti, msg.note]
            info = dict(track=ti, route=route, key=msg.note, tick=tick, **bars.location(tick))
            if msg.type == 'note_on' and msg.velocity:
                if held:
                    issues.append(dict(kind='same_key_overlap', **info))
                others = sounding[msg.note] - {ti}
                if others:
                    issues.append(dict(kind='shared_route_overlap', other_tracks=sorted(others), **info))
                sounding[msg.note].add(ti)
                held.append((tick, sec, msg.velocity))
            elif not held:
                issues.append(dict(kind='orphan_off', **info))
            else:
                onset, seconds, velocity = held.popleft()
                if not held:
                    sounding[msg.note].discard(ti)
                if onset == tick:
                    issues.append(dict(kind='zero_length', **info))
                else:
                    tracks[lane].append(Note(onset, tick, msg.note, velocity, seconds))
        for (ti, key), held in active.items():
            for tick, _, _ in held:
                issues.append(dict(kind='missing_off', track=ti, route=route, key=key, tick=tick,
                                   **bars.location(tick)))
    for notes in tracks.values():
        notes.sort(key=lambda n: (n.start, n.key, n.end, n.velocity))
    return tracks, issues


def pitch(key):
    if type(key) is not int or not 0 <= key <= 127:
        raise ValueError('音区、键位或移调后的音高需在 0–127')
    return key


def select_parts(tracks, specs):
    if specs is None:
        specs = [dict(track=t, route=r, name=f'{t}@{r}') for t, r in sorted(tracks)]
    if not isinstance(specs, list) or not specs:
        raise ValueError('没有可分析的声部')
    result, used = {}, set()
    for spec in specs:
        if set(spec) - {'name', 'track', 'route', 'range', 'skip', 'only', 'transpose', 'mono'}:
            raise ValueError('声部含未知字段')
        name = spec['name']
        lane = spec['track'], spec['route']
        if not isinstance(name, str) or not name.strip() or name in result:
            raise ValueError('声部名称须非空且唯一')
        if type(lane[0]) is not int or lane not in tracks:
            raise ValueError(f'{name} 没有匹配的轨道与路由，先不带方案运行')
        shift, mono = spec.get('transpose', 0), spec.get('mono', False)
        if type(shift) is not int or type(mono) is not bool:
            raise ValueError('transpose 需为整数，mono 需为布尔值')
        lo, hi = spec.get('range', [0, 127])
        if pitch(lo) > pitch(hi):
            raise ValueError('音区下限不能高于上限')
        skip = set(map(pitch, spec.get('skip', [])))
        only = set(map(pitch, spec['only'])) if 'only' in spec else None
        notes = [Note(n.start, n.end, pitch(n.key + shift), n.velocity, n.seconds)
                 for n in tracks[lane] if n.key not in skip and (only is None or n.key in only)]
        if not notes:
            raise ValueError(f'{name} 过滤后无音符，请检查键位')
        used.add(lane)
        result[name] = notes, lo, hi, mono
    return result, sorted(set(tracks) - used)


def describe(part, bars):
    notes, lo, hi, mono = part
    keys = [n.key for n in notes]
    def at(n):
        return dict(key=n.key, tick=n.start, sec=round(n.seconds, 4), **bars.location(n.start))
    outside = [at(n) for n in notes if not lo <= n.key <= hi]
    info = dict(notes=len(notes), pitch_range=[min(keys), max(keys)], out_of_range=len(outside),
                examples=outside[:12], first=at(notes[0]))
    if mono:
        overlaps = []
        prev = notes[0]
        for n in notes[1:]:
            if prev.end > n.start:
                overlaps.append(dict(previous_key=prev.key, overlap_ticks=min(prev.end, n.end)-n.start, **at(n)))
            if n.end >= prev.end:
                prev = n
        info.update(overlapping_entries=len(overlaps), overlaps=overlaps[:12])
        if len(notes) > 1 and not overlaps:
            a, b = max(zip(notes, notes[1:]), key=lambda x: abs(x[0].key-x[1].key))
            info['largest_step'] = dict(previous_key=a.key, semitones=b.key-a.key, **at(b))
    return info


def crossings(lower, upper, bars):
    # Sweep note starts. Only overlapping intervals can be inverted.
    events = [(n.start, j, n) for j, line in enumerate((lower, upper)) for n in line]
    active = [[], []]
    count, examples = 0, []
    for tick, side, note in sorted(events, key=lambda e: e[:2]):
        other = 1 - side
        active[other] = [n for n in active[other] if n.end > tick]
        for n in active[other]:
            low, high = (n, note) if side else (note, n)
            if low.key > high.key:
                count += 1
                if len(examples) < 12:
                    examples.append(dict(tick=tick, sec=round(note.seconds, 4), **bars.location(tick),
                                         lower_key=low.key, upper_key=high.key,
                                         overlap_ticks=min(low.end, high.end)-tick))
        active[side].append(note)
    return dict(inverted_pairs=count, examples=examples)


def excerpt(notes, left, right):
    # Clip to the interval, preserving the distinction between held notes and fresh attacks.
    return sorted((max(n.start-left, 0), min(n.end, right)-left, n.start < left, n.key, n.velocity)
                  for n in notes if n.start < right and n.end > left)


def compare(a, b):
    if not a and not b:
        return dict(change='both_silent')
    if not a or not b:
        return dict(change='enters' if b else 'drops_out')
    same_rhythm = [n[:3] for n in a] == [n[:3] for n in b]
    if not same_rhythm:
        # Report small timing edits explicitly. Pairing chords by sorted row can
        # mislabel rolled chords, so require the same key and carry-in sequence.
        if [n[2:4] for n in a] == [n[2:4] for n in b]:
            return dict(change='timing_same_key_sequence',
                        max_start_delta_ticks=max(abs(x[0]-y[0]) for x,y in zip(a,b)),
                        max_end_delta_ticks=max(abs(x[1]-y[1]) for x,y in zip(a,b)),
                        velocity_changed=any(x[4]!=y[4] for x,y in zip(a,b)))
        return dict(change='timing_or_texture')
    shifts = {y[3]-x[3] for x, y in zip(a, b)}
    if len(shifts) > 1:
        return dict(change='pitches', changed_keys=sum(x[3]!=y[3] for x,y in zip(a,b)))
    shift = shifts.pop()
    if shift:
        return dict(change='transposed', semitones=shift)
    return dict(change='same_notes' if a == b else 'velocity_only')


def review(midi, plan=None):
    if plan is None:
        plan = {}
    if not isinstance(plan, dict) or set(plan)-{'pickup_ticks', 'parts', 'order', 'sections', 'compare'}:
        raise ValueError('未知方案字段，请核对说明')
    routes, labels = decode(midi)
    bars = Bars(midi, plan.get('pickup_ticks', 0))
    tracks, issues = read_notes(routes, bars)
    if not tracks:
        raise ValueError(f'文件没有完整的正时值音符，配对疑点 {len(issues)} 处')
    parts, unused = select_parts(tracks, plan.get('parts'))
    checks = []
    for lower, upper in plan.get('order', []):
        if lower == upper or lower not in parts or upper not in parts:
            raise ValueError('order 需为两个不同的已选声部名，先低后高')
        checks.append(dict(lower=lower, upper=upper, **crossings(parts[lower][0], parts[upper][0], bars)))
    sections, slices = {}, {}
    for label, (start, last) in plan.get('sections', {}).items():
        if type(last) is not int or type(start) is not int or last < start or not label.strip():
            raise ValueError('段落需为有效名称与起止小节号，含末小节')
        left, right = bars.start(start), bars.start(last+1)
        if left >= bars.end:
            raise ValueError(f'{label} 起点超出 MIDI')
        if right > bars.end:
            bars.warnings.append(f'{label} 末尾超出 MIDI，不能确认是否有意留白')
        slices[label] = {k: excerpt(v[0], left, right) for k, v in parts.items()}
        sections[label] = dict(bars=[start, last], ticks=[left, right], parts={
            k: dict(attacks=sum(not n[2] for n in ns), onset_positions=len({n[0] for n in ns if not n[2]}),
                    carry_in=sum(n[2] for n in ns)) for k, ns in slices[label].items()})
    diffs = []
    for a, b in plan.get('compare', []):
        if a == b or a not in slices or b not in slices:
            raise ValueError('compare 需为两个不同的已列段落名')
        if any(i['kind'] in ('missing_off','orphan_off','zero_length','same_key_overlap')
               and (i['track'], i['route']) not in unused for i in issues):
            diffs.append(dict(pair=[a, b], skipped='所选轨道存在缺失、零时值或同键配对歧义，请先核实'))
        elif any(sections[label]['ticks'][1] > bars.end for label in (a,b)):
            diffs.append(dict(pair=[a, b], skipped='导出未覆盖完整段落，请保留末尾休止'))
        elif bars.grid(*sections[a]['bars']) != bars.grid(*sections[b]['bars']):
            diffs.append(dict(pair=[a, b], skipped='拍号或小节长度序列不同'))
        else:
            diffs.append(dict(pair=[a, b], parts={k: compare(slices[a][k], slices[b][k]) for k in parts}))
    return dict(ppq=bars.ppq, pickup_ticks=bars.pickup, end_tick=bars.end, warnings=bars.warnings,
                meters=[dict(bar=b, tick=t, meter=m) for b,t,m in zip(bars.numbers,bars.ticks,bars.meters)],
                lanes=[dict(track=t, label=labels[t], route=r, paired_notes=len(v), unused=(t,r) in unused)
                       for (t,r), v in sorted(tracks.items())],
                pairing_issues=len(issues), pairing_examples=issues[:16],
                parts={k: describe(v, bars) for k, v in parts.items()}, order=checks,
                sections=sections, comparisons=diffs,
                scope='按文件轨、端口、通道、键号先进先出配对。未配对音不参与声部统计，重叠同键需复核共用实例和同刻顺序。'
                      '只比较段内键按下与松开、移调后键号和起音力度，精确到 tick。忽略踏板、弯音、CC、音色和音频。'
                      '重叠、交叉与重复均可有意使用。')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('midi')
    parser.add_argument('--plan', type=Path)
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text(encoding='utf-8-sig')) if args.plan else {}
        emit(review(mido.MidiFile(args.midi), plan))
    except (ValueError, OSError, TypeError, AttributeError, KeyError, EOFError, IndexError) as err:
        emit(dict(error=str(err)))
        sys.exit(1)
