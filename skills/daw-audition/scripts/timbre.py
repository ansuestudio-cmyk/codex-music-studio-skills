"""Compare isolated notes with identical pitch, articulation and note length.

features(x, sr), distance(a, b) and compare(a, b) have no I/O or host state.
See references/timbre.md for the scope of the heuristic and its limitations.
"""
import argparse
import json
import math
from pathlib import Path
import sys

import numpy as np


VERSION = 1
CENTERS_MS = (0, 60, 120, 220, 400, 700, 1150, 1700)
BANDS = np.geomspace(25., 15000., 31)
WEIGHTS = dict(spectrum=.37, envelope=.23, harmonic=.14, pitch=.15, stereo=.08, coverage=.03)


def _pitch(frame, sr):
    """Normalized square difference function (NSDF), summed over channels."""
    x = frame - frame.mean(axis=1, keepdims=True)
    n = x.shape[1]
    last = min(n // 3, math.ceil(sr / 40))
    if last < sr / 1800 + 2:
        return None, 0.
    size = 1 << (n + last).bit_length()
    ac = np.fft.irfft((abs(np.fft.rfft(x, size)) ** 2).sum(axis=0), size)[:last+2]
    acc = np.r_[0., np.cumsum((x*x).sum(axis=0))]
    den = acc[n:n-last-2:-1] + (acc[-1] - acc[:last+2])
    nsdf = 2 * ac / np.maximum(den, 1e-14)
    crossings = np.flatnonzero(nsdf <= 0)
    if not crossings.size:
        return None, 0.
    candidates = np.flatnonzero((nsdf[1:-1] > nsdf[:-2]) & (nsdf[1:-1] >= nsdf[2:])) + 1
    candidates = candidates[candidates > crossings[0]]
    if not candidates.size:
        return None, 0.
    strongest = min(1., float(nsdf[candidates].max()))
    if strongest < .65:
        return None, max(0., strongest)
    lag = int(candidates[nsdf[candidates] >= .9 * strongest][0])
    a, b, c = nsdf[lag-1:lag+2]
    refined = lag + .5 * (a-c) / (a-2*b+c)
    hz = float(sr / refined)
    quality = min(1., float(b))
    if not 40 <= hz <= 1800:
        return None, quality
    return hz, quality


def _spectra(x, sr):
    half = round(.06 * sr)
    n = 2 * half
    # Place the initial sample at the center of the first Hann window.
    centers = [t for t in CENTERS_MS if round(sr*t/1000) < x.shape[1]]
    starts = [round(t*sr/1000) for t in centers]
    padded = np.pad(x, ((0, 0), (half, half)))
    frames = np.stack([padded[:, i:i+n] for i in starts])
    windows = frames * np.hanning(n)
    freq = np.fft.rfftfreq(n, 1/sr)
    keep = (freq >= BANDS[0]) & (freq <= BANDS[-1])
    freq = freq[keep]
    index = np.searchsorted(BANDS[1:-1], freq)
    power = (abs(np.fft.rfft(windows)) ** 2).sum(axis=1)[:, keep]
    energy = power.sum(axis=1)
    if not energy.max() > 1e-12:
        raise ValueError('量测窗口内没有可分析的频谱')
    rows = []
    for t, i, spectrum, e in zip(centers, starts, power, energy):
        if e < 1e-4 * energy.max():
            continue
        p = spectrum / e
        magnitude = np.sqrt(p)
        row = dict(center_ms=t, weight=float(math.sqrt(e / energy.max())),
                   bands=np.bincount(index, weights=p, minlength=len(BANDS)-1).tolist(),
                   centroid_hz=float((magnitude*freq).sum()/magnitude.sum()),
                   flatness=float(np.exp(np.log(np.maximum(p * len(p), 1e-12)).mean())),
                   f0_hz=None, pitch_confidence=0., harmonic_fraction=None)
        # Estimate pitch only on real samples and omit the half-window attack.
        frame = x[:, max(0, i-half):i+half]
        if t and frame.shape[1] >= .05 * sr:
            hz, q = _pitch(frame, sr)
            row.update(f0_hz=hz, pitch_confidence=q)
            if hz:
                order = np.rint(freq/hz).astype(int)
                width = np.minimum(.35*hz, np.maximum(2*sr/n, .01*order*hz))
                mask = (order >= 1) & (abs(freq-order*hz) <= width)
                partials = np.bincount(order[mask], weights=p[mask], minlength=13)
                row.update(harmonic_fraction=float(p[mask].sum()), partial_power=partials[1:13].tolist())
        rows.append(row)
    return rows


def _body(rows, warnings):
    voiced = [r for r in rows if r['f0_hz'] is not None]
    if not voiced:
        warnings.append('未找到可靠周期。只能按包络、频谱和声像初筛。')
        return None, 0., None, None, None
    notes = np.array([r['f0_hz'] for r in voiced])
    cents = 1200*np.log2(notes / notes[0])
    if np.ptp(cents) > 80:
        warnings.append('跨窗音高变化超过 80 音分。检查滑音、颤音、八度误判或混入其他音。')
    stable = np.flatnonzero(abs(np.diff(cents)) < 40)
    if stable.size:
        first = int(stable[0])
        last = first+2
        while last < len(notes) and abs(cents[last]-cents[first]) < 40:
            last += 1
    else:
        first = int(np.argmax([r['pitch_confidence'] for r in voiced]))
        last = first+1
        warnings.append('仅单窗音高估计，未确认跨窗稳定。')
    body = voiced[first:last]
    return (float(np.median(notes[first:last])),
            float(np.mean([r['pitch_confidence'] for r in body])),
            float(np.ptp(cents)) if len(notes)>1 else None,
            float(np.mean([r['harmonic_fraction'] for r in body])),
            np.mean([r['partial_power'] for r in body], axis=0).tolist())


def features(x, sr=44100):
    """JSON-safe features for 0.08–10 s of floating-point mono or (frames, 2)."""
    data = np.asarray(x)
    if data.ndim == 1:
        data = data[:, None]
    if data.ndim != 2 or data.shape[1] not in (1, 2) or data.dtype.kind != 'f':
        raise ValueError('需要浮点单声道或双声道数组，形状为 [帧数] 或 [帧数, 通道数]')
    if not 32000 <= sr <= 96000 or not .08*sr <= len(data) <= 10*sr:
        raise ValueError('只分析 32–96 kHz、80 ms–10 秒的干声单音')
    if not np.isfinite(data).all():
        raise ValueError('包含非有限采样值')
    sr = int(sr)
    signal = np.ascontiguousarray(data.T, dtype=float)
    dc = signal.mean(axis=1, keepdims=True)
    signal = signal - dc
    peak = float(abs(signal).max())
    if peak < 1e-7:
        raise ValueError('静音或只有直流分量')
    warnings = []
    if float(abs(dc).max()) > .02*peak:
        warnings.append('直流分量较高，起音时间可能偏移。')
    if np.max(abs(data)) >= 1:
        warnings.append('原始样本达到满幅，复核过载。')
    signal /= peak
    onset = int(np.argmax(abs(signal).max(axis=0) >= .01))
    signal = signal[:, onset:onset+2*sr]
    n = signal.shape[1]
    if n < .04*sr:
        raise ValueError('起音后不足 40 ms，请增加选段长度')
    # Nonoverlapping RMS blocks, aligned to the detected onset.
    step = round(.005*sr)
    env = np.sqrt(np.mean(signal[:, :n//step*step].reshape(len(signal), -1, step)**2, axis=(0, 2)))
    if env.max() <= 1e-12:
        raise ValueError('有效起音后帧数不足，请增加选段长度')
    env /= env.max()
    attack = int(np.argmax(env >= .9)) - int(np.argmax(env >= .1))
    if env[-1] > .03:
        warnings.append('分析末端仍有信号，不能推断完整释放时间。')
    rows = _spectra(signal, sr)
    hz, confidence, span, harmonic, partials = _body(rows, warnings)
    if hz and confidence < .8:
        warnings.append('周期性较弱，请独立核对演奏音高。')
    left, right = signal[0], signal[-1]
    l2 = float(np.sum(left*left))
    r2 = float(np.sum(right*right))
    dot = float(np.sum(left*right))
    corr = max(-1., min(1., dot/math.sqrt(l2*r2))) if l2*r2 > 0 else None
    side = max(0., min(1., .5 - dot/(l2+r2)))
    return dict(version=VERSION, sample_rate=sr, onset_ms=onset*1000/sr, observed_ms=n*1000/sr,
                attack_ms=attack*step*1000/sr, envelope_step_ms=step*1000/sr, envelope=env.tolist(),
                f0_hz=hz, pitch_confidence=confidence, pitch_span_cents=span,
                harmonic_fraction=harmonic, partial_power=partials,
                nonharmonic_fraction=None if harmonic is None else max(0., 1.-harmonic),
                flatness=float(np.average([r['flatness'] for r in rows],
                                          weights=[r['weight'] for r in rows])),
                centroid_hz=float(np.average([r['centroid_hz'] for r in rows],
                                             weights=[r['weight'] for r in rows])),
                side_fraction=side, lr_correlation=corr, pan_power=(r2-l2)/(r2+l2),
                spectra=rows, warnings=warnings)


def _hellinger(x, y):
    return float(np.sqrt(.5 * np.sum((np.sqrt(x)-np.sqrt(y))**2)))


def _components(ref, test):
    if ref['version'] != VERSION or test['version'] != VERSION:
        raise ValueError('请用同一版本重新提取音色特征')
    observed = min(ref['observed_ms'], test['observed_ms'])
    times = np.arange(0, observed-4, 5.)
    def envelope(r):
        return np.interp(times, np.arange(len(r['envelope']))*r['envelope_step_ms'], r['envelope'])
    delta = np.abs(envelope(test)-envelope(ref))
    env = .65*float(np.sqrt(np.mean(delta**2))) + .35*min(1., abs(test['attack_ms']-ref['attack_ms'])/120)
    mapped = {r['center_ms']:r for r in test['spectra']}
    terms = []
    for a in ref['spectra']:
        b = mapped.get(a['center_ms'])
        if b:
            color = _hellinger(a['bands'], b['bands'])
            flat = abs(math.sqrt(a['flatness']) - math.sqrt(b['flatness']))
            terms.append((min(a['weight'], b['weight']), .85*color + .15*flat, a['center_ms']))
    spectrum = sum(w*v for w,v,_ in terms)/sum(w for w,_,_ in terms) if terms else 1.
    window = max(terms, key=lambda r:r[0]*r[1])[2] if terms and spectrum > 1e-6 else None
    cents = None
    if ref['f0_hz'] and test['f0_hz']:
        cents = 1200*math.log2(test['f0_hz']/ref['f0_hz'])
        pitch = min(1., abs(cents)/100)
        harmonic = (.7*_hellinger(ref['partial_power'], test['partial_power'])
                    + .3*abs(ref['harmonic_fraction']-test['harmonic_fraction']))
    else:
        harmonic = pitch = float(bool(ref['f0_hz']) != bool(test['f0_hz']))
    stereo = (.7*abs(math.sqrt(ref['side_fraction'])-math.sqrt(test['side_fraction']))
              + .15*abs(ref['pan_power']-test['pan_power']))
    coverage = 1. - observed/max(ref['observed_ms'], test['observed_ms'])
    return dict(spectrum=spectrum, envelope=env, harmonic=harmonic,
                pitch=pitch, stereo=stereo, coverage=coverage), cents, window


def _total(parts):
    return float(sum(WEIGHTS[k]*v for k,v in parts.items()))


def distance(reference, candidate):
    """Heuristic dissimilarity, lower is closer. Do not interpret as probability."""
    return _total(_components(reference, candidate)[0])


def compare(reference, candidate):
    """Feature deltas and listening suggestions for a single candidate."""
    parts, cents, window = _components(reference, candidate)
    warnings = list(dict.fromkeys(reference['warnings'] + candidate['warnings']))
    advice = []
    if cents is not None and abs(cents) >= 8:
        advice.append(f'候选相对参考偏移 {cents:+.1f} 音分。先核对所奏音、移调和弯音，再听细调。')
    if cents is not None and abs(cents) >= 50:
        warnings.append('估计音高不同，先复核音高再判断音色。')
    attack = candidate['attack_ms']-reference['attack_ms']
    if abs(attack) >= 8:
        direction = '缩短' if attack > 0 else '延长'
        advice.append(f'候选起音上升时间相差 {attack:+.1f} ms，试着{direction}振幅包络 Attack。')
    if parts['envelope'] >= .09:
        advice.append('对比落键后 0.1–0.5 秒的持续程度，核对按键时长后试听 Decay 和 Sustain。')
    ratio = candidate['centroid_hz']/reference['centroid_hz']
    if abs(math.log2(ratio)) > .22:
        change = '降低' if ratio > 1 else '提高'
        advice.append(f'候选频谱重心为参考的 {ratio:.2f} 倍。试{change}滤波器截止频率，分开听音头和持续段。')
    if parts['spectrum'] > .08 and window is not None:
        advice.append(f'频谱差异较集中在起音后 {window} ms 附近。对照该处滤波包络与力度映射。')
    if parts['harmonic'] > .08 and cents is not None:
        advice.append('分音或谐波外能量不同。核对振荡器波形、叠层与噪声源，逐个旁路复听。')
    if parts['stereo'] > .05:
        advice.append('左右能量或侧声道比例有差别。检查声像、Unison 与合唱，回听单声道。')
    if parts['coverage'] > .2:
        warnings.append('起音后可对比的时长差异较大，须核对选段。')
    return dict(distance=_total(parts), components=parts, pitch_delta_cents=cents, attack_delta_ms=attack,
                centroid_ratio=ratio, spectrum_window_ms=window, warnings=warnings, advice=advice)


def _read(path, start, seconds, *, with_audio=False):
    from scipy.io import wavfile
    sr, x = wavfile.read(path)
    i = round(start*sr)
    x = x[i:i+round(seconds*sr)]
    if x.dtype.kind == 'i':
        x = x.astype(float)/(2**(x.dtype.itemsize*8-1))
    elif x.dtype == np.uint8:
        x = (x.astype(float)-128)/128
    raw = features(x, sr)
    return (raw, x.reshape(len(x), -1).astype(float), int(sr)) if with_audio else raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path)
    parser.add_argument('candidates', nargs='*', type=Path)
    parser.add_argument('--start', type=float, default=0.)
    parser.add_argument('--seconds', type=float, default=2.)
    parser.add_argument('--full', action='store_true', help='包含包络和各窗口频谱')
    parser.add_argument('--key', type=int, help='指定目标 MIDI 键号，检查参考和候选，选段需在按键前 40 ms 起始')
    parser.add_argument('--noise-policy', choices=['auto','intentional'],
                        help='auto 仅对稳定单音参考中的持续底噪降权。省略时保留原始比较')
    args = parser.parse_args()
    if not 0 <= args.start < math.inf or not .08 <= args.seconds <= 10:
        raise ValueError('起点须非负，选段长度 0.08–10 秒')
    sys.path[:0] = [str(Path(__file__).resolve().parent),
                    str(Path(__file__).resolve().parents[2]/'daw-synthesis/scripts')]
    import matching
    from slices import inspect_probe

    def summary(r):
        return {k:v for k,v in r.items() if k != 'motion' and (args.full or k not in ('envelope','spectra'))}

    original, audio, sr = _read(args.reference, args.start, args.seconds, with_audio=True)
    extra = dict(rank_by='fit_distance', fit_metric=matching.METRIC)
    if args.key is not None:
        quality = inspect_probe(audio, sr, args.key)
        if quality['issues']:
            print(json.dumps(dict(error='参考不适合单音排序。'+'；'.join(quality['issues']),
                                  slice_check=quality, ranked=[]), ensure_ascii=False))
            return 1
        extra['slice_check'] = quality
    ref = original = matching.profile(audio, sr, original)
    if args.noise_policy:
        from hiss_guard import reference_target
        ref, guard = reference_target(audio, sr, original, args.noise_policy, extract=matching.profile)
        extra.update(noise_guard=guard, raw_features=summary(original))
    ranked = []
    errors = []
    for path in args.candidates:
        try:
            raw, clip, rate = _read(path, args.start, args.seconds, with_audio=True)
            if args.key is not None:
                quality = inspect_probe(clip, rate, args.key)
                if quality['issues']:
                    errors.append(dict(file=str(path), error='；'.join(quality['issues']), slice_check=quality))
                    continue
            candidate = matching.profile(clip, rate, raw)
            result = matching.comparison(ref, candidate)
            # Preserve the v1 CLI's public distance and component weights.
            result['fit_distance'] = result['distance']
            result['distance'] = result.pop('single_note_v1')
            if args.key is not None:
                result['slice_check'] = quality
                result['warnings'].extend(quality['warnings'])
            if args.noise_policy:
                result['raw_distance'] = distance(original, candidate)
                result['raw_fit_distance'] = matching.score(original, candidate)
                if guard['weighted']:
                    result['advice'].insert(0,'持续底噪已从参考特征降权，勿照抄嘶声或据此补亮。保留自然弓噪并回到原混复听。')
            ranked.append(dict(file=str(path), features=summary(candidate), **result))
        except (OSError, ValueError, EOFError) as exc:
            errors.append(dict(file=str(path), error=str(exc)))
    ranked.sort(key=lambda item:item['fit_distance'])
    print(json.dumps(dict(reference=str(args.reference), features=summary(ref), ranked=ranked, errors=errors,
                          weights=WEIGHTS, band_edges_hz=BANDS.tolist() if args.full else None,
                          scope='同音干声按 fit_distance 初筛，distance 保留原计算。请用另一音高、另一力度和原编曲复听。', **extra),
                     ensure_ascii=False, indent=2, allow_nan=False))
    return 2 if errors else 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        sys.exit(main())
    except (OSError, ValueError, EOFError, ImportError) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False))
        sys.exit(1)
