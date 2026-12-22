"""Locate audible differences between two already aligned stereo mixes."""
import argparse
import json
import math
from pathlib import Path
import subprocess
import sys
from typing import NamedTuple

import numpy as np
from scipy.signal import resample_poly

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audition import SR, decode, write
from listen_events import attacks, band, env


def db(value):
    return 10 * math.log10(max(1e-15, value))


class Hit(NamedTuple):
    time: float
    strength: float
    rise: float
    peak: float
    other_peak: float
    other_rise: float


def transients(y,rate,low):
    """Probe quiet phrases locally, retaining context around each second."""
    contour,dt = env(y,rate,.026 if low else .004)
    events = []
    margin = rate//4
    hop = round(dt*rate)
    for i in range(0,len(y),rate):
        start = max(0,i-margin)//hop*hop
        segment = y[start:i+rate+margin]
        for t,v in attacks(segment,rate,.5,low=low):
            sample = start+round(t*rate)
            if i <= sample < i+rate:
                events.append((sample/rate,v))
    return events,contour,dt


def evidence(events,own,other,dt,low,x,offset):
    """At each candidate check the rise and the *same clock* in both takes."""
    radius = round((.065 if low else .030)/dt)
    for t,v in events:
        # Compare with the surrounding full mix, not a loud chorus elsewhere.
        local = x[max(0,round((t-.030)*SR)):round((t+.030)*SR)]
        if v**2 <= .002*np.mean(local.astype(float)**2):
            continue
        i = round(t/dt)
        # The detector timestamps the foot, not the peak, of a smoothed rise.
        left = max(0,i-round((.008 if low else .002)/dt))
        right = min(len(own),i+round((.020 if low else .012)/dt)+1)
        def probe(contour):
            before = contour[max(0,left-radius):left]
            peak = float(contour[left:right].max())
            floor = float(np.median(before)) if len(before) else peak
            return peak,db(peak**2)-db(floor**2)
        peak,rise = probe(own)
        other_peak,other_rise = probe(other)
        yield Hit(t+offset,v,rise,peak,other_peak,other_rise)


def measure(x):
    """One 200 ms spectrum every 100 ms. Pool channel powers, not waveforms."""
    sr = SR // 4
    audio = resample_poly(x.astype(float), 1, 4, axis=0)
    half = round(.1 * sr)
    window = np.hanning(2*half)[:, None]
    padded = np.pad(audio, ((half,half),(0,0)))
    bins = np.fft.rfftfreq(8192,1/sr)
    lo = (bins>=35) & (bins<160)
    mid = (bins>=165) & (bins<2400)
    midi = 69 + 12*np.log2(bins[mid]/440)
    lower = np.floor(midi).astype(int)
    part = midi-lower
    rows = []
    for i in range(math.ceil(len(x)*10/SR)):
        j = min(len(audio)-1,round((i+.5)*.1*sr))
        frame = padded[j:j+2*half]
        power = (abs(np.fft.rfft((frame-frame.mean(axis=0))*window,8192,axis=0))**2).mean(axis=1)
        power *= 2/(8192 * np.sum(window**2))
        bass = power[lo]
        hz = bins[lo][np.argmax(bass)]
        focused = bass[abs(bins[lo]-hz)<8].sum() > .64*bass.sum()
        # Fold peaks into 12 soft pitch classes. A diffuse spectrum supplies
        # little pitch evidence, even if one bin happens to be strongest.
        p = power[mid]
        peaks = np.r_[False, (p[1:-1]>p[:-2]) & (p[1:-1]>=p[2:]), False]
        weights = np.sqrt(np.where(peaks & (p>.015*p.max()),p,0.))
        chroma = (np.bincount(lower%12,weights*(1-part),minlength=12)
                  + np.bincount((lower+1)%12,weights*part,minlength=12))
        chroma /= max(1e-20,chroma.sum())
        pitched = chroma.max()>.19 and p.max()>.015*p.sum()
        section = x[i*(SR//10):(i+1)*(SR//10)]
        level = float(np.mean(section.astype(float)**2))
        rows.append((level,float(bass.sum()),float(hz) if focused else None,
                     chroma if pitched else None,float(p.sum())))
    pulses = {}
    for name,low,high,source,rate in [('low',35,160,audio,sr),('mid_high',680,15000,x,SR)]:
        y = band(source,rate,low,high)
        pulses[name] = transients(y,rate,name=='low')
    return rows,pulses


def read(path_a,path_b,start,seconds):
    """Decode bounded chunks. Do not stretch or truncate to hide a mismatch."""
    rows, pulses = [[],[]], [{},{}]
    energy, peaks = np.zeros(2), np.zeros(2)
    count = 0
    limit = round(seconds*SR) if seconds is not None else None
    while limit is None or count < limit:
        n = min(30*SR,limit-count) if limit is not None else 30*SR
        block = [decode(f,n/SR,start+count/SR) for f in (path_a,path_b)]
        size = min(map(len,block))
        if abs(len(block[0])-len(block[1])) > 1 or limit is not None and size < n-1:
            raise ValueError('选段长度不同或超过文件末尾，请先对齐再指定共同的 --start 和 --seconds')
        if not size:
            break
        envelopes = []
        for k,z in enumerate(block):
            x = z[:size]
            if not np.isfinite(x).all():
                raise ValueError('音频含非有限样本')
            energy[k] += np.sum(x.astype(float)**2)/2
            peaks[k] = max(peaks[k],np.max(abs(x)))
            points,hits = measure(x)
            rows[k].extend(points)
            envelopes.append(hits)
        for k,hits in enumerate(envelopes):
            for name,(events,own,dt) in hits.items():
                other = envelopes[1-k][name][1]
                checked = evidence(events,own,other,dt,name=='low',block[k][:size],count/SR)
                pulses[k].setdefault(name,[]).extend(checked)
        count += size
        if size != n:
            break
    if count < SR or np.min(peaks)<1e-5 or np.min(energy)<=0:
        raise ValueError('两版各需至少一秒且有实际声音')
    return rows,pulses,energy/count,peaks,count


def pair_hits(a,b,power=None):
    """Preserve order. Don't let a stray hit steal a closer neighbour."""
    def prefer_next(earlier,later,k):
        if len(earlier)<2:
            return False
        first,second = earlier[:2]
        distance = abs(second[0]-later[0])
        if distance>.1000001:
            return False
        if power is not None and min(distance,abs(first[0]-later[0]))>=.022:
            # If one of two neighbours already rises at the same instant
            # in both takes, reserve it even if one peak detector missed it.
            def shared(h):
                lead = db(h.peak**2/power[k])-db(h.other_peak**2/power[1-k])
                return h.other_rise>=3 and abs(lead)<3
            if shared(first)!=shared(second):
                return shared(first)
        return distance<abs(first[0]-later[0])

    i = j = 0
    while i<len(a) and j<len(b):
        delta = b[j][0]-a[i][0]
        if delta>.1000001 or delta>0 and prefer_next(a[i:i+2],b[j],0):
            yield a[i],None
            i += 1
        elif delta<-.1000001 or delta<0 and prefer_next(b[j:j+2],a[i],1):
            yield None,b[j]
            j += 1
        else:
            if (power is not None and min(a[i].rise,b[j].rise)<=0
                    and max(a[i].rise,b[j].rise)>=3):
                # A decline on one side cannot establish the timing of a
                # clear rise on the other. Keep both observations for review.
                yield a[i],None
                yield None,b[j]
            else:
                yield a[i],b[j]
            i += 1
            j += 1
    for hit in a[i:]:
        yield hit,None
    for hit in b[j:]:
        yield None,hit


def compare(rows,pulses,power,start,duration):
    windows = [dict(start_s=round(start+i,4),end_s=round(start+min(duration,i+1),4),
                    cues={},bass_frames=0,pitch_frames=0,energy=0.) for i in range(math.ceil(duration))]
    ranks = [{} for _ in windows]
    def cue(t,name,priority,**detail):
        i = min(len(windows)-1,int(t))
        if priority >= 1 and priority > ranks[i].get(name,0):
            ranks[i][name] = float(priority)
            windows[i]['cues'][name] = dict(time_s=round(start+t,4),**detail)

    for j,(a,b) in enumerate(zip(*rows,strict=True)):
        t = min(duration-.0001,(j+.5)/10)
        item = windows[int(t)]
        full = [a[0]/power[0],b[0]/power[1]]
        low = [a[1]/power[0],b[1]/power[1]]
        item['energy'] += float(sum(full))
        for name,values in [('relative_level',full),('low_band',low)]:
            if max(values) < .01:
                continue
            delta = db(values[1])-db(values[0])
            if min(values)<1e-10:
                cue(t,name,3.,silent='reference' if values[0]<values[1] else 'rebuild')
            else:
                cue(t,name,min(3.,abs(delta)/4),delta_db=round(delta,2))
        if a[2] and b[2] and min(low)>.005:
            item['bass_frames'] += 1
            semitones = 12*math.log2(b[2]/a[2])
            cue(t,'low_peak',min(3.,abs(semitones)/1.4),reference_hz=round(a[2],2),
                rebuild_hz=round(b[2],2))
        if a[3] is not None and b[3] is not None and min(a[4]/power[0],b[4]/power[1])>.005:
            item['pitch_frames'] += 1
            gap = float(np.abs(a[3]-b[3]).sum()/2)
            cue(t,'pitch_classes',gap/.32,distribution_delta=round(gap,4))

    for name in ('low','mid_high'):
        for a,b in pair_hits(pulses[0][name],pulses[1][name],power):
            t = a[0] if a else b[0]
            if a and b:
                ms = (b.time-a.time)*1000
                delta = db(b.strength**2/power[1])-db(a.strength**2/power[0])
                priority = min(3.,max(abs(ms)/22,abs(delta)/5))
                if priority<1:
                    continue
                detail = dict(offset_ms=round(ms,2),strength_delta_db=round(delta,2))
            else:
                priority = 1.5
                detail = dict(unpaired='reference' if a else 'rebuild')
            # A detector may select different ripples on an otherwise shared
            # decay. Keep that observation, but don't rank it as a shifted hit.
            supported = False
            for k,hit in enumerate((a,b)):
                if hit:
                    lead = db(hit.peak**2/power[k])-db(hit.other_peak**2/power[1-k])
                    # A slower attack can begin on time yet trigger late.
                    shared = hit.other_rise>=3 and lead<=20
                    detail[('reference','rebuild')[k]] = dict(rise_db=round(hit.rise,2),
                        same_time_lead_db=round(lead,2),other_rise_db=round(hit.other_rise,2))
                    if hit.rise>=3 and lead>=3 and (not shared or a and b and abs(ms)<22):
                        supported = True
            if supported:
                cue(t,name+'_attack',priority,**detail)
            else:
                windows[int(t)].setdefault('uncertain_attacks',[]).append(
                    dict(time_s=round(start+t,4),band=name,**detail))
    # Priorities determine places to listen, never a reported similarity score.
    order = sorted(range(len(windows)),key=lambda i:(sum(ranks[i].values()),
                   len(windows[i].get('uncertain_attacks',[])),windows[i]['energy']),reverse=True)
    for w in windows:
        del w['energy']
    return windows,order


def run(reference,rebuild,out,start=0.,seconds=None,top=3):
    if (not math.isfinite(start) or start<0 or not 1<=top<=10 or
            seconds is not None and (not math.isfinite(seconds) or seconds<1)):
        raise ValueError('起点非负，时长至少一秒，top 为 1–10')
    if out.exists():
        raise ValueError('请指定新的对照目录')
    rows,pulses,power,peaks,count = read(reference,rebuild,start,seconds)
    seconds = count/SR
    windows,order = compare(rows,pulses,power,start,seconds)
    warnings = []
    if not any(w['bass_frames'] for w in windows):
        warnings.append('两版缺乏可共同定位的低频主峰，先检查低频分轨。')
    if not any(w['pitch_frames'] for w in windows):
        warnings.append('缺乏共同清晰的音级分布，无法可靠比较和声。')
    if not any(pulses[0][name] and pulses[1][name] for name in pulses[0]):
        warnings.append('缺乏两版均可检测的起音，不能推断鼓点落位。')
    if any('uncertain_attacks' in w for w in windows):
        warnings.append('部分起音的包络证据较弱或两版同时上升，见 uncertain_attacks。先对照干声与返回。')
    if not any(w['cues'] for w in windows):
        warnings.append('未发现超过提示门限的差异，保留一段试听，不能据此断言一致。')
    # One pair of gains for the whole range. Preserve local accents and
    # dynamics, including silence on one side of a missing passage.
    rms = np.sqrt(power)
    gains = min(.09,float(np.min(.85*rms/peaks)))/rms
    clips = []
    out.mkdir(parents=True,exist_ok=False)
    length = min(4.,seconds)
    for i in order:
        w = windows[i]
        if clips and not w['cues']:
            break
        lo = max(start,min(start+seconds-length,w['start_s']+.5-length/2))
        if any(abs(lo-c['start_s']) < length*.5 for c in clips):
            continue
        frames = []
        for f,gain in zip((reference,rebuild),gains):
            x = decode(f,length,lo)*gain
            fade = np.linspace(0.,1.,round(.01*SR))[:,None]
            x[:len(fade)] *= fade
            x[-len(fade):] *= fade[::-1]
            frames.append(x)
        folder = out/f'{len(clips)+1:02d}'
        folder.mkdir()
        write(folder/'compare.wav',np.concatenate([frames[0],np.zeros((round(.45*SR),2)),frames[1]]))
        clips.append(dict(file=folder.name+'/compare.wav',start_s=round(lo,4),duration_s=round(length,4),
                          focus_s=w['start_s'],cues=w['cues']))
        if 'uncertain_attacks' in w:
            clips[-1]['uncertain_attacks'] = w['uncertain_attacks']
        if len(clips)>=top:
            break
    result = dict(reference=str(reference.resolve()),rebuild=str(rebuild.resolve()),start_s=start,
                  seconds=seconds,original_rms_delta_db=round(db(power[1]/power[0]),3),
                  playback_gain_db=[round(db(g*g),3) for g in gains],clips=clips,warnings=warnings,
                  scope='同时间轴原混在前、重奏在后。差值为重奏减原混。低频峰、音级与瞬态受音色、动态和其他声部影响，仅供复听。',windows=windows)
    (out/'report.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    return {k:v for k,v in result.items() if k!='windows'}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference',type=Path)
    parser.add_argument('rebuild',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--start',type=float,default=0.)
    parser.add_argument('--seconds',type=float)
    parser.add_argument('--top',type=int,default=3)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        print(json.dumps(run(**vars(args)),ensure_ascii=False,indent=2,allow_nan=False))
    except (ValueError,OSError,EOFError,subprocess.TimeoutExpired) as exc:
        print(json.dumps(dict(error=str(exc)),ensure_ascii=False))
        sys.exit(1)
