"""Develop one melodic cell on an explicit grid. Only write a new MIDI sketch."""
import argparse
from bisect import bisect_right
from io import BytesIO
import json
import math
from pathlib import Path
import sys

import mido

sys.path.insert(0, str(Path(__file__).resolve().parent))
from performance import decode
from prefs import emit
from score import Bars, read_notes
from voicing import number, pitch_classes

MAX_TICK = 0x0fffffff


def fields(obj, allowed):
    if not isinstance(obj, dict) or set(obj) - set(allowed.split()):
        raise ValueError(f'请检查对象字段，允许 {allowed}')


def scaled(ticks, up, down):
    result, rem = divmod(ticks * up, down)
    if rem:
        raise ValueError(f'{ticks} tick 按 {up}/{down} 缩放不能精确落在整数 tick，请提高 PPQ 或调整比例')
    return result


def source_notes(item, ppq, base):
    if not isinstance(item, dict):
        raise ValueError('source 应为 notes 或 MIDI 片段对象')
    if 'notes' in item:
        fields(item, 'notes')
        rows, info = item['notes'], dict(kind='notes')
    else:
        fields(item, 'midi track route start_tick ticks skip')
        midi = mido.MidiFile(base / item['midi'])
        routes, labels = decode(midi)
        bars = Bars(midi, 0)
        tracks, issues = read_notes(routes, bars)
        lane = item['track'], item['route']
        if type(lane[0]) is not int or lane not in tracks:
            raise ValueError('找不到对应轨号与路由，请先运行 score.py')
        skip = set(map(number, item.get('skip', [])))
        if any((i['track'], i['route']) == lane and i['key'] not in skip
               and i['kind'] != 'shared_route_overlap' for i in issues):
            raise ValueError('所选轨道有音符配对疑点，请核对 score.py')
        left = number(item.get('start_tick', 0), 0, bars.end)
        right = left + number(item.get('ticks', bars.end - left), 1, bars.end - left)
        rows = []
        for n in tracks[lane]:
            if n.key in skip or n.start >= right or n.end <= left:
                continue
            if n.start < left or n.end > right:
                raise ValueError(f'截取边界切到源 tick {n.start} 的音符，请移动边界')
            rows.append([scaled(n.start - left, ppq, bars.ppq), scaled(n.end - n.start, ppq, bars.ppq),
                         n.key, n.velocity])
        info = dict(kind='midi', track=lane[0], label=labels[lane[0]], route=lane[1],
                    source_ppq=bars.ppq, source_window=[left, right], skip=sorted(skip),
                    shared_route_overlap=any(i['kind']=='shared_route_overlap' and i['route']==lane[1]
                                             and (i['track']==lane[0] or lane[0] in i['other_tracks'])
                                             for i in issues),
                    ignored_controls=sorted({m.type for tick, _, _, m in routes[lane[1]]
                                             if tick < right and m.type not in ('note_on', 'note_off')}))
    if not isinstance(rows, list) or len(rows) < 2:
        raise ValueError('动机至少需要两个音符')
    end = 0
    for start, duration, key, velocity in rows:
        if number(start, 0, MAX_TICK) < end:
            raise ValueError('输入必须按起点排序且为单旋律，先分声部或处理有意的连音重叠')
        end = start + number(duration, 1, MAX_TICK)
        number(key)
        number(velocity, 1)
    return rows, info


def transform(phrase, source):
    mode = phrase['mode']
    extras = {'statement': '', 'sequence': 'shift keep ending hold_ticks',
              'answer': 'head keep ending hold_ticks', 'fragment': 'take shift ratio ending hold_ticks'}
    if mode not in extras:
        raise ValueError('mode 需为 statement / sequence / answer / fragment')
    fields(phrase, 'at mode allow_tension ' + extras[mode])
    at = number(phrase['at'], 0, MAX_TICK)
    first, stop = phrase.get('take', [0, len(source)])
    number(first, 0, len(source)-1)
    number(stop, first+1, len(source))
    up, down = phrase.get('ratio', [1, 1])
    number(up, 1, MAX_TICK)
    number(down, 1, MAX_TICK)
    origin = source[first][0] if mode == 'fragment' else 0
    shift = number(phrase['shift'] if mode == 'sequence' else phrase.get('shift', 0), -127, 127)
    head = number(phrase.get('head', 1), 1, len(source)-1)
    keep = {number(i, first, stop-1) for i in phrase.get('keep', [])}
    if mode == 'statement':
        keep.update(range(len(source)))
    if mode == 'answer':
        keep.update(range(head))
    ending = [number(k) for k in phrase.get('ending', [])]
    if len(ending) > stop-first:
        raise ValueError('指定的句尾比片段更长')
    fixed = dict(zip(range(stop-len(ending), stop), ending))
    allow = {number(i, first, stop-1) for i in phrase.get('allow_tension', [])}
    if allow - keep - fixed.keys():
        raise ValueError('仅可为保留音或明确指定的句尾放宽和声')
    for i in range(first, stop):
        onset, length, key, velocity = source[i]
        tick = at + scaled(onset-origin, up, down)
        duration = scaled(length, up, down)
        target = key + shift
        if mode == 'answer' and i >= head:
            target = 2*source[head-1][2] - key
        if i == stop-1 and 'hold_ticks' in phrase:
            duration = number(phrase['hold_ticks'], 1, MAX_TICK)
        if i in keep and (fixed.get(i, key) != key or duration != length):
            raise ValueError(f'源音 {i} 的保留要求与句尾冲突')
        lock = 'keep' if i in keep else 'ending' if i in fixed else None
        goal = key if i in keep else fixed.get(i, target)
        yield dict(index=i, tick=tick, ticks=duration, velocity=velocity, goal=goal, lock=lock,
                   allow_tension=i in allow, timing_delta=[tick-at-onset, duration-length])


def solve(events, layers, max_step):
    """Closest feasible targets, then contour directions, then interval sizes."""
    costs, links = {}, []
    for i, (event, layer) in enumerate(zip(events, layers)):
        target = event['goal']
        if not i:
            costs = {key: (abs(target-key), 0, 0) for key in layer}
            continue
        desired = target - events[i-1]['goal']
        nxt, parent = {}, {}
        for key in layer:
            for old, (error, turns, intervals) in costs.items():
                step = key-old
                if abs(step) > max_step:
                    continue
                changed = (step > 0) != (desired > 0) or (step < 0) != (desired < 0)
                cost = error+abs(target-key), turns+changed, intervals+abs(step-desired)
                if key not in nxt or cost < nxt[key]:
                    nxt[key], parent[key] = cost, old
        if not nxt:
            raise ValueError(f"tick {event['tick']} 无法在 max_step 内接入，请检查音区、保留音和前后句")
        costs = nxt
        links.append(parent)
    path = [min(costs, key=costs.get)]
    for parent in reversed(links):
        path.append(parent[path[-1]])
    return path[::-1]


def develop(plan, base=Path('.')):
    fields(plan, 'ppq quarter_bpm meter pickup_ticks accents range max_step scale chords source phrases')
    ppq = number(plan['ppq'], 1, 32767)
    bpm = plan['quarter_bpm']
    if type(bpm) not in (int, float) or not math.isfinite(bpm) or bpm <= 0:
        raise ValueError('quarter_bpm 需为有限正数')
    number(mido.bpm2tempo(bpm), 1, 0xffffff)
    num, den = plan['meter']
    number(num, 1, 255)
    if number(den, 1, 128) & (den-1):
        raise ValueError('拍号分母需为 2 的幂')
    bar = scaled(ppq*4, num, den)
    pickup = number(plan.get('pickup_ticks', 0), 0, bar-1)
    accents = {number(t, 0, bar-1) for t in plan.get('accents', [0])}
    lo, hi = plan['range']
    number(hi, number(lo))
    limit = number(plan.get('max_step', 127))
    scale = pitch_classes(plan['scale'])
    if not scale or not plan['chords'] or not plan['phrases']:
        raise ValueError('需要非空 scale、chords 与 phrases')
    starts, chords, end = [], [], 0
    for row in plan['chords']:
        fields(row, 'ticks pcs')
        pcs = pitch_classes(row['pcs'])
        if not pcs:
            raise ValueError('每段和声都要明确 pcs')
        starts.append(end)
        chords.append(pcs)
        end = number(end + number(row['ticks'], 1, MAX_TICK), 1, MAX_TICK)
    source, info = source_notes(plan['source'], ppq, base)
    phrases, events, layers, previous = [], [], [], 0
    for index, phrase in enumerate(plan['phrases'], 1):
        notes = list(transform(phrase, source))
        if phrases and phrase['at'] < phrases[-1]['at']:
            raise ValueError('请按目标 tick 顺序列出各句')
        for n in notes:
            tick = n['tick']
            if tick < previous or tick + n['ticks'] > end:
                raise ValueError(f'第 {index} 句 tick {tick} 与前音重叠或超过和声末尾')
            previous = tick+n['ticks']
            c = bisect_right(starts, tick)-1
            bar_no, offset = divmod(tick-pickup, bar)
            accent = tick >= pickup and offset in accents
            protected = accent or tick == starts[c]
            pool = chords[c] if protected else scale | chords[c]
            choices = [k for k in range(lo, hi+1)
                       if (not n['lock'] or k == n['goal']) and (k % 12 in pool or n['allow_tension'])]
            if not choices:
                raise ValueError(f"第 {index} 句源音 {n['index']}，tick {tick} 无解，核对音区、和声、重音或保留音")
            n.update(bar=bar_no+1, tick_in_bar=offset if tick >= pickup else tick,
                     accent=accent, chord=c+1, chord_start=tick == starts[c])
            layers.append(choices)
            events.append(n)
        phrases.append(dict(at=phrase['at'], mode=phrase['mode'], notes=notes))
    keys = solve(events, layers, limit)
    review = []
    for n, key in zip(events, keys):
        n.update(key=key, delta_semitones=key-source[n['index']][2])
        i, stop = n['chord']-1, n['tick']+n['ticks']
        while i < len(starts) and starts[i] < stop:
            if key % 12 not in chords[i]:
                review.append(dict(tick=max(n['tick'], starts[i]), key=key, chord=i+1,
                                   reason='held_across_change' if starts[i] > n['tick'] else 'nonchord_attack'))
            i += 1
    for i, phrase in enumerate(phrases):
        notes = phrase['notes']
        phrase['adjusted_indices'] = [n['index'] for n in notes if n['key'] != n['goal']]
        until = phrases[i+1]['notes'][0]['tick'] if i+1 < len(phrases) else end
        phrase['rest_after_ticks'] = until - notes[-1]['tick'] - notes[-1]['ticks']
    return dict(ppq=ppq, quarter_bpm=bpm, meter=[num, den], pickup_ticks=pickup, end_tick=end,
                source=info, source_notes=source, phrases=phrases, review=review,
                pitch_range=[min(keys), max(keys)], max_actual_step=max(
                    (abs(a-b) for a,b in zip(keys, keys[1:])), default=0),
                scope='单旋律、固定目标速度拍号。按音高、时值和力度编写，忽略原控制、弯音、歌词和速度图。'
                      'review 供复听和声外音及跨和弦延留。未判断调性功能、音色与听感。')


def write_sketch(result, path):
    midi = mido.MidiFile(type=1, ticks_per_beat=result['ppq'])
    grid, line = midi.add_track('Grid'), midi.add_track('Motif')
    num, den = result['meter']
    tempo = mido.bpm2tempo(result['quarter_bpm'])
    grid.append(mido.MetaMessage('time_signature', numerator=num, denominator=den))
    grid.append(mido.MetaMessage('set_tempo', tempo=tempo))
    last = marker = 0
    expected = []
    for i, phrase in enumerate(result['phrases'], 1):
        grid.append(mido.MetaMessage('marker', text=f"{i} {phrase['mode']}", time=phrase['at']-marker))
        marker = phrase['at']
        for n in phrase['notes']:
            line.append(mido.Message('note_on', note=n['key'], velocity=n['velocity'], time=n['tick']-last))
            line.append(mido.Message('note_off', note=n['key'], velocity=0, time=n['ticks']))
            last = n['tick']+n['ticks']
            expected.append((n['tick'], last, n['key'], n['velocity']))
    for track, tick in [(grid, marker), (line, last)]:
        track.append(mido.MetaMessage('end_of_track', time=result['end_tick']-tick))
    stream = BytesIO()
    midi.save(file=stream)
    with path.open('xb') as f:
        f.write(stream.getvalue())
    check = mido.MidiFile(path)
    bars = Bars(check, result['pickup_ticks'])
    tracks, issues = read_notes(decode(check)[0], bars)
    actual = [(n.start, n.end, n.key, n.velocity) for n in tracks.get((1,'0:1'), [])]
    if (issues or actual != expected or len(tracks) != 1 or bars.ppq != result['ppq']
            or bars.end != result['end_tick'] or bars.meters != [(num, den)] or bars.warnings
            or [m.tempo for t in check.tracks for m in t if m.type == 'set_tempo'] != [tempo]):
        raise ValueError('草稿读回不符，请保留原件并检查输出文件')
    return dict(file=str(path), track=1, route='0:1', verified_notes=len(actual), end_tick=bars.end,
                verified='PPQ、拍号、固定速度值、末尾、起止 tick、键号及起音力度')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('--midi', type=Path, help='另存新 MIDI 文件并读回，拒绝覆盖')
    args = parser.parse_args()
    try:
        data = develop(json.loads(args.plan.read_text(encoding='utf-8-sig')), args.plan.parent)
        if args.midi:
            data['readback'] = write_sketch(data, args.midi)
        emit(data)
    except (OSError, EOFError, ValueError, TypeError, OverflowError, KeyError, IndexError, AttributeError) as err:
        emit(dict(error=str(err)))
        sys.exit(1)
