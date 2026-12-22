"""Compare preset IDs using local preview clips or one short MIDI phrase. Requires Python, numpy, mido and FFmpeg."""
from pathlib import Path
from collections import Counter
import sys,json,subprocess,tempfile,hashlib,math,wave,argparse,shutil
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-instruments/scripts'))
from bank import PTQ,lookup,emit
SR=44100
def run(cmd,timeout=45):
    p=subprocess.run([str(x) for x in cmd],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=timeout)
    if p.returncode:raise ValueError((p.stderr+p.stdout)[-620:].decode('utf-8','replace').replace('\x00','') or str(p.returncode))
    return p.stdout
def decode(file,secs,start=0):
    if not Path(file).is_file() or not (0<secs<=60 and math.isfinite(start) and start>=0):raise ValueError('需要本地音频，片段 0–60 秒')
    data=run(['ffmpeg','-nostdin','-loglevel','error','-ss',start,'-i',Path(file).resolve(),'-t',secs,'-ac','2','-ar',SR,'-f','f32le','-'])
    return np.frombuffer(data,dtype='<f4').reshape(-1,2).copy()
def stats(x):
    if not x.size or not np.isfinite(x).all() or np.max(np.abs(x))<1.e-5:raise ValueError('无有效声音')
    if not np.any(np.ptp(x,axis=0)):raise ValueError('仅有直流分量')
    peak=float(np.max(np.abs(x)))
    rms=float(np.sqrt(np.mean(x.astype(float)**2)))
    return peak,rms
def pcm16(x):
    return (32767*np.clip(x,-1,1)).round().astype('<i2')
def write(path,x):
    with wave.open(str(path),'wb') as f:
        f.setparams((2,2,SR,0,'NONE','NONE'))
        f.writeframes(pcm16(x).tobytes())

def loudness(x):
    """Measure the stereo audition signal. Discard FFmpeg's processed output."""
    cmd=['ffmpeg','-hide_banner','-nostats','-loglevel','info','-f','f32le','-ar',str(SR),
         '-ac','2','-i','pipe:0','-af','loudnorm=print_format=json','-f','null','-']
    p=subprocess.run(cmd,input=x.astype('<f4',copy=False).tobytes(),stdout=subprocess.DEVNULL,
                     stderr=subprocess.PIPE,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=45)
    log=p.stderr.decode('utf-8','replace')
    if p.returncode or '{' not in log:
        raise ValueError('FFmpeg loudnorm 计量失败 '+log[-320:])
    try:
        meta=json.JSONDecoder().raw_decode(log[log.index('{'):])[0]
        level,peak=float(meta['input_i']),float(meta['input_tp'])
    except (KeyError,ValueError,TypeError) as e:
        raise ValueError('无法识别 FFmpeg loudnorm 计量结果') from e
    # A short clip or one below the absolute gate has no usable integrated result.
    if len(x)<round(SR*.4) or not math.isfinite(level) or level<=-70:
        level=None
    return level,peak if math.isfinite(peak) else None

def balance(clips,records,issues,mode='auto',*,fade_tail=True):
    """Use a single metric and one common target, with constant gain per clip."""
    levels=[]
    peaks=[]
    for x,r in zip(clips,records):
        # Match what will actually play, including the short tail fade.
        fade=min(int(SR*.025),len(x)//3)
        if fade and fade_tail:
            x[-fade:]*=np.linspace(1,0,fade)[:,None]
        peak,rms=stats(x)
        level,tp=loudness(x)
        r.update(pre_gain_lufs_i=level,pre_gain_true_peak_dbtp=tp)
        levels.append(20*math.log10(rms))
        peaks.append(max(20*math.log10(peak),tp if tp is not None else -math.inf))
    if mode=='auto' and all(r['pre_gain_lufs_i'] is not None for r in records):
        metric='LUFS-I'
        levels=[r['pre_gain_lufs_i'] for r in records]
    else:
        metric='RMS dBFS'
    # Listening headroom only. Never use a limiter to force a target.
    target=min(-21.,*(level-peak-1.2 for level,peak in zip(levels,peaks)))
    for x,r,level in zip(clips,records,levels):
        gain=target-level
        x*=10**(gain/20)
        pcm=pcm16(x).astype(np.float32)/32768
        _,rms=stats(pcm)
        measured,tp=loudness(pcm)
        # Absolute gating and the final PCM quantization can change integrated
        # loudness. Check one constant-gain correction on the audible output.
        if metric=='LUFS-I' and measured is not None and tp is not None and abs(measured-target)>.3:
            correction=min(target-measured,-1.2-tp)
            if 0 < abs(correction) <= 3:
                trial=x*10**(correction/20)
                rendered=pcm16(trial).astype(np.float32)/32768
                new_level,new_tp=loudness(rendered)
                if (new_level is not None and new_tp is not None and new_tp<=-1
                        and np.max(abs(trial))<1 and abs(new_level-target)<abs(measured-target)):
                    r.update(initial_output_lufs_i=measured,correction_db=round(correction,3))
                    x[:]=trial
                    gain+=correction
                    _,rms=stats(rendered)
                    measured,tp=new_level,new_tp
        r.update(gain_db=round(gain,2),output_lufs_i=measured,output_true_peak_dbtp=tp,
                 output_rms_dbfs=round(20*math.log10(rms),2))
        if metric=='LUFS-I' and (measured is None or abs(measured-target)>.3):
            issues.append(f"{r['name']} 输出响度偏离试听目标超过 0.3 LU 或未测得，请复核")
        if tp is None or tp> -1:
            issues.append(f"{r['name']} 输出真峰值未测得或余量不足 1 dB，请复核")
    info=dict(metric=metric,target=round(target,2),sample_rate=SR)
    if mode=='auto' and metric!='LUFS-I':
        info['fallback']='存在不足 400 ms 或未过响度门限的片段，全组以 RMS 粗配平'
    return info

def export(out,mode,audio,records,issues,level='auto',mid=None):
    """Write one comparison set, preserving source order and level diagnostics."""
    if out.exists():raise ValueError('试听输出须使用新目录')
    seen=set()
    for x,r in zip(audio,records):
        peak,rms=stats(x)
        sig=hashlib.sha256(x.tobytes()).hexdigest()[:16]
        if sig in seen:issues.append(f"重复波形 {r['name']}，检查实际加载的音色或版本")
        seen.add(sig)
        r.update(raw_peak_dbfs=round(20*math.log10(peak),2),raw_rms_dbfs=round(20*math.log10(rms),2),hash=sig)
        if peak>=1:issues.append(f"{r['name']} 原始样本达到满幅，检查过载")
        if mode=='play' and np.max(np.abs(x[-round(.025*SR):]))>peak*.01:
            issues.append(f"{r['name']} 末 25 ms 仍有高于相对峰值 -40 dB 的信号，请复核挂音或截尾")
    matching=balance(audio,records,issues,level)
    frames=[];start=0
    out.mkdir(parents=True,exist_ok=False)
    for i,(y,r) in enumerate(zip(audio,records)):
        write(out/f"{i+1:02d}-{r['id']}.wav",y)
        if i:
            frames.append(np.zeros((round(.45*SR),2),dtype=np.float32))
            start+=len(frames[-1])
        r.update(start=round(start/SR,3),duration=round(len(y)/SR,3))
        start+=len(y);frames.append(y)
    write(out/'compare.wav',np.concatenate(frames))
    if mid is not None:shutil.copyfile(mid,out/'phrase.mid')
    source={'preview':'原厂预览，演奏内容各异','play':'相同 MIDI，独立音源离线渲染，未经过 FL 混音',
            'files':'本地选段，需独立确认段落、起点和对比条件'}[mode]
    report=dict(mode=mode,level=matching['metric'],matching=matching,source=source,clips=records,issues=issues)
    (out/'report.json').write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False),encoding='utf-8')
    return report

def phrase(mid):
    import mido
    seq=mido.MidiFile(ticks_per_beat=480);track=seq.add_track()
    track.append(mido.MetaMessage('set_tempo',tempo=500000))
    events=[]
    for t,l,k,v in [(0,1.9,48,58),(0,1.8,55,48),(.03,1.3,64,72),(.76,.21,67,58),(1,.4,71,78),
                    (1.5,.32,69,67),(2,1.92,45,59),(2.03,1.42,60,54),(2.06,.68,67,72),(2.78,.4,64,61),
                    (3.31,.38,62,53),(4,2.25,41,56),(4.04,2.1,60,58),(4.08,2,64,62),(4.12,1.85,69,76)]:
        events.extend([(t+.13,k,v),(t+l+.13,k,0)])
    last=0
    for t,n,v in sorted(events):
        on=round(t*480)
        track.append(mido.Message('note_on' if v else 'note_off',time=on-last,note=n,velocity=v));last=on
    seq.save(mid)
def notes(mid,*,full=False):
    import mido
    seq=mido.MidiFile(mid)
    if seq.type==2 or seq.ticks_per_beat<=0:raise ValueError('请提供按 PPQ 计时的同步短乐句')
    # Resolve track-local ports before merge. The CLI gets the original MIDI,
    # while the VST worker can only receive one stream of channel messages.
    routes=set()
    for track in seq.tracks:
        port=0
        for m in track:
            if m.type=='midi_port':port=m.port
            if m.type=='set_tempo' and m.tempo<=0:raise ValueError('MIDI 速度无效')
            if m.is_meta:continue
            if m.type not in ('control_change','note_on','note_off','pitchwheel','aftertouch','polytouch') or (
                m.type=='control_change' and m.control in (0,32)):
                raise ValueError('请移除换音色、Bank Select、SysEx 等指令，避免改变试奏预设')
            routes.add((port,m.channel))
    if len(routes)!=1:raise ValueError('音符、弯音、触后和 CC 须共用一个 MIDI 端口和通道')
    t=0.;ev=[];active=Counter();has_notes=False
    for m in seq:
        t+=m.time
        if not full and t>30+1e-9:raise ValueError('请先截取不超过 30 秒的试奏乐句，整轨请用 stem')
        if full and t>600+1e-9:raise ValueError('单次整轨离线演奏最长 600 秒，更长的声部从宿主按原轴导出')
        if m.is_meta:continue
        if m.type=='note_on' and m.velocity:
            active[m.note]+=1
            has_notes=True
        elif m.type in ('note_on','note_off'):
            if not active[m.note]:raise ValueError(f'音符 {m.note} 缺少对应的起音')
            active[m.note]-=1
        ev.append([m.bytes(),t])
    if not has_notes:raise ValueError('需要有效音符')
    if any(active.values()):raise ValueError('试奏乐句中有未配对的音符，请补齐 Note Off')
    return ev,t+2.8
def write_stem(out,x,duration,mid):
    """Keep the original gain, release and tempo. Do not hide a cut tail."""
    from scipy.io import wavfile
    if x.ndim!=2 or x.shape[1]!=2:
        raise ValueError('整轨演奏需双声道输出')
    peak,_=stats(x)
    messages,scheduled=notes(mid,full=True)
    n=round(duration*SR)
    if n!=round(scheduled*SR):
        raise ValueError('分轨与原谱总长度不一致')
    last_key=max(t for data,t in messages if data[0]>>4==9 and data[2]>0)
    if len(x)<=round(last_key*SR):
        raise ValueError('分轨没有覆盖最后一次触键，拒绝补静音')
    extra=len(x)-n
    edge=min(len(x),n)
    tail=float(np.max(abs(x[max(0,edge-SR//40):])))
    if tail>max(peak*.001,1e-6):
        raise ValueError('分轨末端仍有声音或被截短，请保留更长的尾休并检查踏板、长音和导出')
    x=x[:n].astype(np.float32,copy=False)
    if extra<0:
        x=np.pad(x,((0,-extra),(0,0)))
    if not np.any(abs(x)>1e-5):
        raise ValueError('原谱时间轴内没有有效声音')
    file=out/'stem.wav'
    with file.open('xb') as handle:
        wavfile.write(handle,SR,x)
    with file.open('rb') as f:
        stamp=hashlib.file_digest(f,'sha256').hexdigest()
    return dict(file=str(file),sha256=stamp,source_sha256=hashlib.sha256(mid.read_bytes()).hexdigest(),
                frames=n,sample_rate=SR,seconds=n/SR,peak=peak,padded_frames=max(0,-extra),
                removed_tail_frames=max(0,extra),tail_s=2.8,common_trim_db=0.,
                note='同轴 32 位浮点离线分轨，未归一化。末端仅处理安静余量，需另核实实际发声和宿主同步。')


def render(row,mid,folder,*,full=False):
    ev,duration=notes(mid,full=full)
    x=folder/(row['id']+'.wav')
    if row.get('test')=='pianoteq-cli':
        names=run([PTQ,'--headless','--list-presets']).decode('utf-8','replace').splitlines()
        preset=row['name']
        if preset not in names and preset.startswith('Boesendorfer '):
            preset=preset.replace('Boesendorfer ','Bösendorfer ',1)
        if preset not in names:raise ValueError('Pianoteq 9 列表中无同名预设，跳过以免默认音色冒充')
        run([PTQ,'--headless','--preset',preset,'--midi',mid,'--rate',SR,'--bit-depth','24','--wav',x],timeout=600 if full else 50)
        if full:
            from scipy.io import wavfile
            rate,y=wavfile.read(x)
            if rate!=SR or y.dtype!=np.int32:
                raise ValueError('Pianoteq 返回的采样率或格式不符')
            return y.astype(np.float32)/(2.**31)
        return decode(x,duration)
    if row.get('test')!='vst':raise ValueError('此格式仅用于检索或预览，需宿主内加载或另存的 .vstpreset')
    data=folder/(row['id']+'.npy');path=data.with_suffix('.json')
    path.write_text(json.dumps(dict(kind=row['format'],host=row['host'],preset=row['path'],events=ev,duration=duration,out=str(data))),encoding='utf-8')
    run([sys.executable,'-IBu',Path(__file__).with_name('vst_worker.py'),path],timeout=600 if full else 100)
    y=np.load(data,allow_pickle=False)
    if y.ndim!=2 or y.shape[1]!=2:raise ValueError('预期立体声声部')
    return y
def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('mode',choices=['preview','play','stem']);ap.add_argument('ids',nargs='+')
    ap.add_argument('--out',type=Path,required=True)
    ap.add_argument('--midi',type=Path);ap.add_argument('--seconds',type=float,default=5)
    ap.add_argument('--level',choices=['auto','rms'],default='auto',help='默认优先 LUFS-I，短片全组回退 RMS')
    a=ap.parse_args()
    if a.mode=='preview' and a.midi:raise ValueError('原厂预览无法演奏 MIDI')
    if a.mode=='stem' and (not a.midi or len(a.ids)!=1):
        raise ValueError('stem 需要一个已试听的预设 ID 和一条单通道 MIDI')
    if not .2<=a.seconds<=30:raise ValueError('seconds 取 0.2–30')
    rows=lookup(a.ids)
    if a.out.exists():raise ValueError('试听输出须使用新目录')
    a.out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='daw-audition-',dir=a.out.parent) as temp:
        folder=Path(temp)
        mid=folder/'phrase.mid'
        if a.mode=='stem':
            r=rows[0]
            if not r['present']:raise ValueError('源文件已移动，请重新扫描')
            shutil.copyfile(a.midi,mid)
            _,duration=notes(mid,full=True)
            x=render(r,mid,folder,full=True)
            a.out.mkdir()
            record=write_stem(a.out,x,duration,mid)
            record.update(id=r['id'],host=r['host'],name=r['name'],source=str(a.midi.resolve()))
            (a.out/'report.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')
            emit(record)
            return
        if a.mode=='play':
            if a.midi:shutil.copyfile(a.midi,mid)
            else:phrase(mid)
            notes(mid)
        records=[];audio=[];issues=[]
        for r in rows:
            try:
                if not r['present']:raise ValueError('源文件已移动，请重新扫描')
                if a.mode=='preview':
                    if 'preview' not in r:raise ValueError('没有找到原厂预览')
                    x=decode(r['preview'],a.seconds)
                else:x=render(r,mid,folder)
                stats(x)
                audio.append(x);records.append(dict(id=r['id'],host=r['host'],name=r['name']))
            except (OSError,ValueError,subprocess.TimeoutExpired) as e:issues.append(r['name']+': '+str(e))
        if not audio:raise ValueError(str(issues))
        emit(export(a.out,a.mode,audio,records,issues,a.level,mid if a.mode=='play' else None))
        if issues:sys.exit(2)
if __name__=='__main__':
    try:main()
    except (OSError,ValueError,ImportError,EOFError,subprocess.TimeoutExpired) as e:emit({'error':str(e)});sys.exit(1)
