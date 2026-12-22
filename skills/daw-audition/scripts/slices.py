"""Check isolated, marked notes or drum hits before learning or reusing them.

--at is the note-on in the source, not the start of an already cropped file.
Keep the original recording and level. Never filter a suspect sound into a pass.
"""
import argparse
import bisect
import json
import math
from pathlib import Path
import sys

import numpy as np
from scipy.io import wavfile


def _db(ratio):
    return round(20 * math.log10(max(1e-8, float(ratio))), 2)


def _hit_tail(x, env, step, sr, report):
    """Flag a steady bed after a hit dies away, including gated bleed.

    Average power over 40 ms so the cycles of a kick do not count as
    fluctuations. A long, loud body or a steadily decaying noisy cymbal is
    not evidence by itself. Require a persistent narrow peak or a longer
    flat bed. Never penalize a hit just for containing broadband energy.
    """
    if len(env) < 9*8:  # Four early blocks plus five test blocks.
        return
    level = np.sqrt(np.mean(env[:len(env)//8*8].reshape(-1, 8)**2, axis=1))
    # Compare to the early body, not just the 5 ms attack. Very short
    # hits may have already died away in the second 40 ms block.
    early = max(level[2:4].max(initial=0.), .6*level[1])
    minimum = .02*env.max()
    for i in range(4, len(level)-4):
        tail = level[i:i+5]
        if tail.min() <= minimum or tail.max() >= min(.5*early, 1.2*tail.min()):
            continue
        # Compare the same narrow band in two disjoint 80 ms windows.
        # A kick can still be fading under a stable, unrelated tone.
        start, n = i*8*step, 16*step
        frames = np.stack([x[j:j+n] for j in (start, start+24*step)])
        power = (abs(np.fft.rfft(frames*np.hanning(n)[None,:,None], axis=1))**2).sum(axis=2)
        k = int(np.argmax(power.min(axis=0)))
        peak = power[:,k]
        flat = level[i:i+10]
        if k and peak.min() > .1*power.sum(axis=1).max() and peak.max() < 1.12*peak.min():
            report['steady_tail_hz'] = round(k*sr/n, 1)
        elif len(flat) < 10 or flat.max() > 1.1*flat.min():
            continue
        report.update(steady_tail_ms=round(start*1000/sr, 1),
                      steady_tail_db=_db(np.median(tail)/env.max()))
        report['issues'].append('击打衰减后仍有持续且平稳的尾声，核对串音、底噪或刻意的延音')
        break


def _bright_attack(x, env, step, sr, report):
    """Check a late bright attack that may be masked in the full-band envelope."""
    if 'second_attack_ms' in report or len(env) < 14:
        return
    # Keep the difference interval near one sample at 44.1/48 kHz.
    # Work in each channel to preserve hits with opposite stereo polarity.
    lag = max(1, round(sr / 48000))
    hi = x[2*lag:] - 2*x[lag:-lag] + x[:-2*lag]
    blocks = hi[:len(hi)//step*step].reshape(-1, step, x.shape[1])
    level = np.sqrt(np.mean(blocks**2, axis=(1, 2)))
    # 15 ms of decay before 10 ms of new energy. Leave the initial
    # 45 ms of the hit alone, including the multiple clicks of a clap.
    before = np.maximum.reduce([level[:-4], level[1:-3], level[2:-2]])
    after = np.sqrt(.5*(level[3:-1]**2 + level[4:]**2))
    first = int(np.argmax(env[:14]))
    valid = (np.arange(len(after))+3 >= first+9) & (after > max(.055*env.max(), .063*level.max()))
    rise = np.where(valid, after / np.maximum(before, 1.e-12), 0.)
    j = int(np.argmax(rise))
    if rise[j] < 1.6:
        return
    attack = j + 3 + int(level[j+4] > level[j+3])
    report.update(bright_attack_ms=round(1000*attack*step/sr, 1),
                  bright_rise_db=_db(rise[j]))
    # A rise alone cannot distinguish a clap, flam or purposeful accent.
    if rise[j] >= 2 and min(level[j+3:j+5]) > 1.35*before[j]:
        report['issues'].append('衰减中高频再次明显起音，核对邻近踩镲、叠击或刻意的双击')
    else:
        report['warnings'].append('高频在音头后再次增强，换同类击打对照')


def _stable_peaks(active, step, sr, size):
    """Track weak peaks for at least 125 ms within one analysis bandwidth."""
    needed = max(3, 1+math.ceil(.125*sr/step))
    stable, track = [], []
    for i,r,f,_,_ in active:
        if r < .04:
            continue
        if track and (i != track[-1][0]+step or abs(f-track[0][2]) > sr/size):
            track.clear()
        track.append((i,r,f))
        if len(track) == needed:
            stable.extend(track)
        elif len(track) > needed:
            stable.append(track[-1])
    return stable


def _tonal_check(x, sr, key, report):
    """Look for *repeated resolved peaks* outside the played note's harmonics.

    Use the known note, not a common subharmonic inferred from two sources.
    Work on channel power to preserve hard-panned bleed and anti-phase audio.
    """
    hz = 440 * 2 ** ((key-69)/12)
    # Resolve neighbouring bass pitches when enough sustained audio exists.
    # Keep several positions even when the note is shorter than 48 cycles.
    size = min(len(x), max(round(.10*sr), 2*len(x)//3),
               round(sr * max(.16, min(.90, 48/hz))))
    step = max(round(.025 * sr), min(size//6, round(.075*sr)))
    win = np.hanning(size)[:, None]
    n_fft = 1 << (2*size-1).bit_length()
    freq = np.fft.rfftfreq(n_fft, 1/sr)
    order = np.maximum(1., np.rint(freq/hz))
    near = np.abs(freq-order*hz) <= np.maximum(1.8*sr/size, .028*hz*order)
    band = (freq >= 20) & (freq < min(14000, sr/2))
    # A high floor in two broad bands can also be intentional. Measure
    # during the body and warn, never suppress it or reject on this alone.
    cuts = np.searchsorted(freq, np.array([.25, .55, 1.])*min(9000, .45*sr))
    data = []
    paired = []
    for idx in range(0, len(x)-size+1, step):
        frame = x[idx:idx+size]
        z = np.fft.rfft((frame-frame.mean(axis=0))*win, n_fft, axis=0)
        power = np.sum(abs(z)**2, axis=1)
        peaks = (power > np.roll(power, 1)) & (power >= np.roll(power, -1)) & band
        if not peaks.any():
            continue
        top = np.argmax(power*peaks)
        odd = np.argmax(power*(peaks & ~near))
        ratio = math.sqrt(power[odd]/power[top]) if odd and not near[odd] else 0.
        # Slow modulation produces paired sidebands around the carrier.
        # Do not use such a pair alone to infer a second played pitch.
        if ratio >= .04 and near[top] and abs(freq[odd]-freq[top]) < 12:
            mirror = 2*top-odd
            if 1 <= mirror < len(power)-1 and power[mirror-1:mirror+2].max() >= .25*power[odd]:
                if ratio > .08:
                    paired.append(power[top])
                ratio = 0.
        floor = min(np.median(power[a:b]) for a,b in zip(cuts, cuts[1:]))
        data.append((idx, power[top], ratio, float(freq[odd]), float(freq[top]),
                     float(floor*len(power)/power.sum())))
    limit = max((p for _, p, *_ in data), default=0.) * .005
    active = [(i,r,f,t,h) for i,p,r,f,t,h in data if p > limit]
    noisy = sum(h > .0002 for i,_,_,_,h in active if i+size/2 > .12*sr)
    report['broadband_windows'] = noisy
    if noisy >= max(3, .5*len(active)):
        report['warnings'].append('维持段有持续宽带成分，核对底噪、气息、摩擦或刻意的噪声设计')
    if sum(p > limit for p in paired) >= 2:
        report['warnings'].append('主峰附近存在近似对称的边带，核对颤音或叠奏')
    # Quiet peaks around attacks and releases are often window artefacts.
    # Include weaker peaks only when resolved at a stable frequency for
    # at least 125 ms. Keep the strong-peak test for shorter passages.
    strong = [(i,r,f) for i,r,f,_,_ in active if r > .08]
    stable = _stable_peaks(active, step, sr, size)
    bad = sorted(set(strong+stable))
    report.update(expected_hz=round(hz, 2), active_windows=len(active), off_note_windows=len(bad))
    if bad:
        i, r, f = max(stable or bad, key=lambda b: b[1])
        report.update(suspect_hz=round(f, 1), suspect_ms=round((i+size/2)*1000/sr, 1),
                      suspect_relative_db=_db(r))
    run = longest = 0
    previous = -2*step
    for i, r, f in bad:
        run = run+1 if i == previous+step else 1
        previous = i
        longest = max(longest, run)
    if longest >= 3 or (len(bad) >= 2 and len(bad) >= .6*len(active)):
        report['issues'].append('连续出现键号谐波以外的强峰，核对串音、键号、滑音或本身的调制')
    elif bad:
        report['warnings'].append('局部偏离目标音的谐波，听可疑时刻是否有其他声部')
    if not active or len(active)<2 or hz < 4*sr/size:
        report['warnings'].append('可分析的稳定周期太少，请另取长音复核')
    elif hz*(2**(1/12)-1) <= 1.8*sr/size:
        report['warnings'].append('分析窗难以分开此音区的相邻半音，回听低音或另取长音')
    # An octave error can lie entirely *on* the expected harmonic grid.
    if active and min(t for *_, t, _ in active) > 1.85*hz:
        report['warnings'].append('主峰始终偏高，核对八度与缺失基频')


def inspect_probe(audio, sr, key=None):
    """Input includes 40 ms before the trigger. key=None means a one-shot."""
    if key is not None and (type(key) is not int or not 0 <= key <= 127):
        raise ValueError('键号需为 MIDI 0–127')
    x = np.asarray(audio)
    if (x.ndim not in (1,2) or (x.ndim == 2 and x.shape[1] not in (1,2))
            or x.dtype.kind != 'f' or not np.isfinite(x).all()
            or not 8000 <= sr <= 192000 or not .08*sr <= len(x) <= 10*sr):
        raise ValueError('需有效的 80 ms 至 10 秒单声道或双声道浮点信号')
    x = x.astype(float, copy=False).reshape(len(x), -1)
    peak = float(np.max(abs(x)))
    issues, warnings = [], []
    report = dict(issues=issues, warnings=warnings, peak_dbfs=_db(peak))
    if peak < 1.e-5 or np.max(np.std(x, axis=0)) < 1.e-6:
        issues.append('无有效发声')
        return report
    if peak > 1 or np.count_nonzero(np.max(abs(x), axis=1) >= .99995) >= 3:
        issues.append('超过满幅或反复触顶，换未削波的源')
    step = round(.005*sr)
    # Use relative energy for edge checks, including the last partial block.
    env = np.sqrt(np.mean(x[:len(x)//step*step].reshape(-1, step, x.shape[1])**2, axis=(1,2)))
    ref = max(float(env.max()), 1.e-10)
    pre = _db(np.sqrt(np.mean(x[:round(.025*sr)]**2))/ref)
    end = _db(np.sqrt(np.mean(x[-round(.015*sr):]**2))/ref)
    report.update(preroll_db=pre, tail_db=end)
    for value, reason in [(pre,'起音前有明显声音，检查前一音尾巴或串轨'),
                          (end,'末端仍有明显声音，检查截尾、底噪或下一音')]:
        if value > (-38 if key is None else -27):
            issues.append(reason)
        elif value > -48:
            warnings.append(reason)
    if key is not None and -38 < min(pre, end) and max(pre, end) <= -27:
        issues.append('起音前与释放后均有明显声音，检查持续底噪或串音')
    if key is None and max(abs(x[0]).max(), abs(x[-1]).max()) > peak*.015:
        issues.append('切口跳变过大，重新选边界')
    if np.max(env[7:]) < ref*.1:
        issues.append('标记处缺少主体发声')
    if key is None and np.max(env[7:14]) < ref*.1:
        issues.append('标记附近没有可确认的鼓点，复核触发时间')
    if key is not None and np.max(env[7:40]) < ref*.01:
        issues.append('触发后约 160 ms 内未检测到起音，核对标记或极慢起音')
    # A second attack after a valley can be a neighbour, delay or retrigger.
    # Require both a local rise and an earlier substantial sound.
    for i in range(13, len(env)-2):
        if (env[:i-4].max() > .15*ref and env[i:i+3].max() > .14*ref
                and env[i:i+3].max() > 5*max(env[i-3:i])):
            report['second_attack_ms'] = round((i+int(np.argmax(env[i:i+3])))*step*1000/sr, 1)
            issues.append('衰减后再次明显起音，核对相邻击打或延迟回声')
            break
    if key is not None:
        _tonal_check(x, sr, key, report)
    else:
        _hit_tail(x, env, step, sr, report)
        _bright_attack(x, env, step, sr, report)
    return report


def _wav(path):
    try:
        sr, raw = wavfile.read(path, mmap=True)
    except ValueError:
        sr, raw = wavfile.read(path)
    if raw.dtype.kind not in 'if' or raw.ndim not in (1, 2) or (raw.ndim==2 and raw.shape[1]>2):
        raise ValueError('仅接受单/双声道有符号 PCM 或浮点 WAV')
    return sr, raw


def _samples(raw):
    x = raw.astype(float)
    if raw.dtype.kind == 'i':
        x /= 2**(8*raw.dtype.itemsize-1)
    return x


def _rhythm(points, trigger, sr):
    """Keep a contiguous phrase around this mark, irrespective of CLI order."""
    lo = hi = bisect.bisect_left(points, trigger)
    while hi-lo < 3:
        options = []
        if lo and points[lo]-points[lo-1] <= 1.5*sr:
            options.append((lo-1,hi))
        if hi+1 < len(points) and points[hi+1]-points[hi] <= 1.5*sr:
            options.append((lo,hi+1))
        if not options:
            break
        a,b = min(options, key=lambda p: points[p[1]]-points[p[0]])
        if points[b]-points[a] > 2.5*sr:
            break
        lo,hi = a,b
    return points[lo:hi+1]


def _preview(raw, clip, sr, row, points, out, remaining):
    """Audition the exact export at unity relative to the input recording."""
    lead = row['trigger_frame']
    trigger = row['source_frame']+lead
    marks = _rhythm(points, trigger, sr)
    stress = len(marks) == 1
    offsets = [0,round(.25*sr),round(.50*sr)] if stress else [p-marks[0] for p in marks]
    # Only the source context at either end may be shortened; never trim
    # a candidate or its final release to squeeze it into the preview.
    left = max(0, marks[0]-round(.30*sr))
    right = min(len(raw), marks[-1]-lead+len(clip)+round(.30*sr))
    solo = right-left+round(.20*sr)
    replay = solo+len(clip)+round(.20*sr)
    frames = replay+offsets[-1]+len(clip)
    if frames > remaining:
        return dict(skipped='已达试听容量上限，另选少量标记复听')
    context = _samples(raw[left:right])
    if not np.isfinite(context).all() or abs(context).max() > np.finfo(np.float32).max:
        return dict(skipped='原录音上下文含无效采样值，无法生成试听')
    # Soften only the artificial context cuts. Nothing is faded between
    # repeats, so release collisions and clicks remain audible.
    edge = round(.004*sr)
    ramp = np.linspace(0,1,edge)
    if clip.ndim == 2:
        ramp = ramp[:,None]
    if trigger-left > edge+lead:
        context[:edge] *= ramp
    if right-trigger > edge+len(clip)-lead:
        context[-edge:] *= ramp[::-1]
    audio = np.zeros((frames,)+clip.shape[1:],dtype=np.float32)
    audio[:len(context)] = context
    audio[solo:solo+len(clip)] = clip
    tail = 0.
    for offset in offsets:
        start = replay+offset
        # Measure the preceding layers at the next actual trigger, not
        # at the beginning of the candidate's quiet pre-roll.
        if offset:
            tail = max(tail,float(abs(audio[start+lead:start+lead+round(.02*sr)]).max()))
        audio[start:start+len(clip)] += clip
    source = row['source_frame']
    layer = float(abs(_samples(raw[source:source+len(clip)])+clip).max())
    peak = float(abs(clip).max())
    repeated = float(abs(audio[replay:]).max())
    edge = round(.001*sr)+1
    step = max(float(abs(np.diff(part,axis=0)).max()) for part in (clip[:edge],clip[-edge:]))
    notes = []
    if stress:
        notes.append('缺少邻近标记，仅按 250 ms 间隔做三连击试验')
    if tail > .03*peak:
        notes.append('下次触发时仍有明显余音，复听重叠或相消')
    if repeated >= 1:
        notes.append('原电平重复触发会触顶或过载，复核叠加增益')
    if layer >= 1:
        notes.append('若保留原声再同位叠加此切片，样本峰值会触顶或过载')
    if step > .02*peak:
        notes.append('切口附近有较大采样跳变，复听咔哒声')
    gain = min(1., .94/float(abs(audio).max()))
    audio *= gain
    path = out/'listen'/row['file'].replace('candidate-', 'compare-')
    path.parent.mkdir(exist_ok=True)
    wavfile.write(path, sr, audio)
    return dict(file=path.relative_to(out).as_posix(), frames=frames,
                timing='controlled_repeat' if stress else 'source_marks',
                source_mark_frames=marks, context_start_frame=left, context_end_frame_exclusive=right,
                context_trigger_frame=trigger-left, solo_frame=solo, replay_frame=replay,
                replay_trigger_frames=[replay+o+lead for o in offsets],
                replay_peak_dbfs=_db(repeated), original_plus_clip_peak_dbfs=_db(layer),
                previous_tail_db=_db(tail/peak), edge_step_dbfs=_db(step),
                preview_gain=gain, preview_gain_db=_db(gain), notes=notes)


def extract(path, marks, seconds, key, out):
    """No overwrite. Only write candidates without blocking findings."""
    if not .08 <= seconds <= 10 or not marks or not all(math.isfinite(t) and t>=0 for t in marks):
        raise ValueError('检查起音秒数与含前置的选段时长 0.08–10 秒')
    sr, raw = _wav(path)
    out.mkdir(parents=True, exist_ok=False)
    rows = []
    points = sorted({round(t*sr) for t in marks if 0 <= round(t*sr) < len(raw)})
    remaining, previews = 60*sr, 0
    for index, at in enumerate(marks, 1):
        start = round(at*sr)-round(.04*sr)
        stop = start+round(seconds*sr)
        row = dict(at=at, start_frame=start, end_frame_exclusive=stop)
        rows.append(row)
        if start < 0 or stop > len(raw):
            row.update(issues=['原录音不足以检查前置或尾部，勿用补零掩盖截断'], warnings=[])
            continue
        x = _samples(raw[start:stop])
        row.update(inspect_probe(x, sr, key))
        if row['issues']:
            continue
        # Taper quiet margins only. Leave the measured note & attack untouched.
        trim = 0
        if key is None:
            # Locate first significant sample; keep up to 2 ms of quiet lead.
            hot = np.flatnonzero(abs(x).reshape(len(x),-1).max(axis=1) > .005*abs(x).max())
            trim = max(0, min(round(.04*sr), int(hot[0]))-round(.002*sr))
            if abs(x[trim:trim+round(.001*sr)]).max() > .015*abs(x).max():
                row['issues'].append('音头前没有安静切口，换一个击打')
                continue
        clip = x[trim:].copy()
        edge = round(.001*sr)
        ramp = np.sin(np.linspace(0, np.pi/2, edge))**2
        if clip.ndim == 2:
            ramp = ramp[:,None]
        clip[:edge] *= ramp
        clip[-edge:] *= ramp[::-1]
        name = f'candidate-{index:02d}.wav'
        clip = clip.astype(np.float32)
        wavfile.write(out/name, sr, clip)
        row.update(file=name, source_frame=start+trim, trigger_frame=round(.04*sr)-trim)
        listen = _preview(raw, clip, sr, row, points, out, remaining if previews < 8 else 0)
        row['listen'] = listen
        if 'file' in listen:
            remaining -= listen['frames']
            previews += 1
    result = dict(source=str(path.resolve()), sample_rate=sr, key=key, seconds=seconds,
                  candidates=rows, exported=sum('file' in row for row in rows), previews=previews,
                  scope='候选仍需回听原混。检查毫秒数从选段起算。试听依次为原上下文、独听、重复触发，'
                        'listen 内触发帧从试听文件起算，source_mark_frames 为原录音位置。')
    (out/'slices.json').write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False),
                                   encoding='utf-8')
    return result


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path)
    parser.add_argument('--at', type=float, nargs='+', required=True)
    parser.add_argument('--seconds', type=float, required=True)
    kind = parser.add_mutually_exclusive_group(required=True)
    kind.add_argument('--key', type=int)
    kind.add_argument('--hit', action='store_true')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        report = extract(args.file, args.at, args.seconds, args.key, args.out)
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
        sys.exit(0 if report['exported']==len(args.at) else 2)
    except (ValueError, OSError, EOFError) as exc:
        print(json.dumps(dict(error=str(exc)), ensure_ascii=False))
        sys.exit(1)
