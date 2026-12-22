"""Local evidence, without per-hit warping or inference of MIDI performance."""
import numpy as np
from scipy import signal, ndimage
from timbre import _pitch
from listen_score import position


def stamp(score,t):
    return dict(time=round(float(t),6),position=position(score,float(t)))


def band(x,sr,lo,hi):
    hi = min(hi,.48*sr)
    return signal.sosfilt(signal.butter(4,[min(lo,hi*.7),hi],fs=sr,btype='bandpass',output='sos'),x,axis=0)


def env(y,sr,smooth):
    # Aggregate channel powers (mono sum may cancel a source).
    starts = np.arange(0,len(y),max(1,round(sr/1000)))
    p = np.add.reduceat(np.mean(y*y,axis=1),starts)/np.diff(np.r_[starts,len(y)])
    tick = max(1,round(sr/1000))/sr
    return np.sqrt(np.maximum(0.,ndimage.uniform_filter1d(p,max(1,round(smooth/tick))))),tick


def attacks(y,sr,beat,low=False):
    smooth = .026 if low else .004
    e,dt = env(y,sr,smooth)
    if e.max() < 1.e-6:
        return []
    # Rise over a local valley. Attack times are read on the original envelope,
    # not the peak of a cross correlation between performances.
    gap = max(1,round(np.clip(beat*(.28 if low else .14),.044,.22)/dt))
    radius = max(1,round((.065 if low else .015)/dt))
    rise = e - ndimage.minimum_filter1d(e,size=radius+1,origin=radius//2,mode='constant')
    peaks = signal.find_peaks(np.r_[0.,rise,0.],distance=gap,
                              height=max(.06*rise.max(),e.max()*.04))[0]-1
    out=[]
    for i in peaks:
        pre=max(0,i-radius)
        floor=e[pre:i+1].min() if pre else 0.
        if floor>e[i]*.66:
            continue
        j=int(i)
        while j>pre and e[j-1]>floor+.16*(e[i]-floor):
            j-=1
        if not low:
            j+=round(smooth*.35/dt)
        out.append((min(j,len(e)-1)*dt,float(e[i])))
    return out


def hits(x,sr,role,beat,stem):
    if role=='bass':
        y=band(x,sr,30,255)
    elif stem:
        y=x
    elif role=='snare':
        y=band(x,sr,680,min(3700,.24*sr))
    else:
        y=band(x,sr,min(.32*sr,6100),16500)
    # Suppress filter leakage from an unrelated, much louder band.
    if not stem and np.sum(y*y)<1e-5*np.sum(x*x):
        return []
    found=attacks(y,sr,beat,role=='bass')
    if not found:
        return []
    floor=max(v for _,v in found)*(.35 if role=='snare' and not stem else .105)
    starts=[t for t,v in found if v>=floor]
    if role=='bass':
        e,step=env(y,sr,.028)
    out=[]
    for i,t in enumerate(starts):
        end=starts[i+1] if i+1<len(starts) else len(x)/sr
        if role=='bass':
            seg=e[round(t/step):round(end/step)]
            if len(seg)<3:
                continue
            level=float(np.percentile(seg,85))
            active=np.where(seg>=max(1e-7,.24*level))[0]
            if not len(active):
                continue
            release=np.where(seg>=max(1e-7,.72*level))[0]
            dur=1000*(active[-1]+1)*step
            out.append(dict(t=t,ms=round(float(dur),3),end=t+dur*.001,
                release_ms=round(float((active[-1]-release[-1])*1000*step),3) if len(release) else None,
                censored=bool(active[-1]>=len(seg)-2)))
        else:
            j=round(t*sr)
            seg=y[j:j+round(sr*np.clip(beat*.065,.014,.05))]
            if len(seg) and (stem or np.mean(seg**2)>1e-5*np.mean(x[j:j+len(seg)]**2)):
                out.append(dict(t=t,db=round(10*np.log10(float(np.mean(seg**2))+1e-14),4)))
    return out


def texture(x,sr,start,score):
    # A high, diffuse noise floor that persists through rests is a review cue.
    # Never decide authorship, denoise a file or delete bow changes here.
    block=max(16,round(.046*sr))
    freq=np.fft.rfftfreq(block,1/sr)
    high=(freq>=min(3800,sr*.245)) & (freq<min(15000,sr*.46))
    win=np.hanning(block)[:,None]
    rows=[]
    for n in range(0,len(x)-block+1,block//2):
        p=np.mean(abs(np.fft.rfft(x[n:n+block]*win,axis=0))**2,axis=1)
        p*=2/(block*(win**2).sum())
        sub=p[high]
        flat=np.exp(np.log(sub+1e-18).mean())/(sub.mean()+1e-18)
        floor=10*np.log10(sub.sum()+1e-16)
        body=10*np.log10(p[~high].sum()+1e-16)
        rows.append((n/sr,float(flat),float(floor),float(body)))
    if not rows:
        return dict(status='insufficient',windows=0)
    time,flat,level,body=np.array(rows).T
    wide=(flat>.32)&(level>max(-80,body.max()-56))
    sustained=ndimage.uniform_filter1d(wide.astype(float),min(len(wide),11),mode='constant')>.75
    quiet=body<body.max()-28
    spills=bool(np.any(quiet & sustained))
    spans=[]
    transients=[]
    for lo,hi in np.flatnonzero(np.diff(np.r_[0,sustained,0])).reshape(-1,2):
        # A snare's noisy decay is broadband too. Preserve short decays as
        # separate transients instead of advising removal as a noise bed.
        width=max(1,(hi-lo)//3)
        fall=float(np.median(level[lo:lo+width])-np.median(level[hi-width:hi]))
        if time[hi-1]-time[lo]<.38 and fall>6:
            transients.append(dict(**stamp(score,start+time[lo]),fall_db=round(fall,2)))
            continue
        spans.append(dict(**stamp(score,start+time[lo]),end=round(start+time[hi-1]+block/sr,6),
                          floor_dbfs=round(float(np.median(level[lo:hi])),2)))
    return dict(status='check_broadband' if spans else 'no_persistent_evidence',windows=len(rows),
                high_band_hz=[round(float(freq[high][0])),round(float(freq[high][-1]))],
                diffuse_fraction=round(float(wide.mean()),4),continues_in_quiet=spills,spans=spans,
                decaying_transients=transients,
                scope='持续高频平坦能量提示，镲片、空气感、弓毛和残响也可能命中。不能鉴定 AI 来源。')


def overview(x,sr,start,score,beat):
    # Local pitch candidates and energy/colour discontinuities for re-listening.
    size=round(np.clip(.2*beat,.078,.145)*sr)
    rows=[]
    for j in range(0,len(x)-size+1,max(1,size//2)):
        win=x[j:j+size]
        if abs(win).max()<1e-6:
            continue
        hz,q=_pitch(win.T,sr)
        p=np.mean(abs(np.fft.rfft(win*np.hanning(size)[:,None],axis=0))**2,axis=1)
        rows.append(dict(**stamp(score,start+(j+size/2)/sr),
                         f0_candidate_hz=round(hz,2) if hz else None,periodicity=round(q,3),
                         dbfs=round(float(10*np.log10(np.mean(win**2)+1.e-16)),2),
                         centroid_hz=round(float(p@np.fft.rfftfreq(size,1/sr)/max(p.sum(),1.e-12)),2)))
    edges=[]
    for i in range(1,len(rows)):
        a,b=rows[i-1:i+1]
        jump=abs(b['dbfs']-a['dbfs'])/10+abs(b['centroid_hz']-a['centroid_hz'])/2000
        if jump>1 or b['time']-a['time']>size/sr:
            edges.append((jump,b))
    selected=[]
    for _,event in sorted(edges,key=lambda p:-p[0]):
        if all(abs(t['time']-event['time'])>beat*1.5 for t in selected):
            selected.append(event)
        if len(selected)>=10:
            break
    return dict(trajectory=rows,boundary_candidates=sorted(selected,key=lambda r:r['time']),
                scope='周期与能量突变仅作候选，复音、八度和底鼓可能混淆。')


def change(role,aa,bb,offset,beat,stem):
    pairs=[]
    last=-1
    for a in aa:
        nearby=[(abs(b['t']-a['t']-offset),i,b) for i,b in enumerate(bb) if i>last]
        if not nearby:
            break
        d,i,b=min(nearby)
        if d>min(.125,beat*.24):
            continue
        last=i
        if role=='snare':
            delta=1000*(b['t']-a['t']-offset)
        elif role=='hat':
            delta=b['db']-a['db']
        else:
            delta=b['ms']-a['ms']
        pairs.append(dict(a=a['t'],b=b['t'],value=round(delta,4)))
    if not pairs:
        return None
    v=np.array([p['value'] for p in pairs])
    if role=='hat':
        if len(pairs)<4:
            return None
        def contrast(events,key):
            levels={r['t']:r['db'] for r in events}
            vals=np.array([levels[p[key]] for p in pairs])
            return abs(np.median(vals[::2])-np.median(vals[1::2]))
        value=contrast(bb,'b')-contrast(aa,'a')
        if abs(value)<(.06 if stem else .65):
            return None
    elif role=='snare':
        value=np.median(v)
        if abs(value)<(1.5 if stem else 3) or not stem and (len(v)<2 or np.mean(v*np.sign(value)>2)<.6):
            return None
    else:
        value=np.median(v)
        if abs(value)<(3 if stem else 13) or (not stem and len(v)<2):
            return None
    return dict(role=role,value=round(float(value),4),unit='dB' if role=='hat' else 'ms',events=pairs)


def low_occupancy(a,b,starts,offset,beat):
    """Count active milliseconds between common boundaries across several relative thresholds.

    A moving snare can change the last crossing or split an attack. Never shift
    boundaries independently in the two versions, or infer key durations.
    """
    def contour(track):
        sr=track['meta']['sample_rate']
        e,dt=env(band(track['audio'],sr,32,161),sr,np.clip(beat*.07,.028,.055))
        scale=float(np.percentile(e,91))
        return e,dt,scale
    x,dx,px=contour(a)
    y,dy,py=contour(b)
    left=max(0.,-offset)
    right=min(len(x)*dx,len(y)*dy-offset)
    if min(px,py)<1e-5 or right-left<.20:
        return None
    origin=a['meta']['start_s']
    boundaries=[left]+[r['t']-origin for r in starts if left+.04<r['t']-origin<right-.04]+[right]
    levels=np.array([.24,.32,.4,.5,.6])
    rows=[]
    for i,j in zip(boundaries,boundaries[1:]):
        aa=x[round(i/dx):round(j/dx)]
        bb=y[round((i+offset)/dy):round((j+offset)/dy)]
        active_a=(aa[:,None]>px*levels).sum(axis=0)*dx*1000
        active_b=(bb[:,None]>py*levels).sum(axis=0)*dy*1000
        rows.append(active_b-active_a)
    delta=np.sum(rows,axis=0)
    total=float(np.median(delta))
    if abs(total)<max(24,18*(right-left)) or np.sum(np.sign(total)*delta>10)<3:
        return None
    events=[dict(a=round(origin+t,6),b=round(b['meta']['start_s']+t+offset,6),
                 value=round(float(np.median(row)),2)) for t,row in zip(boundaries,rows)]
    return dict(role='bass',value=round(total,2),unit='ms',events=events,
                metric='公共区间低频活跃总时长差，多门限中位数，非单音门长',
                threshold_ratios=levels.tolist(),deltas_ms=delta.round(2).tolist())

