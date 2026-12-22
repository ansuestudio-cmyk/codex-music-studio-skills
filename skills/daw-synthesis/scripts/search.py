"""Bounded, deterministic proposals for a costly, possibly discontinuous synth."""
import math
import random


def unit(value):
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError('VST 归一化参数需为 0–1 的有限数')
    return float(value)


def validate(knobs, initial):
    if not isinstance(knobs, dict) or not 1 <= len(knobs) <= 12:
        raise ValueError('每轮指定 1–12 个有效参数')
    if not isinstance(initial, dict) or set(initial)-set(knobs):
        raise ValueError('initial 只能设置本轮搜索的参数')
    result = {}
    for key, limits in knobs.items():
        if not isinstance(limits, list) or len(limits) != 2:
            raise ValueError(f'{key} 需要 [下限, 上限]')
        lo, hi = map(unit, limits)
        if lo >= hi or not lo <= unit(initial.get(key, lo)) <= hi:
            raise ValueError(f'{key} 范围或起点无效')
        result[key] = lo, hi
    return result


def minimize(measure, knobs, initial, budget, seed=42):
    """Mix Latin hypercube coverage, coordinate sweeps and coupled perturbations."""
    bounds = validate(knobs, initial)
    if type(budget) is not int or not 4 <= budget <= 512 or type(seed) is not int:
        raise ValueError('budget 为 4–512 的整数，seed 为整数')
    rng = random.Random(seed)
    sizes = [hi-lo for lo,hi in bounds.values()]
    start = [(initial.get(k, (lo+hi)/2)-lo)/(hi-lo) for k,(lo,hi) in bounds.items()]
    history, seen = [], set()
    best, minimum = start, math.inf

    def attempt(vector):
        nonlocal best, minimum
        vector = [max(0., min(1., v)) for v in vector]
        # Reconstruct endpoints exactly even when lo + (hi - lo) rounds past hi.
        values = {key: hi if v == 1. else min(hi, lo + v*scale)
                  for v, (key, (lo,hi)), scale in zip(vector,bounds.items(),sizes)}
        fingerprint = tuple(round(x, 8) for x in values.values())
        if len(history) >= budget or fingerprint in seen:
            return
        seen.add(fingerprint)
        loss = measure(values)
        valid = loss is not None and math.isfinite(loss) and loss >= 0
        history.append(dict(settings=values, distance=loss if valid else None))
        if valid and loss < minimum:
            minimum, best = loss, vector

    attempt(start)
    count = max(2, budget//4)
    columns = []
    for _ in bounds:
        column = [(i+rng.random())/count for i in range(count)]
        rng.shuffle(column)
        columns.append(column)
    for point in zip(*columns):
        attempt(point)
    if not math.isfinite(minimum):
        raise ValueError('初始搜索均未得到有效声音，先检查发声路径、音域、包络和调制')
    step = .27
    while len(history) < budget and step > 1.e-6:
        order = list(range(len(best)))
        rng.shuffle(order)
        before = best
        for i in order:
            center = best
            for direction in (-1, 1):
                v = center.copy()
                v[i] += step * direction
                attempt(v)
        attempt([2*a-b for a,b in zip(best,before)])
        for _ in range(max(2,len(best)//2)):
            attempt([v+rng.uniform(-step,step) for v in best])
        step *= .67
    return min((r for r in history if r['distance'] is not None),key=lambda r:r['distance']), history
