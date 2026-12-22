"""Hear competing parts, then render and verify one explicit finish plan.

No processor or target is chosen from the measurements. 'listen' only needs
stems. 'render' uses a real, user/producer-selected chain in a separate process.
"""
import argparse
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parents[1]/'daw-audition/scripts')]
import finish
from audition import write, SR
from delivery import offline
from overlap import measure
import rebuild


EDGES = (35, 150, 500, 2200, 8500, 16000)


def profile(x, sr):
    """100 ms stride, 200 ms analysis. Preserve stereo phase for the A/B."""
    step = sr//10
    n = 2*step
    if len(x)<n:
        raise ValueError('至少需要 200 ms 同轴分轨')
    frames = np.lib.stride_tricks.sliding_window_view(x, n, axis=0)[::step]
    window = np.hanning(n+1)[:-1]
    idx = np.searchsorted(np.fft.rfftfreq(n,1/sr), EDGES)
    rows = []
    for i in range(0,len(frames),50):
        z = np.fft.rfft(frames[i:i+50]*window)
        power = (abs(z)**2).sum(axis=1)/(n*np.sum(window**2))
        rows.append(np.add.reduceat(power,idx,axis=1)[:,:-1])
    return np.concatenate(rows)


def hotspots(matrix):
    """Per band, find the strongest weaker part among simultaneous pairs."""
    result=[]
    for band,(low,high) in enumerate(zip(EDGES,EDGES[1:])):
        strength=matrix[:,:,band]
        top=np.argsort(-strength,axis=0,kind='stable')[:2]
        at=np.arange(strength.shape[1])
        second=strength[top[1],at]
        i=int(second.argmax())
        if second[i] < max(1e-7, matrix.max()*1e-5):
            continue
        a,b=top[:,i].tolist()
        result.append(dict(band_hz=[low,high], pair=[a,b], center_s=(i+1)/10,
                           levels_dbfs=[finish.db(math.sqrt(strength[k,i])) for k in (a,b)]))
    return result


def analyze(stems, base, out):
    if not isinstance(stems,list) or len(stems)<2:
        raise ValueError('需要至少两条同轴分轨')
    files, levels, ids, summaries, stamps = [], [], [], [], set()
    for row in stems:
        name=row['id']
        if not isinstance(name,str) or not name.strip() or name in ids:
            raise ValueError('请给每个声部一个不同的名称')
        path = (base/row['file']).resolve(strict=True)
        rate,x = finish.source(path)
        if not files:
            sr,n=rate,len(x)
        if (rate,len(x))!=(sr,n):
            raise ValueError('分轨必须等长并使用相同采样率，保留休止与尾音')
        stamp=finish.digest(path)
        if stamp in stamps:
            raise ValueError(f'{name} 与另一轨文件完全相同，请排除重复求和')
        stamps.add(stamp)
        files.append(path)
        ids.append(name)
        levels.append(profile(x,sr))
        peak=float(np.max(abs(x)))
        mono=float(np.sqrt(np.mean(np.square(x.mean(axis=1),dtype=float))))
        summaries.append(dict(id=name,file=str(path),sha256=stamp,peak_dbfs=finish.db(peak),
                              mono_delta_db=finish.db(mono/np.sqrt(np.mean(x*x,dtype=float))),
                              peak_s=round((int(np.argmax(abs(x)))//2)/sr,5)))
        del x
    picks=hotspots(np.stack(levels))
    out.mkdir(parents=True,exist_ok=False)
    written={}
    for row in picks:
        a,b=row.pop('pair')
        lo,hi=row['band_hz']
        row['parts']=[ids[a],ids[b]]
        left=max(0,min(round((row['center_s']-1.5)*sr),n-3*sr))
        right=min(n,left+3*sr)
        frames=[]
        for k in (a,b):
            rate,samples=finish.source(files[k])
            if rate!=sr or len(samples)!=n or finish.digest(files[k])!=summaries[k]['sha256']:
                raise ValueError('挑选试听片段时源分轨已变化，请重新导出')
            clip=finish.preview(samples[left:right],sr)
            frames.append(clip)
            del samples
        key=(a,b,left)
        if key not in written:
            clip=out/f'pair-{len(written)+1:02d}.wav'
            # One shared gain, including the sum. Do not erase cancellations.
            gap=np.zeros((round(.3*SR),2))
            # Audition only. Short linked tapers prevent new clicks at cuts.
            x,y=(part.copy() for part in frames)
            edge=round(.004*SR)
            rise=np.sin(np.linspace(0,np.pi/2,edge))[:,None]**2
            for block in (x,y):
                if left:
                    block[:edge]*=rise
                block[-edge:]*=rise[::-1]
            audio=np.concatenate([x,gap,y,gap,x+y])
            gain=.7/float(np.max(abs(audio)))
            write(clip,audio*gain)
            written[key]=clip.name
        row.update(start_s=left/sr,end_s=right/sr,file=written[key])
        if len(frames[0])>=SR//5:
            reading=measure(*frames,band=(lo,hi),start=left/sr)
            row['sum_check']={k:reading[k] for k in ('min_delta','strongest_overlap') if k in reading}
    return dict(stems=summaries, sample_rate=sr, frames=n, pairs=picks,
                scope='各频段挑同时发声较响的两轨，试听顺序为第一轨、第二轨、两轨合奏。仅用于优先复听，不推断遮蔽、好坏或应加的效果。')


def run(mode, plan_path, out, reference=None):
    if out.exists():
        raise ValueError('请指定新目录，禁止覆盖原件')
    plan=json.loads(plan_path.read_bytes())
    if mode=='render':
        finish.validate(plan)
    if reference and mode!='render':
        raise ValueError('整曲原混对照用于 render 阶段')
    out.mkdir(parents=True,exist_ok=False)
    def save(stage, **data):
        summary.update(stage=stage,**data)
        finish.save(out/'progress.json',summary)

    summary=dict(plan_sha256=finish.digest(plan_path),host_verified=False)
    save('preparing')
    try:
        focus=analyze(plan['stems'],plan_path.parent,out/'listen')
        finish.save(out/'listen'/'report.json',focus)
        save('listen_only',listen='listen/report.json')
        if mode=='listen':
            return summary
        if finish.digest(plan_path)!=summary['plan_sha256']:
            raise ValueError('处理方案已被修改，请重新核对')
        target=out/'render'
        save('rendering')
        proc=subprocess.run([sys.executable,'-IB','-X','utf8',str(HERE/'finish.py'),
                             str(plan_path),'--out',str(target)],stdin=subprocess.DEVNULL,
                            capture_output=True,timeout=3700,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if proc.returncode not in (0,2) or not (target/'report.json').is_file():
            raise ValueError((proc.stdout+proc.stderr).decode('utf-8','replace')[-600:] or '渲染失败')
        result=json.loads((target/'report.json').read_bytes())
        if [(r['id'],r['sha256']) for r in result['stems']] != [(r['id'],r['sha256']) for r in focus['stems']]:
            raise ValueError('渲染输入和试听分轨不一致')
        if finish.digest(plan_path)!=summary['plan_sha256']:
            raise ValueError('渲染期间方案有变化，请确认使用的版本')
        save('rendered',stages={k:'render/'+v['file'] for k,v in result['stages'].items()},
             comparisons=['render/'+p['matched'] for p in result['comparisons'] if p.get('matched')],
             matched='render/'+result['matched'],review=result.get('review_notes',[]),
             warnings=result['warnings'])
        if reference:
            # Use the source timeline. Omit only the known, appended FX tail.
            cues=rebuild.run(reference,target/'master.wav',out/'reference',
                             seconds=focus['frames']/focus['sample_rate'])
            save('compared',reference='reference/report.json',clips=cues['clips'])
        if proc.returncode or not result['passed']:
            save('needs_review')
        else:
            receipt=offline(target/'report.json')
            finish.save(out/'verified.json',receipt)
            save('offline_audio_only',receipt='verified.json')
        return summary
    except (OSError,ValueError,TypeError,KeyError,EOFError,subprocess.TimeoutExpired) as err:
        save('incomplete',error=str(err))
        raise


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=['listen','render'])
    parser.add_argument('plan',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--reference',type=Path)
    args=parser.parse_args()
    try:
        progress=run(args.mode,args.plan,args.out,args.reference)
        finish.emit(progress)
        sys.exit(2 if progress['stage']=='needs_review' else 0)
    except (OSError,ValueError,TypeError,KeyError,EOFError,subprocess.TimeoutExpired) as e:
        finish.emit(dict(error=str(e)))
        sys.exit(1)
