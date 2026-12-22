"""Find contrasting inner lines under explicit musical constraints. No DAW access."""
import argparse
from itertools import product
import json
import math
from pathlib import Path
import sys

import mido

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prefs import emit


def number(value, lo=0, hi=127):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f'需要 {lo}–{hi} 的整数，收到 {value!r}')
    return value


def pitch_classes(values):
    if not isinstance(values, list):
        raise ValueError('音级集合应为数组，C=0，B=11')
    return {number(v, 0, 11) for v in values}


def candidates(row, ranges):
    if set(row) - {'bass', 'melody', 'pcs', 'required', 'ticks'}:
        raise ValueError('和声行含未知字段')
    bottom, top = number(row['bass']), number(row['melody'])
    number(row['ticks'], 1, 0x0fffffff)
    pcs = pitch_classes(row['pcs'])
    required = pitch_classes(row.get('required', row['pcs']))
    if not pcs or not required <= pcs:
        raise ValueError('pcs 不能为空，required 须包含在 pcs 中')
    choices = [[n for n in range(lo, hi + 1) if bottom < n < top and n % 12 in pcs]
               for lo, hi in ranges]
    if math.prod(map(len, choices)) > 100000:
        raise ValueError('组合过多，请按实际乐器缩窄候选音区')
    for inner in product(*choices):
        if any(a >= b for a, b in zip(inner, inner[1:])):
            continue
        if required <= {n % 12 for n in (bottom, *inner, top)}:
            yield inner


def solve(layers, limit, open_first):
    """Exact layered shortest path. Costs are lexicographic, with no quality weights."""
    def node(notes):
        span = notes[-1] - notes[0]
        return (-span, 0) if open_first else (0, span)

    costs = {notes: node(notes) for notes in layers[0]}
    parents = []
    for index, layer in enumerate(layers[1:], 2):
        new_costs, previous = {}, {}
        if len(costs) * len(layer) > 1500000:
            raise ValueError(f'第 {index} 组转接组合过多，请缩窄音区')
        for notes in layer:
            x, y = node(notes)
            for last, (a, b) in costs.items():
                steps = [abs(p - q) for p, q in zip(last, notes)]
                if max(steps) > limit:
                    continue
                travel = sum(steps)
                cost = (a + x, b + travel) if open_first else (a + travel, b + y)
                if notes not in new_costs or cost < new_costs[notes]:
                    new_costs[notes], previous[notes] = cost, last
        if not new_costs:
            raise ValueError(f'第 {index} 组无法在 max_step 内接入，请检查前后音区和允许跳进')
        costs = new_costs
        parents.append(previous)
    path = [min(costs, key=costs.get)]
    for links in reversed(parents):
        path.append(links[path[-1]])
    return path[::-1]


def arrange(plan):
    if not isinstance(plan, dict) or set(plan) - {'voices', 'chords', 'ppq', 'quarter_bpm', 'meter', 'max_step'}:
        raise ValueError('期望 voices、chords、ppq、quarter_bpm、meter，可带 max_step')
    ppq = number(plan['ppq'], 1, 32767)
    bpm = plan['quarter_bpm']
    if type(bpm) not in (int, float) or not math.isfinite(bpm) or bpm <= 0:
        raise ValueError('quarter_bpm 需为正数')
    number(mido.bpm2tempo(bpm), 1, 0xffffff)
    numerator, denominator = plan['meter']
    number(numerator, 1, 255)
    if number(denominator, 1, 128) & (denominator - 1):
        raise ValueError('拍号分母必须为 2 的幂')
    if ppq * 4 * numerator % denominator:
        raise ValueError('当前 PPQ 不能用整数 tick 表示小节长度')
    voices, chords = plan['voices'], plan['chords']
    if not isinstance(voices, dict) or not 1 <= len(voices) <= 4 or not isinstance(chords, list) or not chords:
        raise ValueError('按从低到高列出 1–4 个内声部，并提供至少一组和声')
    ranges = []
    for name, (lo, hi) in voices.items():
        if not name.strip() or name in ('Bass', 'Melody') or number(lo) > number(hi):
            raise ValueError('检查内声部名和音区，Bass、Melody 为保留名')
        ranges.append((lo, hi))
    limit = number(plan.get('max_step', 127))
    layers = []
    for i, chord in enumerate(chords, 1):
        layer = list(candidates(chord, ranges))
        if not layer:
            raise ValueError(f'第 {i} 组无解，请核对外声、音区、必需音与声部数量')
        layers.append(layer)
    options = {}
    for kind in ('smooth', 'open'):
        path = solve(layers, limit, kind == 'open')
        steps = [[b-a for a, b in zip(prev, curr)] for prev, curr in zip(path, path[1:])]
        travel = [abs(d) for step in steps for d in step]
        options[kind] = dict(notes=[[c['bass'], *inner, c['melody']] for c, inner in zip(chords, path)],
                             steps=steps, movement=sum(travel), max_step=max(travel, default=0),
                             unchanged_positions=travel.count(0), span_sum=sum(n[-1]-n[0] for n in path))
    outside = [dict(row=i, part=part, note=c[part]) for i,c in enumerate(chords,1)
               for part in ('bass','melody') if c[part] % 12 not in c['pcs']]
    return dict(parts=['Bass', *voices, 'Melody'], ppq=ppq, quarter_bpm=bpm, meter=plan['meter'],
                ticks=[c['ticks'] for c in chords], options=options, outer_nonchord=outside,
                distinct=options['smooth'] != options['open'],
                scope='仅内声计算半音位移和跨度。smooth 先最小化总位移再收拢，open 先最大化总跨度再减少位移。'
                      '固定外声，按所给音区与必需音搜索，不判断和声功能、风格、乐器可奏性或优劣。')


def sketch(result, kind, path, piano=False):
    midi = mido.MidiFile(type=1, ticks_per_beat=result['ppq'], charset='utf-8')
    grid = midi.add_track('Grid')
    num, den = result['meter']
    grid.append(mido.MetaMessage('time_signature', numerator=num, denominator=den))
    grid.append(mido.MetaMessage('set_tempo', tempo=mido.bpm2tempo(result['quarter_bpm'])))
    parts = result['parts']
    tracks = [midi.add_track('Piano')] if piano else [midi.add_track(name) for name in parts]
    for row, duration in zip(result['options'][kind]['notes'], result['ticks']):
        for ch, track in enumerate(tracks):
            keys = row if piano else [row[ch]]
            for key in keys:
                track.append(mido.Message('note_on', channel=ch, note=key, velocity=72))
            for i, key in enumerate(keys):
                track.append(mido.Message('note_off', channel=ch, note=key, velocity=0, time=duration if i == 0 else 0))
    with path.open('xb') as file:
        midi.save(file=file)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('plan', type=Path)
    p.add_argument('--midi', type=Path, help='可选，另存恒速柱式和声草稿，拒绝覆盖')
    p.add_argument('--choice', choices=['smooth', 'open'], default='smooth')
    p.add_argument('--piano', action='store_true', help='把草稿合到单通道，供同一钢琴补丁比较')
    args = p.parse_args()
    try:
        data = arrange(json.loads(args.plan.read_text(encoding='utf-8-sig')))
        if args.piano and not args.midi:
            raise ValueError('--piano 需要 --midi 路径')
        if args.midi:
            sketch(data, args.choice, args.midi, args.piano)
            data['sketch'] = dict(file=str(args.midi), choice=args.choice, piano=args.piano)
        emit(data)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError) as err:
        emit(dict(error=str(err)))
        sys.exit(1)
