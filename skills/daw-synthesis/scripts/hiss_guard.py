"""Conservative reference-only weighting for a pitched, isolated note.

Keep the original recording for playback and unweighted comparisons. Never
modify a preset, the source audio or a candidate render in this module.
"""
import numpy as np

from timbre import features


def reference_target(audio, sr, raw, policy='auto', *, extract=features):
    """Return features for fitting, plus measurements describing the decision.

    Input is the same decoded stereo signal as synth.probe. The thresholds
    are engineering defaults for sustained, roughly white hiss. Neither the
    origin of the noise nor the intention of the performer is identifiable.
    """
    if policy not in ('auto', 'intentional'):
        raise ValueError('noise_policy 取 auto 或 intentional')
    log = dict(policy=policy, weighted=False)
    if policy == 'intentional':
        return raw, dict(log, reason='按方案保留有意噪声，使用原始特征')
    if not raw['f0_hz'] or raw['pitch_span_cents'] is None or raw['pitch_span_cents'] > 80:
        return raw, dict(log, reason='未确认稳定单音，需单独听辨参考中的噪声')

    # Hann analysis with 75% overlap. Link both channels with one gain per
    # time-frequency cell, so a phase-inverted instrument remains measurable.
    size, hop = 2048, 512
    win = np.hanning(size)
    padded = np.pad(audio, ((size//2, size//2+hop), (0, 0)))
    frames = np.lib.stride_tricks.sliding_window_view(padded, size, axis=0)[::hop]
    z = np.fft.rfft(frames * win)
    power = (abs(z)**2).mean(axis=1)
    freq = np.fft.rfftfreq(size, 1/sr)
    # Robust lower quartiles resist sparse harmonics. Require substantial,
    # similar floors across multiple bands and repeated windows. A localized
    # bow attack, isolated transient or single bright partial is insufficient.
    cuts = (2000, 5000, 9000, 14000)
    floors = np.stack([np.quantile(power[:, (freq >= lo) & (freq < hi)], .25, axis=1)
                       for lo, hi in zip(cuts, cuts[1:])])
    energy = power.sum(axis=1)
    floor = np.median(floors, axis=0)
    active = energy >= energy.max() * .001
    relative = floor * power.shape[1] / energy.max()
    mask = active & (floors.min(axis=0) >= floors.max(axis=0)*.125) & (relative >= 10**(-50/10))
    support = float(mask.sum() / active.sum())
    log.update(window_samples=size, hop_samples=hop, sustained_frames=int(mask.sum()),
               active_frames=int(active.sum()), support=support,
               median_floor_proxy_db=round(float(10*np.log10(max(np.median(relative[active]), 1e-16))), 2))
    if mask.sum() < 12 or support < .65:
        return raw, dict(log, reason='未达到持续宽带底噪的复核条件')

    # Analysis only. Preserve isolated high-energy components. Limit the
    # estimated floor during transient bursts. Keep the unmodified candidate
    # as the other side of the distance, so adding hiss is not rewarded.
    floor = np.minimum(floor, np.quantile(floor[mask], .8))
    gain = np.maximum(0., 1. - 14 * floor[:, None] / np.maximum(power, 1e-25))
    chunks = np.fft.irfft(z * gain[:, None, :]) * win
    signal = np.zeros_like(padded, dtype=float)
    weight = np.zeros(len(signal))
    for i, chunk in enumerate(chunks):
        start = i * hop
        signal[start:start+size] += chunk.T
        weight[start:start+size] += win**2
    body = slice(size//2, size//2 + len(audio))
    try:
        target = extract(signal[body] / weight[body, None], sr)
    except ValueError:
        target = None
    if not target or not target['f0_hz'] or abs(1200*np.log2(target['f0_hz']/raw['f0_hz'])) > 40:
        return raw, dict(log, reason='降权后无法核对音高，保留原始特征并人工复听')
    return target, dict(log, weighted=True, reason='持续宽带底噪候选，仅在参考特征中降权，来源与意图未确认')
