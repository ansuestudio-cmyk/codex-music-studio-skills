"""Extra measurements for fitting isolated, onset-aligned synthesizer notes."""
from itertools import combinations
import math

import numpy as np

from timbre import WEIGHTS, compare, features


METRIC = 'motion-3'
HOP_MS = 8


def _phase_profile(left, right, bands, integrate):
    """Keep signed quadrature only in sustained, coherent stereo bands.

    Swapping L/R conjugates their cross spectrum. Its real part (and thus
    M/S power) cannot distinguish the two directions. Do not unwrap phase
    into a delay: even a perfectly stable tone is ambiguous by whole cycles.
    """
    # bands includes a factor of 1/4 from the two orthonormal views.
    l, r = 4*bands[:, 0], 4*bands[:, 1]
    common = np.minimum(l, r)
    # Four window lengths of continuous support, within 20 dB of the peak.
    run = 4*32 // HOP_MS
    sustained = np.zeros(l.shape[1], dtype=bool)
    if len(common) >= run:
        active = common > .01*common.max(axis=0)
        spans = np.lib.stride_tricks.sliding_window_view(active, run, axis=0)
        sustained = spans.all(axis=-1).any(axis=0)

    power = (l+r).sum()
    share = 2*common.sum(axis=0) / power
    if np.array_equal(left, right):
        return dict(share=share, valid=sustained, signed=np.zeros_like(share), relevant=False)
    cross = integrate(left * right.conj())
    norm = np.sqrt(l.sum(axis=0) * r.sum(axis=0))
    coherence = cross.sum(axis=0) / np.maximum(norm, np.finfo(float).tiny)
    # Reject bands with more than 10% unexplained linear power, or only
    # a faint copy in one ear. Never score the phase of a silent channel.
    balanced = common.sum(axis=0) >= .01*np.maximum(l.sum(axis=0), r.sum(axis=0))
    valid = sustained & balanced & (abs(coherence)**2 >= .9)
    relevant = 2*abs(cross.imag).sum() > .05*power
    return dict(share=share, valid=valid, signed=coherence.imag, relevant=bool(relevant))


def _phase_difference(a, b):
    # Require shared evidence over a majority of the available two-channel
    # energy on each side. Weight by overlap, never boost weak partials.
    weight = np.minimum(a['share'], b['share']) * (a['valid'] & b['valid'])
    support = float(weight.sum())
    if support <= .5*max(a['share'].sum(), b['share'].sum()):
        return None, support, a['relevant'] or b['relevant']
    difference = .5*(a['signed'] - b['signed'])
    return math.sqrt(float(weight @ (difference**2))), support, False


def _bends(z, centers, sr, hz, window, peak):
    """Relative pitch movement, weighted by actual fundamental energy."""
    # Resolve at least three cycles. The 8 ms hop must also resolve a semitone
    # either way without ambiguity in the phase increment.
    if not hz or hz*len(window) < 3*sr or hz*(2**(1/12)-1) >= sr/(2*np.diff(centers).max()):
        return None
    fundamental = z[:, :, round(hz * 2*(z.shape[-1]-1) / sr)]
    step = np.diff(centers) / sr
    turn = (fundamental[1:] * fundamental[:-1].conj()).sum(axis=1)
    residual = np.angle(turn * np.exp(-2j*np.pi*hz*step))
    cents = 1200*np.log2(1 + residual/(2*np.pi*hz*step))
    # Use the weaker adjacent frame and never let a faint partial carry
    # more weight than the body of the note.
    power = 2 * np.mean(abs(fundamental)**2, axis=1) / window.sum()**2
    support = np.minimum(power[:-1], power[1:]) / peak
    return cents, np.minimum(1., support)


def profile(audio, sr, raw=None):
    """Keep frame amplitude relative to the note, not the individual frame."""
    raw = features(audio, sr) if raw is None else raw
    x = np.asarray(audio, dtype=float).reshape(len(audio), -1)
    x = x - x.mean(axis=0, keepdims=True)
    onset = round(raw['onset_ms'] * sr / 1000)
    x = x[onset:onset + 2 * sr]
    half = round(.016 * sr)
    pad = np.pad(x, ((half, half), (0, 0)))
    frames = np.lib.stride_tricks.sliding_window_view(pad, 2 * half, axis=0)
    # Round each center separately to prevent gradual clock drift at 44.1 kHz.
    centers = np.rint(np.arange(0, len(x), HOP_MS * sr / 1000)).astype(int)
    window = np.hanning(2 * half)
    size = 1 << (len(window)-1).bit_length()
    z = np.fft.rfft(frames[centers] * window, size)
    bins = np.fft.rfftfreq(size, 1 / sr)
    edges = np.r_[0, np.searchsorted(bins, np.geomspace(70, 15000, 25))]
    # reduceat repeats a bin when successive edges coincide (e.g. 32 kHz).
    # Assign those bins once and leave the unresolved intervals empty.
    occupied = np.diff(np.r_[edges, len(bins)]) > 0

    def integrate(power):
        power[:, 1:-1] *= 2  # Parseval, except DC and Nyquist.
        result = np.zeros((len(power), len(edges)), dtype=power.dtype)
        result[:, occupied] = np.add.reduceat(power, edges[occupied], axis=1)
        return result / (size * np.sum(window**2))

    def split(channel):
        return integrate(abs(channel)**2)

    # Two orthonormal views of the same stereo signal. L/R captures pan
    # sweeps, M/S captures widening or cancellation even at constant pan.
    left, right = z[:, 0], z[:, -1]
    left_bands = split(left)
    if z.shape[1] == 1:
        bands = np.stack((left_bands, left_bands, 2*left_bands, np.zeros_like(left_bands)), axis=1)
    else:
        bands = np.stack((left_bands, split(right), .5*split(left+right), .5*split(left-right)), axis=1)
    bands *= .25
    peak = float(np.max(bands.sum(axis=(1,2))))
    if not peak > 0:
        raise ValueError('无法量测起音与音色变化')
    motion = dict(bands=np.sqrt(bands / peak), phase=_phase_profile(left, right, bands, integrate),
                  bends=_bends(z, centers, sr, raw['f0_hz'], window, peak))
    return dict(raw, motion=motion, peak_frame_rms_dbfs=10 * math.log10(peak))


def movement(ref, test, *, triggered=False):
    a, b = ref['motion']['bands'], test['motion']['bands']
    # Only fit has a shared physical trigger. Standalone clips may have
    # arbitrarily different pre-roll, so compare from each detected onset.
    delay_ms = test['onset_ms'] - ref['onset_ms']
    shift = round(delay_ms / HOP_MS) if triggered else 0
    if shift:
        a = np.pad(a, ((max(-shift,0),0),(0,0),(0,0)))
        b = np.pad(b, ((max(shift,0),0),(0,0),(0,0)))
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    delta = np.sum((a - b)**2, axis=(1,2))
    a_power, b_power = np.sum(a*a, axis=(1,2)), np.sum(b*b, axis=(1,2))
    energy = a_power + b_power
    level = (np.sqrt(a_power) - np.sqrt(b_power))**2
    # Report excess difference over pooled channel power, for listening cues.
    pooled = np.sum((np.linalg.norm(a,axis=1)-np.linalg.norm(b,axis=1))**2, axis=1)
    spatial = np.maximum(0., delta - pooled)
    bends = np.zeros(n)
    ra, rb = ref['motion']['bends'], test['motion']['bends']
    if ra is not None and rb is not None:
        # Compare the relative excursions only where both fundamentals have
        # support. The original distance already considers absolute tuning.
        i, j = max(shift,0), max(-shift,0)
        count = n - abs(shift) - 1
        if count > 0:
            x, u = (data[i:i+count] for data in ra)
            y, v = (data[j:j+count] for data in rb)
            bends[abs(shift)+1:] = 2*np.minimum(u,v)*np.minimum(1., ((x-y)/100.)**2)
            # A frequency sweep may also cross a band edge. Don't count it twice.
            delta = np.maximum(delta, bends)

    def rms(diff):
        return math.sqrt(float(diff.sum()) / max(1., float(energy[:len(diff)].sum())))

    phase, support, uncertain = _phase_difference(ref['motion']['phase'], test['motion']['phase'])
    return dict(attack=rms(delta[:10]), trajectory=rms(delta), spatial=rms(spatial),
                phase=phase, phase_support=support, phase_uncertain=uncertain,
                level=rms(level),
                bend=rms(bends) if ra is not None and rb is not None else None,
                trigger_aligned=triggered, onset_delta_ms=delay_ms,
                peak_delta_ms=HOP_MS * int(np.argmax(delta)) if delta.max() > 1e-10 else None)


def _measure(ref, test, triggered):
    result = compare(ref, test)
    moving = movement(ref, test, triggered=triggered)
    # The first 90% crossing can jump to a later accent or beat in a nearly
    # identical render. Keep that legacy result, but use the continuous RMS
    # contour in its envelope term for ranking.
    legacy = result['distance']
    adjusted = legacy + WEIGHTS['envelope'] * (moving['level'] - result['components']['envelope'])
    # Stay within the existing stereo budget. Never count a width change
    # twice or grant a bonus for adding stereo processing.
    adjusted += WEIGHTS['stereo'] * max(0., (moving['phase'] or 0.) - result['components']['stereo'])
    total = .65 * adjusted + .14 * moving['attack'] + .21 * moving['trajectory']
    result.update(single_note_v1=legacy, base_adjusted=adjusted, motion=moving, distance=total)
    return result


def score(ref, test, *, triggered=False):
    return _measure(ref, test, triggered)['distance']


def comparison(ref, test, *, triggered=False):
    result = _measure(ref, test, triggered)
    moving = result['motion']
    if abs(result['attack_delta_ms']) >= 8 and moving['attack'] < .05:
        result['warnings'].append('旧包络过峰值 90% 的时刻不同，但前 80 ms 接近。先听后续重音或拍频，再决定是否改起音。')
    if moving['attack'] >= .15:
        result['advice'].insert(0, '对比前 80 ms 的音头、滤波包络和瞬态层，先听干声。')
    if moving['trajectory'] >= .12:
        result['advice'].append(f"短窗差异峰在起音后 {moving['peak_delta_ms']} ms 附近，听此处的明暗、强弱与调制。")
    if moving['spatial'] >= .05:
        result['advice'].append('对比声像移动方向、宽度与单声道相消，干声与延迟返回分开听。')
    if moving['phase_uncertain']:
        result['warnings'].append('左右相位缺少共同的持续相干频带，未计相位差。请复核双声道、调制与空间返回。')
    elif (moving['phase'] or 0.) >= .05:
        result['advice'].append('左右相位关系有差异。复听原始双声道、声道顺序和效果返回，勿据此补延迟或加宽。')
    if any((note['lr_correlation'] or 0.) < -.8 for note in (ref, test)):
        result['warnings'].append('左右声道强负相关。接近反相时难判先后，先核对极性并复听单声道相消。')
    if (moving['bend'] or 0) >= .12:
        result['advice'].append('局部基频运动有差异，听弯音、颤音或多振荡器拍频。')
    if triggered and abs(moving['onset_delta_ms']) >= 2*HOP_MS:
        result['advice'].insert(0, f"共同触键下起音相差 {moving['onset_delta_ms']:+.1f} ms，核对切口、启动延迟和慢起音。")
    return result


def velocity_pairs(items):
    """Never assume two separate files were recorded at the same gain."""
    for i, j in combinations(range(len(items)), 2):
        a, b = items[i]['info'], items[j]['info']
        if (not a.get('file') or a['file'] != b['file'] or a['key'] != b['key']
                or a['hold'] != b['hold'] or a['velocity'] == b['velocity']):
            continue
        if max(a['start'], b['start']) < min(a['start']+a['seconds'], b['start']+b['seconds']):
            continue
        yield (i, j) if a['velocity'] < b['velocity'] else (j, i)


def evaluate(items, rendered):
    """Apply separately to fit or validation. Do not learn from validation."""
    refs = [item['target'] for item in items]
    notes = [score(ref, test, triggered=True) for ref, test in zip(refs, rendered, strict=True)]
    note_loss = float(np.mean(notes))
    pairs = []
    for soft, loud in velocity_pairs(items):
        def rise(values):
            return values[loud]['peak_frame_rms_dbfs'] - values[soft]['peak_frame_rms_dbfs']

        target, actual = rise(refs), rise(rendered)
        pairs.append(dict(soft=soft+1, loud=loud+1, reference_db=target, candidate_db=actual,
                          error_db=abs(actual-target)))
    if pairs:
        # Compare level changes only within the same recording. Global gain
        # remains irrelevant. Saturate so a level error cannot dominate color.
        velocity_loss = float(np.mean([min(1., p['error_db']/12.) for p in pairs]))
        total = .88 * note_loss + .12 * velocity_loss
    else:
        total = note_loss
    return dict(distance=total, notes=notes, velocity_pairs=pairs)
