"""Listen for changed sustained pitches in two aligned, isolated chord tracks.

Estimates are made independently of the MIDI. Report spectral evidence on a
key, never infer a definite played note from a harmonic peak.
"""
import numpy as np
from scipy.signal import find_peaks

import listen_io

RATE=12000
HOP=600
SIZE=3360
FFT=8192


def prepare(x,sr):
    if not len(x) or len(x) < .4*sr or not np.isfinite(x).all():
        raise ValueError('比较持续和声需至少 400 ms 的有效同轴录音')
    y=np.asarray(x,dtype=float).reshape(len(x),-1)
    if y.shape[1] not in (1,2):
        raise ValueError('仅支持单声道或立体声')
    return listen_io.resample(y-y.mean(axis=0),sr,RATE)


def peaks(y):
    # A salience is relative to this frame, with a floor tied to the whole
    # phrase. Keep channel power separate until after the Fourier transform.
    windows=np.lib.stride_tricks.sliding_window_view(y,SIZE,axis=0)[::HOP]
    win=np.hanning(SIZE)
    out=np.zeros((len(windows),128))
    for start in range(0,len(windows),48):
        frames=windows[start:start+48]*win
        spectra=np.sqrt(np.sum(abs(np.fft.rfft(frames,n=FFT))**2,axis=1))
        for j,mag in enumerate(spectra):
            i=find_peaks(mag,height=.02*mag.max())[0]
            i=i[(i>33)&(i<1300)]
            if not len(i):
                continue
            # Three-bin interpolation avoids assigning a low fundamental
            # by the nearest FFT bin alone.
            left,top,right=mag[i-1],mag[i],mag[i+1]
            frac=.5*(right-left)/np.maximum(2*top-left-right,1e-15)
            key=69+12*np.log2((i+frac)*RATE/FFT/440)
            nearest=np.rint(key).astype(int)
            use=np.abs(key-nearest)<.36
            np.maximum.at(out[start+j],nearest[use],top[use])
    return out/np.maximum(out.max(axis=1,keepdims=True),max(1e-9,out.max()*.12))


def distinct(x):
    # Second to eighth partials of lower tones are ambiguous. Avoid
    # claiming an octave doubling solely on the basis of the upper peak.
    support=x.copy()
    for interval in (12,19,24,28,31,34,36):
        lower=x[:,:-interval]
        support[:,interval:] *= lower < np.maximum(.09,.32*x[:,interval:])
    return support


def compare(ref,take,sr,start=0.):
    if len(ref)!=len(take):
        raise ValueError('持续和声比较需同轴等长选段')
    a,b=(peaks(prepare(x,sr)) for x in (ref,take))
    result=[]
    for side,own,other in [('reference',a,b),('render',b,a)]:
        power=distinct(own)
        for k in range(36,91):
            match=(power[:,k]>.155)&(other[:,k]<.23*own[:,k])&(other[:,k]<.125)
            mask=np.diff(np.r_[False,match,False].astype(int))
            for i,j in zip(np.flatnonzero(mask==1),np.flatnonzero(mask==-1)):
                if j-i < 4:
                    continue
                result.append(dict(start_s=round(start+(i*HOP+SIZE/2)/RATE,5),
                                   end_s=round(start+(j*HOP+SIZE/2)/RATE,5),
                                   key=k,side=side,strength=round(float(np.median(power[i:j,k])),3)))
    return sorted(result,key=lambda r:(r['start_s'],r['key']))


def excerpts(clips,start,diff,out):
    """Match each whole excerpt once, keeping movement within each phrase."""
    from audition import write, SR
    rms=[np.sqrt(np.mean(clip**2)) for clip,_ in clips]
    target=min(.085,*(.8*v/max(np.max(abs(c)),1e-9) for v,(c,_) in zip(rms,clips)))
    if target<=1e-9:
        return []
    centers=[]
    for cue in sorted(diff,key=lambda c:-c['strength']):
        t=cue['focus_s']-start
        if all(abs(t-other)>2 for other in centers):
            centers.append(t)
        if len(centers)==3:
            break
    duration=min(len(x)/sr for x,sr in clips)
    result=[]
    for j,t in enumerate(sorted(centers) or [duration/2]):
        lo=max(0.,min(t-1.5,duration-3.))
        hi=min(duration,lo+3.)
        pair=[]
        for (clip,rate),v in zip(clips,rms):
            x=listen_io.stereo(clip[round(lo*rate):round(hi*rate)],rate)*(target/v)
            fade=np.linspace(0.,1.,round(.01*SR))[:,None]
            x[:len(fade)]*=fade
            x[-len(fade):]*=fade[::-1]
            pair.append(x)
        name=f'chord-{j+1:02d}.wav'
        y=np.concatenate([pair[0],np.zeros((round(.45*SR),2)),pair[1]])
        write(out/name,y*min(1.,.95/max(np.max(abs(y)),1e-9)))
        result.append(dict(file=name,start_s=start+lo,end_s=start+hi))
    return result
