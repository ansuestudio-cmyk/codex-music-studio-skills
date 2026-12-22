"""Time-local diagnostics. No target loudness, tonal curve or processing recipe."""
import math

import numpy as np
from scipy import signal


def level(x):
    return round(20*math.log10(max(float(x),1e-9)),4)


def rms(x):
    return math.sqrt(float(np.einsum('ij,ij->',x,x,dtype=float))/x.size)


def same_probe(x, y):
    """Only flag copies within a small float or 16-bit quantization tolerance."""
    if np.array_equal(x,y):
        return True
    power = np.einsum('ij,ij->',y,y,dtype=float)
    if not power:
        return False
    gain = float(np.einsum('ij,ij->',x,y,dtype=float)/power)
    error = x-y*gain
    # Correlated groups can differ by just one quiet note. Check the
    # maximum error as well as the integrated error before rejecting.
    if rms(error) > .001*rms(x):
        return False

    def tolerance(a):
        scaled = a*32768.
        if np.array_equal(scaled,np.rint(scaled)):
            return 1.6/32768
        return 2e-5*float(np.max(abs(a)))

    return bool(np.max(abs(error)) <= tolerance(x)+abs(gain)*tolerance(y))


def stereo_loss(x, y, sr):
    """Find a near-total channel loss only where independent stereo existed."""
    if x.shape[1] != 2:
        return None

    def channels(a):
        left, right = np.einsum('ij,ij->j',a,a,dtype=float)
        if not min(left,right):
            return 0.,0.
        cross = np.einsum('i,i->',a[:,0],a[:,1],dtype=float)
        # A panned mono source has unequal levels but no independent channel.
        independence = math.sqrt(max(0.,1-cross*cross/(left*right)))
        return math.sqrt(min(left,right)/max(left,right)), independence

    floor = rms(x)*10**(-35/20)
    for i in range(0,len(x),sr):
        a, b = x[i:i+sr], y[i:i+sr]
        if len(a) < sr//10 or rms(a) < floor or not rms(b):
            continue
        balance, width = channels(a)
        if min(balance,width) < .03:
            continue
        out_balance, out_width = channels(b)
        if out_balance < .001:
            issue = '一侧声道接近静音'
        elif out_width < .001*width:
            issue = '左右声道几乎只剩同一信号，核对单边复制或单声道折叠'
        else:
            continue
        return dict(start_s=i/sr,end_s=(i+len(a))/sr,issue=issue,
                    input_independent_db=level(width),output_independent_db=level(out_width),
                    output_balance_db=level(out_balance))
    return None


def _lag(a,b,scale):
    """One shared offset across both channels, with fixed-energy normalization."""
    scores = sum(signal.correlate(b[:,i],a[:,i],method='fft') for i in range(a.shape[1]))
    index = int(np.argmax(abs(scores)))
    return index-len(a)+1, float(abs(scores[index]))/scale


def coverage(x, y, sr):
    """Check the active timeline against a typical trim, not a peak or one loud edit."""
    def dot(a, b):
        return float(np.einsum('ij,ij->',a,b,dtype=float))

    windows = []
    for first in range(0,len(x),sr):
        a, b = x[first:first+sr], y[first:first+sr]
        if len(a) >= sr//10 or not windows:
            windows.append((first, rms(a), rms(b), dot(a,b)/a.size))
    peak = max(w[1] for w in windows)
    floor = peak*10**(-35/20)
    active = [w for w in windows if w[1] >= floor and w[1] > 0]
    if not active:
        raise ValueError('缺少可核对的有声段')
    # Fitting the whole song to one gain would spread a short loud edit
    # across the untouched windows. The median is robust to those edits.
    gain = float(np.median([xy/(ra*ra) for _,ra,rb,xy in active]))
    changed, untouched, unrelated = [], [], []
    probe_lag = 0
    phase_check = None
    for first, ra, rb, xy in active:
        if not rb:
            raise ValueError(f'{first/sr:g} 秒附近有声段变为静音，请复核漏导或截断')
        residual = math.sqrt(max(0.,rb*rb+gain*gain*ra*ra-2*gain*xy))
        (changed if residual > rb*10**(-50/20) else untouched).append(first)
        zero = xy/(ra*rb)
        if zero >= .999999:
            continue
        # Use both channels. A change in the relative gains of two bass
        # parts can move the peak of the correlation in one channel only.
        a, b = x[first:first+sr], y[first:first+sr]
        lag, best = _lag(a,b,a.size*ra*rb)
        exact_shift = False
        if lag and best > .98:
            # At low frequencies even a real one-sample delay is highly
            # correlated at zero. Check for an exact shifted copy on overlap.
            u, v = (a[:-lag],b[lag:]) if lag > 0 else (a[-lag:],b[:lag])
            energy = dot(u,u)*dot(v,v)
            exact_shift = energy > 0 and dot(u,v)**2 > (1-1e-10)*energy
        suspect = lag and best >= .6 and abs(zero) < .98*best
        if not exact_shift and (suspect or zero < .1):
            # A dominant bass phase rotation (EQ, or a changed balance) can
            # imitate latency. Recheck timing against faster features.
            da, db = np.diff(a,axis=0), np.diff(b,axis=0)
            scale = math.sqrt(dot(da,da)*dot(db,db))
            if scale:
                fast_lag, fast_peak = _lag(da,db,scale)
                fast_zero = dot(da,db)/scale
                if fast_zero > .6 and fast_lag == 0:
                    if phase_check is None:
                        phase_check = first/sr
                    continue
                if fast_lag and fast_peak >= .6 and abs(fast_zero) < .98*fast_peak:
                    lag, suspect = fast_lag, True
        if exact_shift or suspect:
            raise ValueError(f'{first/sr:g} 秒附近导出存在约 {lag} 采样的未确认错位，先检查延迟补偿')
        if zero < .1:
            unrelated.append(first)
        if ra == peak:
            probe_lag = lag
    if unrelated and (len(unrelated) == len(active) or
                      any(b-a == sr for a,b in zip(unrelated,unrelated[1:]))):
        raise ValueError(f'{unrelated[0]/sr:g} 秒附近两版相关过低，核对同一导出、极性与旁路')
    local = len(active) >= 8 and 4*len(changed) < len(active)
    return dict(lag_probe_samples=probe_lag, coverage=dict(
        window_s=1, active_windows=len(active), changed_windows=len(changed),
        median_scalar=gain, local_only=local, phase_check_s=phase_check,
        first_changed_s=changed[0]/sr if changed else None,
        last_changed_end_s=min(len(x),changed[-1]+sr)/sr if changed else None,
        recheck_s=untouched[len(untouched)//2]/sr if untouched else None))


def bands(x, sr):
    """Relative power in broad bands on full 100 ms Hann windows."""
    step = sr//10
    count = len(x)//step
    frames = x[:count*step].reshape(count,step,-1)
    s = np.fft.rfft(frames*np.hanning(step)[None,:,None],axis=1)
    power = np.sum(abs(s)**2,axis=(0,2))
    edges = (20,120,500,2000,7000,20000)
    return {f'{a}-{b}':level(np.sqrt(power[a//10:b//10].sum()/max(1e-18,power.sum())))
            for a,b in zip(edges,edges[1:])}


def sections(x, y, sr, *, spectral=False):
    """Skip silent spans, preserve absolute positions. The final block can be short."""
    if x.shape != y.shape or not len(x):
        raise ValueError('两版需同轴等长')
    result = []
    step = sr*8
    for start in range(0,len(x),step):
        a, b = x[start:start+step], y[start:start+step]
        ra, rb = rms(a), rms(b)
        if max(ra,rb) < 1e-6:
            continue
        rec = dict(start_s=start/sr, end_s=(start+len(a))/sr,
                   before_rms_dbfs=level(ra), after_rms_dbfs=level(rb),
                   delta_dbfs=level(rms(a-b)))
        if min(ra,rb) > 1e-8:
            rec.update(rms_shift_db=level(rb/ra),
                       crest_shift_db=round(level(np.max(abs(b))/rb)-level(np.max(abs(a))/ra),4))
            if spectral and len(a) >= sr//10:
                left, right = bands(a,sr), bands(b,sr)
                rec['relative_band_shift_db'] = {k:round(right[k]-v,4) for k,v in left.items()
                                                 if min(v,right[k]) >= -32}
        result.append(rec)
    return result


def master_check(x,y,sr):
    """Ignore a constant trim. Look for changes in dynamics or tonal balance."""
    spans = sections(x,y,sr,spectral=True)
    if min(rms(x),rms(y)) < 1e-9:
        raise ValueError('无可供比较的有效母带信号')
    shift = level(rms(y)/rms(x))
    highest = max((r['before_rms_dbfs'] for r in spans),default=-180)
    active = [r for r in spans if r['before_rms_dbfs'] > highest-35 and 'rms_shift_db' in r]
    strongest = (0.,0.)
    for first in range(0,len(x),sr//10):
        a, b = x[first:first+sr//10], y[first:first+sr//10]
        ra, rb = rms(a), rms(b)
        if min(ra,rb) <= 1e-9 or level(ra) < highest-30 or level(rb)-shift < highest-30:
            continue
        move = level(rb/ra)-shift
        if abs(move) > abs(strongest[0]):
            strongest = move, first/sr
    crest = max((abs(r['crest_shift_db']) for r in active),default=0)
    band = max((abs(v) for r in active for v in r.get('relative_band_shift_db',{}).values()),default=0)
    stereo = stereo_loss(x,y,sr)
    # This asks for a review of an unresolved null, never for a louder master.
    return dict(sections=spans,rms_shift_db=shift,
                largest_local_move_db=round(strongest[0],4), listen_s=strongest[1],
                peak_crest_shift_db=crest,peak_band_shift_db=band,
                stereo=stereo,review=bool(stereo) or max(crest,band,abs(strongest[0])) < .1)
