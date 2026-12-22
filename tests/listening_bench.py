"""Offline controlled listening experiment. Run from the project root with python -IB.

    tests/listening_bench.py generate holdout --seed N --out NEW_DIR
    tests/listening_bench.py measure NEW_DIR/public --out NEW_REPORTS [--mix-only]
    tests/listening_bench.py score NEW_DIR/private/key.json one.json two.json --out NEW.json

Use a new seed after any tuning. Only give listeners the audio and questions,
not this file, the plan, generator arguments or private key. Lock each listening
stage before accessing the next. Measurement never loads the private key.

Question format for all stages: B compared with A. Choose "same", "?" for
abstention, "gain+"/"gain-" for global gain only, or space-separated changes
from snare+ (later), hat+ (more alternating contrast), bass+ (longer),
and their negative counterparts. Optional onset pairs are milliseconds.
Answers are JSON objects keyed by two-digit question number, e.g.
{"01":"?", "02":{"labels":"snare+ bass-", "snare_ms":[[410,440]]},
 "_heard":["01","02"], "_prior":"mix only"}. Unanswered items count.
Play audio/single/NN-mix.wav first, then NN-snare.wav and NN-hat-bass.wav
for stems. See audio/schedule.json for timing. The full stems quartet files
are long. Use single files on tools that truncate or omit extended audio.
"""
import argparse
import json
import math
import statistics
import sys
from pathlib import Path

import numpy as np
from scipy import signal
from scipy.io import wavfile
from scipy.optimize import linear_sum_assignment


SR = 24000
STEMS = ('snare', 'hat', 'bass')
CHANGES = ('gain', *STEMS)
CLASSES = ('same', *CHANGES, 'combo')
CHOICES = {r + s for r in CHANGES for s in '+-'}


def write_json(path, data):
    with path.open('x', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False, allow_nan=False)


def read_json(path):
    def unique(rows):
        if len(dict(rows)) != len(rows):
            raise ValueError('duplicate JSON keys')
        return dict(rows)
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def cases(rng):
    """Stratify direction, then blind the positions. Magnitudes are not answers."""
    magnitudes = dict(gain=[0.45, 1.5, 3.5, 5.0], snare=[7, 17, 31, 45],
                      hat=[1.3, 3.5, 6.5, 9.5], bass=[0.06, 0.13, 0.24, 0.36])
    combos = [('snare', 'hat'), ('hat', 'bass'), ('snare', 'bass'), STEMS]
    rows = []
    for category in CLASSES:
        flips = rng.permutation([True, True, False, False])
        for i, flip in enumerate(flips):
            if category == 'same':
                roles = ()
            elif category == 'combo':
                roles = combos[i]
            else:
                roles = (category,)
            deltas = {r: magnitudes[r][i] if category != 'combo'
                      else float(rng.choice(magnitudes[r][1:])) * rng.choice([-1., 1.])
                      for r in roles}
            rows.append((category, {r: -v if flip else v for r, v in deltas.items()}))
    rng.shuffle(rows)
    return rows


def times(seconds):
    return np.arange(round(seconds * SR)) / SR


def place(track, when, source):
    i = round(when * SR)
    window = track[i:i+len(source)]
    window += source[:len(window)]
    return i * 1000 / SR


def noise(rng, t, lo, hi):
    sos = signal.butter(3, (lo, hi), btype='bandpass', fs=SR, output='sos')
    x = signal.sosfilt(sos, rng.normal(size=len(t)))
    return np.clip(x / np.std(x), -3.8, 3.8)


def render(rng, split, delta):
    """Vary the score and instruments across trials, reuse performances within each pair."""
    beats = int(rng.integers(4, 8))
    beat = float(rng.uniform(max(.37, 2.45/beats), min(.72, 3.16/beats)))
    n = round((beats * beat + .19) * SR)
    other = np.zeros(n)
    start = float(rng.uniform(.058, .104))
    parts = {name: np.zeros((2, n)) for name in STEMS}
    fundamental = float(rng.uniform(40, 66))
    t = times(.32)
    kick = np.sin(2*np.pi * (rng.uniform(41, 62)*t + 3.4*(1-np.exp(-t/.025))))
    kick *= rng.uniform(.29, .43) * np.exp(-t / rng.uniform(.045, .087))
    for b in range(0, beats, 2):
        place(other, start + b*beat, kick * rng.uniform(.8, 1))
    if rng.random() < .6:
        place(other, start + 1.5*beat, kick * .7)

    # Disjoint opening bass contours for development and held-out material.
    steps = [int(rng.choice([-5, -3, 2, 3, 5, 7, 10])) for _ in range(beats)]
    steps[:2] = [0, int(rng.choice([3, 5, 7] if split == 'dev' else [-3, -5]))]
    partials = rng.uniform([.13, .03, .01], [.48, .24, .11])
    base_gate = rng.uniform(.59, .72)
    release = rng.uniform(.014, .039)
    for i, step in enumerate(steps):
        onset = start + beat*i + rng.uniform(-.008, .008)
        t = times(.99*beat)
        phase = 2*np.pi * fundamental * 2**(step/12) * t
        tone = sum(a * np.sin(k*phase) for k, a in enumerate([1, *partials], 1))
        tone *= rng.uniform(.146, .205) * (1-np.exp(-t/.006)) * np.exp(-.55*t)
        for j in [0, 1]:
            gate = beat * (base_gate + (j-.5)*delta.get('bass', 0))
            env = np.exp(-np.maximum(t-gate, 0)/release) * np.minimum(1, (t[-1]-t)/.012)
            place(parts['bass'][j], onset, tone*env)
        if rng.random() < .8:
            chord = np.sin(4*phase) + .35*np.sin(6*phase)
            chord *= .049 * (1-np.exp(-t/.012)) * np.exp(-t/.125)
            place(other, onset + rng.choice([0., .25, .5])*beat, chord)

    snare_times = []
    center = rng.uniform(145, 244)
    lo, hi = rng.uniform(410, 1200), rng.uniform(4900, 8300)
    decay = rng.uniform(.034, .077)
    for i in range(1, beats, 2):
        t = times(.29)
        hit = (.107*noise(rng, t, lo, hi) + .182*np.sin(2*np.pi*center*t))
        hit *= rng.uniform(.85, 1.09) * np.exp(-t/decay)
        onset = start + beat*i + rng.uniform(-.011, .011)
        snare_times.append([place(parts['snare'][j], onset+(j-.5)*delta.get('snare', 0)/1000, hit)
                            for j in [0, 1]])

    lo, hi = rng.uniform(4200, 7100), rng.uniform(9500, 11400)
    decay = rng.uniform(.015, .041)
    contrast = max(abs(delta.get('hat', 0))/2+.9, rng.uniform(2, 6))
    swing = rng.uniform(-.01, .075)
    for i in range(beats*2):
        t = times(.16)
        hit = rng.uniform(.052, .061) * noise(rng, t, lo, hi) * np.exp(-t/decay)
        onset = start + beat*(i*.5 + swing*(i%2)) + rng.uniform(-.005, .005)
        for j in [0, 1]:
            db = (.5-i%2) * (contrast + (j-.5)*delta.get('hat', 0))
            place(parts['hat'][j], onset, hit*10**(db/20))

    parts['mix'] = other + sum(parts.values())
    gain = 10**(np.array([[-.5], [.5]]) * delta.get('gain', 0)/20)
    scale = .84 / max(np.max(np.abs(x*gain)) for x in parts.values())
    pcm = {k: np.rint(v * gain * scale * 32767).astype('<i2') for k, v in parts.items()}
    return pcm, 60 / beat, snare_times, round(start*SR)/SR


def concatenate(clips, pause):
    gap = np.zeros(round(pause*SR), dtype='<i2')
    return np.concatenate([v for x in clips for v in (x, gap)][:-1])


def generate(out, split, seed):
    out.mkdir(parents=True, exist_ok=False)
    rng = np.random.default_rng(seed)
    audio = out / 'audio'
    audio.mkdir()
    single = audio / 'single'
    single.mkdir()
    (out / 'private').mkdir()
    key = dict(seed=seed, split=split, trials={})
    schedule = {'format': '24 kHz mono PCM16', 'ab_gap_s': .35, 'role_gap_s': .55,
                'pair_gap_s': .85, 'roles': STEMS, 'groups': {}}
    group = {'mix': [], 'stems': []}
    for i, (category, delta) in enumerate(cases(rng), 1):
        uid, block = f'{i:02}', f'{(i-1)//4+1:02}'
        target = out / 'public' / uid
        target.mkdir(parents=True)
        rng_seed = int(rng.integers(1, 2**63-1))
        parts, bpm, snare, first = render(np.random.default_rng(rng_seed), split, delta)
        key['trials'][uid] = dict(category=category, seed=rng_seed, deltas=delta, snare_ms=snare)
        plan = dict(tempo=[dict(time=first, bpm=bpm, bar=1, beat=1, numerator=4, denominator=4)])
        for j, side in enumerate('ab'):
            for role, pair in parts.items():
                wavfile.write(target / f'{side}-{role}.wav', SR, pair[j])
            plan[side] = dict(mix=f'{side}-mix.wav', stems={r: f'{side}-{r}.wav' for r in STEMS})
        write_json(target / 'plan.json', plan)
        schedule['groups'].setdefault(block, {})[uid] = len(parts['mix'][0]) / SR
        clips = {name: concatenate(pair, .35) for name, pair in parts.items()}
        clips['hat-bass'] = concatenate([clips['hat'], clips['bass']], .55)
        clips['stems'] = concatenate([clips[r] for r in STEMS], .55)
        for name, clip in clips.items():
            if clip.nbytes + 44 < 950000:
                wavfile.write(single / f'{uid}-{name}.wav', SR, clip)
        group['mix'].append(clips['mix'])
        group['stems'].append(clips['stems'])
        if i % 4 == 0:
            for name, clips in group.items():
                wavfile.write(audio / f'{name}-{block}.wav', SR, concatenate(clips, .85))
                clips.clear()
    write_json(audio / 'schedule.json', schedule)
    write_json(out / 'private' / 'key.json', key)


def automatic(predictions):
    result = []
    snare = []
    for change in predictions:
        role, value = change['role'], change['value']
        if role not in CHANGES or not math.isfinite(value):
            raise ValueError('unexpected prediction')
        if not value:
            continue
        result.append(role + ('+' if value > 0 else '-'))
        if role == 'snare':
            snare.extend([[1000 * e['a'], 1000 * e['b']] for e in change.get('events', [])])
    return dict(labels=' '.join(result) or 'same', snare_ms=snare)


def measure(public, out, mix_only=False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills' / 'daw-audition' / 'scripts'))
    import listen
    out.mkdir(parents=True, exist_ok=False)
    answers = dict(_heard=[], _prior='automatic mix only' if mix_only else 'automatic mix and stems')
    for i in range(1, 25):
        uid = f'{i:02}'
        path = (public / uid / 'plan.json').resolve(strict=True)
        if mix_only:
            plan = read_json(path)
            for side in 'ab':
                plan[side] = {'mix': str(path.parent / plan[side]['mix'])}
            path = out / f'{uid}-plan.json'
            write_json(path, plan)
        report = listen.analyze(path)
        write_json(out / f'{uid}-report.json', report)
        answers[uid] = automatic(report['predictions'])
    write_json(out / 'answers.json', answers)


def parse(answer):
    if isinstance(answer, str):
        answer = dict(labels=answer)
    words = answer['labels'].split()
    roles = [w[:-1] for w in words]
    if (words not in [['same'], ['?']] and
            (not words or not set(words) <= CHOICES or len(set(roles)) != len(roles)
             or ('gain' in roles and len(words) > 1))):
        raise ValueError(f'invalid or conflicting answer {words}')
    events = answer.get('snare_ms', [])
    for pair in events:
        if len(pair) != 2 or not all(math.isfinite(x) and x >= 0 for x in pair):
            raise ValueError('expected [A,B] in milliseconds')
    return set(words), events


def matched_errors(reference, estimate):
    if not reference or not estimate:
        return [], []
    errors = np.asarray(reference)[:, None, :] - np.asarray(estimate)[None, :, :]
    eligible = (np.abs(errors) <= 80).all(axis=2)
    costs = np.where(eligible, np.abs(errors).sum(axis=2), 161 * (len(reference)+1))
    rows, cols = linear_sum_assignment(costs)
    errors = errors[rows, cols][eligible[rows, cols]]
    return np.abs(errors).ravel().tolist(), np.abs(errors[:, 1]-errors[:, 0]).tolist()


def assess(row, answer):
    expected = {r + ('+' if v > 0 else '-') for r, v in row['deltas'].items()} or {'same'}
    chosen, times_ms = parse(answer)
    actual = set(row['deltas'])
    called = {w[:-1] for w in chosen & CHOICES}
    right = {w[:-1] for w in expected & chosen & CHOICES}
    events = row['snare_ms'] if 'snare' in actual else []
    onset, shift = matched_errors(events, times_ms if 'snare' in right else [])
    return dict(category=row['category'], correct=chosen == expected,
                expected=sorted(expected), chosen=sorted(chosen),
                missed=bool(actual - called), wrong_direction=bool((actual & called) - right),
                false_alarm=bool(called - actual), abstained=chosen == {'?'},
                snare_total=len(events), snare_matched=len(shift),
                onset_errors_ms=onset, shift_errors_ms=shift)


def summarize(rows):
    def median(name):
        values = [x for row in rows for x in row[name]]
        return statistics.median(values) if values else None
    totals = {key: sum(r[key] for r in rows) for key in
              ('correct', 'missed', 'wrong_direction', 'false_alarm',
               'abstained', 'snare_total', 'snare_matched')}
    return dict(n=len(rows), **totals, onset_median_abs_ms=median('onset_errors_ms'),
                shift_median_abs_ms=median('shift_errors_ms'))


def score(key, answers):
    trials = key['trials']
    unknown = set(answers) - set(trials)
    heard = answers.get('_heard', [])
    if any(not k.startswith('_') for k in unknown) or not isinstance(heard, list) or set(heard)-set(trials):
        raise ValueError('unexpected question identifiers')
    details = {q: assess(trial, answers.get(q, '?')) for q, trial in trials.items()}
    by_class = {c: summarize([d for d in details.values() if d['category'] == c]) for c in CLASSES}
    return dict(n_heard=len(set(heard)), prior=answers.get('_prior'),
                total=summarize(list(details.values())), by_class=by_class, details=details)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    gen = sub.add_parser('generate')
    gen.add_argument('split', choices=('dev', 'holdout'))
    gen.add_argument('--seed', type=int, required=True)
    meas = sub.add_parser('measure')
    meas.add_argument('public', type=Path)
    meas.add_argument('--mix-only', action='store_true')
    evaluate = sub.add_parser('score')
    evaluate.add_argument('key', type=Path)
    evaluate.add_argument('answers', type=Path, nargs='+')
    for p in [gen, meas, evaluate]:
        p.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'generate':
        generate(args.out, args.split, args.seed)
    elif args.command == 'measure':
        measure(args.public, args.out, args.mix_only)
    else:
        key = read_json(args.key)
        if len({p.resolve() for p in args.answers}) != len(args.answers):
            raise ValueError('supply each stage once')
        reports = {str(p): score(key, read_json(p)) for p in args.answers}
        write_json(args.out, reports)
        print(json.dumps({k: v['total'] for k,v in reports.items()}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
