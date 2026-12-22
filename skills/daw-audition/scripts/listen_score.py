"""Map original audio seconds to supplied beats. Never derive MIDI triggers from audio."""
from bisect import bisect_right
from math import isfinite
from numbers import Real
from pathlib import Path
import sys

import mido

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'daw-arrange' / 'scripts'))
import score as notation
from performance import decode


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value):
        raise ValueError(f'{label} 需为有限数')
    return float(value)


def position(score, seconds):
    """Beat 1 is the first denominator unit. A pickup ends immediately before bar 1."""
    seconds = _number(seconds, 'seconds')
    rows = score['tempo']
    index = bisect_right(rows, seconds, key=lambda r: r['time']) - 1
    if index < 0 or seconds > score.get('tempo_end', float('inf')):
        return None
    row = rows[index]
    if row.get('bar') is None or row.get('bpm') is None:
        return None
    num, den = row['numerator'], row['denominator']
    advance = (seconds - row['time']) * row['bpm'] * den / 240
    bars, beat = divmod(round(row['beat'] - 1 + advance, 8), num)
    return dict(bar=row['bar'] + int(bars), beat=round(1 + beat, 8), numerator=num, denominator=den)


def _tempo_map(rows):
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise ValueError('tempo 请按时间列出速度点')
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('每个速度点须为对象')
        t = _number(row.get('time'), 'time')
        if t < 0 or result and t <= result[-1]['time']:
            raise ValueError('tempo 时间须非负、严格递增')
        bpm = row.get('bpm')
        if bpm is not None and _number(bpm, 'bpm') <= 0:
            raise ValueError('bpm 应大于零')
        old = position(dict(tempo=result), t) or {}
        num, den = (row.get(k, old.get(k)) for k in ('numerator', 'denominator'))
        if num is not None and (type(num) is not int or num <= 0):
            raise ValueError('拍号分子须为正整数')
        if den is not None and (type(den) is not int or den <= 0 or den & (den - 1)):
            raise ValueError('拍号分母须为 2 的整数次幂')
        if (num, den) != (old.get('numerator'), old.get('denominator')):
            old = {}  # Meter changes require a new downbeat reference.
        bar, beat = (row.get(k, old.get(k)) for k in ('bar', 'beat'))
        if bar is not None and (type(bar) is not int or bar < 0):
            raise ValueError('bar 需为非负整数')
        if beat is not None and not 1 <= _number(beat, 'beat') < (num or float('inf')) + 1:
            raise ValueError('拍位超出拍号')
        if None in (bar, beat, num, den):
            bar = beat = None
        result.append(dict(time=t, bpm=bpm, bar=bar, beat=beat, numerator=num, denominator=den))
    return result


class _Clock:
    """Invert the MIDI tempo map without rounding individual tempo segments."""
    def __init__(self, midi, bars, offset):
        changes, signatures, self.markers = {}, {}, []
        for track in midi.tracks:
            tick = 0
            for msg in track:
                tick += msg.time
                if msg.type == 'set_tempo':
                    changes[tick] = msg.tempo  # Conflicts already checked by decode().
                elif msg.type == 'time_signature':
                    signatures[tick] = (msg.numerator, msg.denominator)
                elif msg.type == 'marker' and msg.text.strip():
                    self.markers.append((tick, msg.text.strip()))
        self.points, self.tempo = [], []
        if 0 not in changes:
            bars.warnings.append('MIDI 起点未写速度，事件秒数暂按 120 BPM 起算，请核实')
        initial = signatures.get(0)
        if not initial or 0 not in changes:
            bars.warnings.append('MIDI 缺起点拍号或速度，未据此给音频标拍，请提供 tempo')
        previous, time, us = 0, offset, 500000
        for tick in sorted({0, *changes, *bars.ticks}):
            time += mido.tick2second(tick - previous, bars.ppq, us)
            previous, us = tick, changes.get(tick, us)
            self.points.append((tick, time, us / 1e6 / bars.ppq))
            if initial and 0 in changes:
                if tick < bars.pickup:
                    num, den = initial
                    bar, beat = 0, num + 1 - (bars.pickup - tick) * den / (4 * bars.ppq)
                else:
                    num, den = bars.meters[bisect_right(bars.ticks, tick) - 1]
                    loc = bars.location(tick)
                    bar, beat = loc['bar'], 1 + loc['tick_in_bar'] * den / (4 * bars.ppq)
                self.tempo.append(dict(time=time, bpm=6e7 / us, numerator=num, denominator=den,
                                       bar=bar, beat=beat))

    def seconds(self, tick):
        at, sec, rate = self.points[bisect_right(self.points, tick, key=lambda p: p[0]) - 1]
        return sec + (tick - at) * rate

    def tick(self, seconds):
        i = max(0, bisect_right(self.points, seconds, key=lambda p: p[1]) - 1)
        at, sec, rate = self.points[i]
        return round(at + (seconds - sec) / rate)

    def sections(self, end):
        markers = sorted(self.markers)
        if len({t for t, _ in markers}) != len(markers):
            return []
        return [dict(name=name, start=self.seconds(t), end=self.seconds(b))
                for (t, name), (b, _) in zip(markers, markers[1:] + [(end, '')]) if t < b]


def _sections(result, rows, start, end):
    if not isinstance(rows, list):
        raise ValueError('sections 须为段落数组')
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('name'), str) or not row['name'].strip():
            raise ValueError('段落需要非空名称')
        a, b = (_number(row.get(k), k) for k in ('start', 'end'))
        if a < 0 or a >= b:
            raise ValueError('段落起止秒数无效')
        if a < end and b > start:
            result['sections'].append(dict(name=row['name'], start=a, end=b,
                                           complete=start <= a and b <= end, position=position(result, a)))
    result['sections'].sort(key=lambda s: s['start'])


def _profile(notes, length):
    # notation.excerpt rows are (on, off, held_from_previous, key, velocity).
    gaps, cursor = [], 0
    melody = True
    for on, off, held, key, velocity in notes:
        if cursor < on:
            gaps.append([cursor, on])
        if on < cursor or held:
            melody = False
        cursor = max(cursor, off)
    if cursor < length:
        gaps.append([cursor, length])
    attacks = [n for n in notes if not n[2]]
    peak = max((n[4] for n in attacks), default=None)
    return dict(attacks=len(attacks), carry_in=len(notes) - len(attacks),
                onset_ticks=sorted({n[0] for n in attacks}), rest_ticks=gaps,
                peak_velocity=peak, accent_ticks=[n[0] for n in attacks if n[4] == peak],
                relative_semitones=[y[3]-x[3] for x, y in zip(notes, notes[1:])] if melody else None)


def _compare(first, second, same_grid):
    diff = notation.compare(first, second)
    change = diff['change']
    if not first or not second:
        return diff
    diff['same_attack_pattern'] = ([x[0] for x in first if not x[2]] ==
                                   [x[0] for x in second if not x[2]])
    diff['same_velocities'] = [x[4] for x in first] == [x[4] for x in second]
    if not same_grid:
        diff['caution'] = '拍号或段长不同，只比较段内按键，不判原样重复'
    if change == 'same_notes' and same_grid:
        diff['candidate'] = '原样重复（仅按键）'
    if min(len(first), len(second)) < 2 or any(
            any(n[2] for n in line) or any(x[1] > y[0] for x, y in zip(line, line[1:]))
            for line in (first, second)):
        return diff
    if change == 'transposed':
        diff['candidate'] = '整体移调，可能模进'
    a, b = first[0], second[0]
    shift, left, right = b[3]-a[3], a[1]-a[0], b[1]-b[0]
    if len(second) <= len(first) and right <= left and (
            right < left or len(second) < len(first)) and all(
                y[3]-x[3] == shift and all((x[j]-a[0])*right == (y[j]-b[0])*left for j in (0, 1))
                for x, y in zip(first, second)):
        diff.update(candidate='句首缩短', duration_ratio=right/left, retained_notes=len(second))
    elif min(len(first), len(second)) >= 3 and all(
            x[:2] == y[:2] and y[3]-x[3] == shift for x, y in zip(first[:2], second[:2])):
        x, y = first[-1], second[-1]
        if (x[3]+shift != y[3] or x[1]-x[0] < y[1]-y[0]) and 'candidate' not in diff:
            diff.update(candidate='保留句首，检查句尾收束', ending_keys=[x[3], y[3]],
                        last_lengths_ticks=[x[1]-x[0], y[1]-y[0]])
    return diff


def _arrangement(result, parts, lead, bars, clock, issues):
    if lead is not None and lead not in parts:
        raise ValueError('midi_lead 需对应已选声部')
    previous = None
    for section in result['sections']:
        lo, hi = (clock.tick(section[k]) for k in ('start', 'end'))
        section['ticks'] = [lo, hi]
        if not section['complete'] or not 0 <= lo < hi <= bars.end or issues:
            section['skipped'] = '段落不完整、MIDI 未覆盖或有配对歧义'
            previous = None
            continue
        fragments = {k: notation.excerpt(part[0], lo, hi) for k, part in parts.items()}
        section['parts'] = {k: _profile(ns, hi-lo) for k, ns in fragments.items()}
        if lead:
            replies = []
            for a, b in section['parts'][lead]['rest_ticks']:
                if not a:  # No preceding call.
                    continue
                for name, ns in fragments.items():
                    if name != lead:
                        entrance = next((n[0] for n in ns if a <= n[0] < b and not n[2]), None)
                        if entrance is not None:
                            t = clock.seconds(lo + entrance)
                            replies.append(dict(part=name, time=t, position=position(result, t),
                                                lead_gap_ticks=[a, b]))
            section['response_candidates'] = replies
        i = bisect_right(bars.ticks, lo) - 1
        grid = (hi-lo, bars.meters[i] if i >= 0 else None, bars.location(lo)['tick_in_bar'],
                [(t-lo, m) for t, m in zip(bars.ticks, bars.meters) if lo < t < hi])
        if previous:
            before, old, old_grid = previous
            result['comparisons'].append(dict(
                pair=[before['name'], section['name']], time=section['start'], position=section['position'],
                same_grid=old_grid == grid, parts={k: _compare(old[k], ns, old_grid == grid)
                                                  for k, ns in fragments.items()}))
        previous = section, fragments, grid


def analyze_score(plan, track, base, start, end):
    """Read just the selected MIDI and explicit timing/section fields. Times are absolute seconds."""
    if not 0 <= _number(start, 'start') < _number(end, 'end'):
        raise ValueError('分析范围无效')
    tempo = _tempo_map(track.get('tempo', plan.get('tempo')))
    rows = track.get('sections', plan.get('sections'))
    result = dict(tempo=tempo, tempo_source='plan' if tempo else None, warnings=[],
                  sections=[], comparisons=[], midi=None)
    if track.get('midi') is None:
        _sections(result, rows if rows is not None else [], start, end)
        return result
    if not isinstance(track['midi'], str) or not track['midi'].strip():
        raise ValueError('midi 需为文件路径')
    midi = mido.MidiFile(Path(base) / track['midi'])
    offset = _number(track.get('midi_offset', 0), 'midi_offset')
    if offset < 0:
        raise ValueError('midi_offset 应为非负原曲秒数')
    routes, labels = decode(midi)
    bars = notation.Bars(midi, track.get('pickup_ticks', 0))
    clock = _Clock(midi, bars, offset)
    end_time = clock.seconds(bars.end)
    if not tempo and clock.tempo:
        result.update(tempo=clock.tempo, tempo_source='midi', tempo_end=end_time)
    elif tempo and clock.tempo:
        # Check both maps at every boundary, without warping the MIDI to fit the supplied grid.
        other = dict(tempo=clock.tempo)
        for t in [p['time'] for p in tempo + clock.tempo] + [end_time]:
            x, y = position(result, t), position(other, t)
            if x and y and t <= end_time and (
                    x['bar'] != y['bar'] or abs(x['beat'] - y['beat']) > .001 or
                    any(x[k] != y[k] for k in ('numerator', 'denominator'))):
                bars.warnings.append('方案与 MIDI 拍位冲突，音频按方案标拍，保留原 MIDI 时差')
                break
    result['warnings'] = bars.warnings
    if rows is None and len({t for t, _ in clock.markers}) != len(clock.markers):
        bars.warnings.append('MIDI 同刻有多个标记，未据此划分段落，请手动提供 sections')
    _sections(result, clock.sections(bars.end) if rows is None else rows, start, end)
    tracks, issues = notation.read_notes(routes, bars)
    specs = track.get('midi_parts')
    parts, unused = notation.select_parts(tracks, specs) if tracks or specs else ({}, [])
    events = []
    for name, (notes, _, _, _) in parts.items():
        for n in notes:
            on, off = clock.seconds(n.start), clock.seconds(n.end)
            if on < end and off > start:
                events.append(dict(part=name, time=on, off=off, carry_in=on < start, tick=n.start,
                                   off_tick=n.end, key=n.key, velocity=n.velocity,
                                   position=position(result, on)))
    controls = [dict(track=i, route=r, tick=tick, time=clock.seconds(tick), cc=m.control, value=m.value)
                for r, rs in routes.items() for tick, _, i, m in rs
                if m.type == 'control_change' and start <= clock.seconds(tick) < end]
    result['midi'] = dict(ppq=bars.ppq, offset=offset, end=end_time, tempo=clock.tempo,
                          events=sorted(events, key=lambda e: e['tick']),
                          controls=sorted(controls, key=lambda e: e['tick']), pairing_issues=issues,
                          lanes=[dict(track=t, label=labels[t], route=r, unused=(t, r) in unused)
                                 for t, r in sorted(tracks)], parts=specs,
                          scope='MIDI 触发与松键，含跨界音。未推断音频起音、踏板延音、实际响度或和声终止。')
    if issues:
        bars.warnings.append('MIDI 配对有歧义，暂停结构归因')
    _arrangement(result, parts, track.get('midi_lead'), bars, clock, issues)
    return result
