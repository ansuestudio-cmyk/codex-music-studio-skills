"""Locate band-limited summation changes between two aligned stereo stems."""
import argparse
import math
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-audition/scripts'))
from audition import decode,SR,stats
from bank import emit


def measure(a,b,band=(30,150),floor_dbfs=-60,start=0):
    n,hop=round(.2*SR),round(.05*SR)
    if a.shape!=b.shape or a.ndim!=2 or a.shape[1]!=2 or len(a)<n:
        raise ValueError('需要同起点、等长的立体声解码结果，至少 200 ms')
    if not (0<band[0]<band[1]<=SR/2 and -120<=floor_dbfs<=0 and math.isfinite(start) and start>=0):
        raise ValueError('频带须在 0 Hz 以上至奈奎斯特频率，门限 -120 至 0 dBFS，起点非负')
    stats(a);stats(b)
    w=np.hanning(n+1)[:-1,None]
    f=np.fft.rfftfreq(n,1/SR)
    bins=(f>=band[0]) & (f<band[1])
    if not bins.any():raise ValueError('频带内没有 FFT 频点，当前分辨率 5 Hz')
    # Parseval: double positive bins (no DC/Nyquist), average over L and R.
    scale=2/(2*n*np.sum(w*w))
    def power(z):return float(np.sum(np.abs(z)**2)*scale)
    def db(p):return round(10*math.log10(max(p,1e-12)),3)
    gate=10**(floor_dbfs/10)
    rows=[]
    starts=sorted(set(range(0,len(a)-n+1,hop))|{len(a)-n})
    for i in starts:
        x,y=(np.fft.rfft(t[i:i+n]*w,axis=0)[bins] for t in (a,b))
        pa,pb=power(x),power(y)
        if min(pa,pb)<gate:continue
        total=power(x+y)
        rows.append(dict(start_s=round(start+i/SR,5),a_dbfs=db(pa),b_dbfs=db(pb),
                         sum_dbfs=db(total),delta_db=db(total/(pa+pb))))
    report=dict(band_hz=band,floor_dbfs=floor_dbfs,window_ms=200,hop_ms=50,
                windows=len(starts),both_active=len(rows),
                scope='同起点且保留相对电平。频带 [下限, 上限)，立体声平均功率。delta_db 相对两轨功率之和，显示下限 -120 dB。仅定位试听处，不判定遮蔽或好坏。')
    if rows:
        report.update(min_delta=min(rows,key=lambda r:r['delta_db']),
                      max_delta=max(rows,key=lambda r:r['delta_db']),
                      strongest_overlap=max(rows,key=lambda r:min(r['a_dbfs'],r['b_dbfs'])))
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('a');p.add_argument('b')
    p.add_argument('--start',type=float,default=0);p.add_argument('--seconds',type=float,default=6)
    p.add_argument('--band',type=float,nargs=2,default=[30,150],metavar=('LOW_HZ','HIGH_HZ'))
    p.add_argument('--floor-dbfs',type=float,default=-60)
    args=p.parse_args()
    try:
        a,b=(decode(file,args.seconds,args.start) for file in (args.a,args.b))
        emit(dict(files=[args.a,args.b],**measure(a,b,args.band,args.floor_dbfs,args.start)))
    except (OSError,ValueError,subprocess.TimeoutExpired) as e:
        emit(dict(error=str(e)));sys.exit(1)
