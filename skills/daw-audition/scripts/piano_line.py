"""Attack-first analysis of an isolated single piano line. No score input."""
import math

import numpy as np
from scipy.ndimage import maximum_filter1d
from scipy.signal import find_peaks

import listen_io


SR = 12000
HOP = 60
SOFT = .014


def attacks(x):
    """Spectral rises above the preceding 25–75 ms, in 5 ms steps."""
    n = 480
    w = np.hanning(n)
    padded = np.pad(x, ((n//2+5*HOP,n//2),(0,0)))
    windows = np.lib.stride_tricks.sliding_window_view(padded,n,axis=0)[::HOP]
    rows = []
    for first in range(0,len(windows),500):
        z = np.fft.rfft(windows[first:first+500]*w,axis=-1)
        rows.append(np.sqrt(np.sum(abs(z[:,:,1:])**2,axis=1)))
    mag = np.concatenate(rows)
    # A low string can beat several times during a note. Compare with
    # recent maxima, not just one frame that could lie in a trough.
    tail = maximum_filter1d(mag[:-5], size=11, axis=0, origin=5, mode='constant')
    diff = np.maximum(mag[5:]-tail,0.)
    rise = np.sum(diff**.8,axis=1)
    # Relative change rescues a soft key over a long decay. Retain a
    # magnitude term so that changes near the noise floor count less.
    floor = max(1e-12, .0005*mag.max())
    contrast = np.sum(np.log1p(diff/(tail+floor)),axis=1)
    flux = np.sqrt(rise*contrast)
    peaks = find_peaks(np.r_[0.,flux,0.],distance=14,
                       prominence=.004*flux.max(),height=.005*flux.max())[0]-1
    selected = []
    top = flux.max()
    min_rise = .015*rise.max()
    # Screen very small peaks before allowing them to cut a neighbouring
    # note short. Work backwards to keep the next attack out of the fit.
    end = len(x)
    for p in reversed(peaks):
        background = np.median(flux[max(0,p-12):p+1])
        if rise[p] < min_rise or (flux[p] < .08*top and flux[p] < 3*background):
            continue
        t = max(0,(int(p)-2)*HOP)
        if flux[p] < SOFT*top:
            if flux[p] < 4*background or salience(x,t,end,soft=True) is None:
                continue
        selected.append(p)
        end = t
    return selected[::-1], flux


def salience(x, t, last, *, soft=False):
    """Compare early partials with the spectrum immediately before the hammer."""
    size = min(int(.145*SR),last-t)
    if size < .055*SR:
        return None
    window = np.hanning(size)[:,None]
    fft = 8192
    def spectrum(frame):
        return np.sqrt(np.sum(abs(np.fft.rfft(frame*window,n=fft,axis=0))**2,axis=1))
    after = spectrum(x[t:t+size])
    before = x[max(0,t-size):t]
    previous = spectrum(np.pad(before,((size-len(before),0),(0,0))))
    if soft and np.dot(previous,after) > .9*np.linalg.norm(previous)*np.linalg.norm(after):
        return None
    # Keep some of the sounding spectrum to retain a softer repetition of
    # the same key when only one or two partials exceed the previous note.
    mag = np.maximum(.12*after,after-.8*previous)
    bins = np.fft.rfftfreq(fft,1/SR)
    if not mag.max()>1e-10:
        return None
    # A new pitched component should explain a substantial share of the
    # energy change. Narrow peaks only; diffuse attacks are not notes.
    peaks = find_peaks(mag,height=.045*mag.max(),distance=max(1,round(fft/size)))[0]
    peaks = peaks[(bins[peaks]>=24)&(bins[peaks]<=5400)]
    if not len(peaks) or len(peaks)>80:
        return None
    partials = bins[peaks]
    weight = mag[peaks]
    # Stiff strings stretch the upper partials. Fit one stiffness across
    # each whole candidate rather than widening the tolerance for all keys.
    keys = np.repeat(np.arange(21,109),4)
    stiffness = np.tile([0.,.00015,.0004,.0008],88)[:,None]
    centers = 440.*2**((keys[:,None]-69)/12.)
    ratio2 = (partials/centers)**2
    # Invert (f_n/f_1)^2 = n^2 * (1 + B*(n^2-1)), also valid at B=0.
    z = 1-stiffness
    order = np.rint(np.sqrt(2*ratio2/(z+np.sqrt(z*z+4*stiffness*ratio2))))
    hz = np.maximum(1,order)*centers*np.sqrt(1+stiffness*(order**2-1))
    width = np.maximum(2.5, hz*.014)
    mask=(order>=1)&(order<=16)
    closeness = np.exp(-.5*((partials-hz)/width)**2)*mask
    # A strong second partial is not sufficient evidence for the octave.
    # Check how much of the other harmonic energy it leaves unexplained.
    explained = (closeness*weight**2).sum(axis=1)/np.sum(weight**2)
    scores = (closeness * weight / np.maximum(1,order)**.28).sum(axis=1) * explained
    idx = int(np.argmax(scores))
    support = float(explained[idx])
    if support<.43:
        return None
    supported = order[idx,closeness[idx]>.4]
    if not np.any(supported <= 3):
        return None
    if soft:
        clear = (closeness[idx]>.5) & (weight>.12*weight.max())
        if support < .65 or len(np.unique(order[idx,clear])) < 3:
            return None
    key = int(keys[idx])
    first = int(np.argmax(closeness[idx]*weight))
    cents = 1200*math.log2(partials[first]/hz[idx,first])
    return dict(key=key,cents=round(cents,1),support=round(support,3),
                weak=not bool(np.any((order[idx]==1)&(closeness[idx]>.4))))


def trace(x, sr, start=0.):
    x=np.asarray(x,dtype=float)
    if (x.ndim not in (1,2) or (x.ndim==2 and x.shape[1] not in (1,2))
            or not np.isfinite(x).all() or len(x)<sr*.1):
        raise ValueError('请提供至少 100 ms 的单声道或双声道钢琴单线')
    x=x.reshape(len(x),-1)
    audio=listen_io.resample(x-x.mean(axis=0),sr,SR)
    peaks,flux=attacks(audio)
    events,cautions,gaps=[],[],[]
    def time(i):
        return round(start+i/SR,6)
    rise=[max(0,(int(i)-2)*HOP) for i in peaks]
    baseline=flux.max()
    for idx,t in enumerate(rise):
        end=rise[idx+1] if idx+1<len(rise) else len(audio)
        pick=salience(audio,t,end)
        if pick is None:
            if flux[peaks[idx]]>.12*baseline:
                gaps.append([time(t),time(min(t+SR//10,end))])
            continue
        # Temporary lengths only. Pedal and room tails need independent review.
        frame=audio[t:end]
        rms=np.sqrt(np.mean(frame[:len(frame)//HOP*HOP].reshape(-1,HOP*audio.shape[1])**2,axis=1))
        active=np.flatnonzero(rms>max(1e-10,.1*rms.max()))
        if not len(active):
            continue
        stop=min(end,t+(int(active[-1])+1)*HOP)
        if pick.pop('weak'):
            cautions.append(dict(time=time(t),off=time(stop),kind='weak_fundamental'))
        if pick['support']<.68 or flux[peaks[idx]] < SOFT*baseline:
            cautions.append(dict(time=time(t),off=time(stop),kind='partial_overlap'))
        events.append(dict(**pick,time=time(t),off=time(stop),length_estimated=True))
    return dict(events=events,uncertain_s=gaps,cautions=cautions,mode='piano_line')
