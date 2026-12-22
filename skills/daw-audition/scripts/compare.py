"""Signal measurements to complement MiniMeters listening and inspection. A dominant spectral peak is not a note."""
from pathlib import Path
import argparse,sys,subprocess,numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parent))
from audition import decode,SR,stats,loudness,export
from bank import emit
def db(x):return round(float(20*np.log10(max(1e-8,x))),2)
def measure(x):
    peak,rms=stats(x)
    env=np.max(abs(x),axis=1)
    t=np.flatnonzero(env>peak*.01)
    a,b=int(t[0]),int(t[-1])
    level,tp=loudness(x)
    mid=(x[:,0]+x[:,1])/2;side=(x[:,0]-x[:,1])/2
    mono_db=db(np.sqrt(np.mean(mid.astype(float)**2))/rms)
    correlation=None
    if np.all(np.ptp(x,axis=0)>0):
        correlation=round(float(np.corrcoef(x.T)[0,1]),4)
    n=8192
    # 50% overlap and square-root periodic Hann give every sample the same
    # summed squared weight, including attacks at the very first sample.
    frames=len(x)
    x=np.pad(x,((n//2,n),(0,0)))
    power=np.zeros(n//2+1)
    window=np.sqrt(np.hanning(n+1)[:-1])[:,None]
    for i in range(0,frames+n//2,n//2):
        block=x[i:i+n]
        power+=np.sum(abs(np.fft.rfft(block*window,axis=0))**2,axis=1)
    power[1:-1]*=2
    f=np.fft.rfftfreq(n,1/SR);bins=[20,60,120,250,500,2000,5000,10000,20000]
    den=max(1e-22,power.sum())
    bands={f'{lo}-{hi}':round(float(100*power[(f>=lo)&(f<hi)].sum()/den),2) for lo,hi in zip(bins,bins[1:])}
    return dict(peak_dbfs=db(peak),rms_dbfs=db(rms),crest_db=db(peak/rms),relative_onset_ms=round(a*1000/SR,2),
                duration_s=round(frames/SR,4),lufs_i=level,true_peak_dbtp=tp,
                mono_rms_delta_db=mono_db,lr_correlation=correlation,
                peak_after_onset_ms=round((int(np.argmax(env))-a)*1000/SR,2),last_active_ms=round(b*1000/SR,2),
                side_minus_mid_db=round(db(np.std(side))-db(np.std(mid)),2),
                dominant_bin_hz=round(float(f[np.argmax(power)]),1),band_power_percent=bands)
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('files',nargs='+')
    p.add_argument('--start',type=float,default=0);p.add_argument('--seconds',type=float,default=6)
    p.add_argument('--match-out',type=Path,help='另存配平后的本地音频选段与对比报告到新目录')
    a=p.parse_args()
    try:
        data=[];audio=[];issues=[]
        for f in a.files:
            x=decode(f,a.seconds,a.start)
            data.append(dict(file=f,**measure(x)))
            if a.match_out:audio.append(x)
        if audio:
            if len({len(x) for x in audio})>1:
                issues.append('实际选段长度不同，请检查文件尾和起点')
            records=[dict(id='clip',name=r['file'],source_start_s=a.start,source_metrics=r) for r in data]
            emit(export(a.match_out,'files',audio,records,issues))
            if issues:sys.exit(2)
        else:
            emit(dict(clips=data,sample_rate=SR,scope='仅计量解码后双声道选段，起止相对本段峰值 -40 dB。LUFS-I 过短或未过门限为 null。单声道按 (L+R)/2 对比双声道 RMS，最低显示 -160 dB。频谱峰不等于基频。'))
    except (OSError,ValueError,subprocess.TimeoutExpired) as e:
        emit({'error':str(e)});sys.exit(1)
