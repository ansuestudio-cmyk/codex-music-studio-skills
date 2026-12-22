"""Render aligned WAV stems, a separate full-wet return and one mastering chain.

Run as a separate offline process. No DAW project, faders or global preferences.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
from scipy.io import wavfile
from scipy.signal import resample_poly

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
import fx
from mix_review import sections, master_check, coverage
from audition import export, stats, SR
from bank import emit

INSERTS = {'eq', 'comp', 'mb'}
LIMITERS = {'max', 'limit'}


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def number(value, lo, hi):
    if type(value) not in (int, float) or not lo <= value <= hi:
        raise ValueError(f'数值必须在 {lo} 至 {hi} 之间')
    return float(value)


def fields(obj, allowed):
    if not isinstance(obj, dict) or set(obj)-set(allowed.split()):
        raise ValueError('请核对方案字段，可用 '+allowed)


def validate_fx(spec, choices):
    fields(spec, 'effect settings')
    key = spec.get('effect')
    if key not in choices:
        raise ValueError(f'此处不支持效果器 {key}')
    settings = spec.get('settings', {})
    if not isinstance(settings, dict):
        raise ValueError('settings 使用插件参数名与显示值')
    for k, value in settings.items():
        if (not isinstance(k, str) or not k.isidentifier() or k in fx.MIX.get(key, [])
                or any(t in k.lower() for t in ('bypass', 'solo', 'audition', 'side_chain_input'))
                or type(value) not in (str, bool, float, int)
                or (type(value) is float and not math.isfinite(value))):
            raise ValueError('不支持的参数或无效参数值 '+str(k))


def validate(plan):
    fields(plan, 'stems return master tail_s ceiling_dbtp preview_start_s preview_seconds')
    if not isinstance(plan.get('stems'), list) or len(plan['stems']) < 2:
        raise ValueError('请提供至少两条原始同轴分轨')
    names = set()
    sent = False
    for row in plan['stems']:
        fields(row, 'id file gain_db pan fx send_db gain_points')
        name = row.get('id')
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError('每轨需要唯一非空 id')
        names.add(name)
        if not isinstance(row.get('file'), str) or Path(row['file']).suffix.lower() != '.wav':
            raise ValueError('分轨 file 需为 WAV 文件')
        number(row.get('gain_db', 0), -80, 24)
        number(row.get('pan', 0), -1, 1)
        if 'gain_points' in row:
            points = row['gain_points']
            if not isinstance(points,list) or len(points)<3:
                raise ValueError('gain_points 至少提供起点、调整点和终点')
            previous = None
            for pair in points:
                if not isinstance(pair,list) or len(pair)!=2:
                    raise ValueError('每个增益点写成 [秒, dB]')
                t = number(pair[0],0,86400)
                number(pair[1],-80,24)
                if previous is not None and t-previous < .005-1e-10:
                    raise ValueError('增益点按时间递增，间隔至少 5 ms')
                previous = t
            if points[0][1] or points[-1][1] or not any(p[1] for p in points):
                raise ValueError('局部调整两端须归零，中间保留实际变化')
        if 'send_db' in row:
            number(row['send_db'], -80, 0)
            sent = True
        if not isinstance(row.get('fx', []), list):
            raise ValueError('fx 需按实际顺序列出')
        for effect in row.get('fx', []):
            validate_fx(effect, INSERTS)
    if sent != ('return' in plan):
        raise ValueError('只有存在 send_db 时才配置独立 return')
    if sent:
        validate_fx(plan['return'], fx.MIX)
    master = plan.get('master')
    if not isinstance(master, list) or not master:
        raise ValueError('母带链末尾需一个 max 或 limit')
    for effect in master[:-1]:
        validate_fx(effect, INSERTS)
    validate_fx(master[-1], LIMITERS)
    number(plan.get('tail_s', 5), .1, 30)
    number(plan.get('ceiling_dbtp', -1), -12, 0)
    number(plan.get('preview_start_s', 0), 0, 86400)
    number(plan.get('preview_seconds', 20), .4, 60)


def source(path):
    sr, x = wavfile.read(path)
    if sr not in (44100, 48000) or x.ndim not in (1,2) or (x.ndim == 2 and x.shape[1] != 2):
        raise ValueError('请导出同采样率 44.1 或 48 kHz 单声道或双声道 WAV')
    if x.dtype.kind == 'i':
        x = x.astype(np.float32) / 2**(8*x.dtype.itemsize-1)
    elif x.dtype == np.uint8:
        x = (x.astype(np.float32)-128.)/128
    elif x.dtype.kind != 'f':
        raise ValueError('不支持的 WAV 编码')
    if x.ndim == 1:
        x = np.column_stack((x,x))
    stats(x)
    return sr, x.astype(np.float32, copy=False)


def trim_pan(x, db, pan):
    """An internal gain/balance insert. Center is identity, no crossfeed."""
    gain = 10**(db/20)
    return x * np.array([min(1,1-pan), min(1,1+pan)], dtype=np.float32) * gain


def ride(signal, points, sr, frames):
    """Post-insert gain, pre-send. Only touch the specified part of the track."""
    if points[-1][0] > frames/sr:
        raise ValueError('增益点超出原始分轨范围')
    indices=[round(p[0]*sr) for p in points]
    adjusted=signal.copy()
    for j,(a,b) in enumerate(zip(indices,indices[1:])):
        lo,hi=points[j][1],points[j+1][1]
        if lo==hi==0:
            continue
        # Interpolate in dB. Bound temporary arrays even on a long plateau.
        for first in range(a,b,4*sr):
            stop=min(first+4*sr,b)
            ticks=np.arange(first-a,stop-a)
            adjusted[first:stop] *= np.power(10.,(lo+(hi-lo)*ticks/(b-a))/20.)[:,None]
    return adjusted


def db(ratio):
    return round(20*math.log10(max(float(ratio), 1e-9)), 4)


def change(x, y):
    """Remove the best global scalar, including polarity, before measuring residual."""
    if x.shape != y.shape:
        raise ValueError('对比信号长度不同')
    stats(x)
    stats(y)
    def power(a, b):
        return np.einsum('ij,ij->', a, b, dtype=float)
    factor = power(x, y)/power(x, x)
    error = y-float(factor)*x
    rel = db(math.sqrt(power(error,error)/power(y,y)))
    return dict(best_scalar=float(factor), residual_db=rel, non_gain_change=rel > -50)


def evidence(before, after, sr=44100):
    """Check non-gain changes and alignment on the delivered timeline."""
    delta = change(before, after)
    if not delta['non_gain_change']:
        raise ValueError('去除固定增益后没有可核实变化，检查旁路和导出')
    delta.update(coverage(before,after,sr))
    return delta


def stem_change(before, after, sr):
    """Find where the dry stem adjustment is strongest, including static balance."""
    result = change(before, after)
    step = sr//2
    offsets = np.arange(0, len(before), step)

    def energy(x):
        return np.add.reduceat(np.einsum('ij,ij->i', x, x, dtype=float), offsets)

    incoming, outgoing = energy(before), energy(after)
    difference = energy(after-before)
    i = int(difference.argmax())
    a, b = int(offsets[i]), min(len(before), int(offsets[i])+step)
    result.update(rms_shift_db=db(np.sqrt(outgoing.sum()/incoming.sum())),
                  delta_db_rel=db(np.sqrt(difference.sum()/incoming.sum())),
                  sections=sections(before,after,sr))
    if difference[i] > 0:
        result['listen'] = dict(start_s=a/sr, end_s=b/sr,
                                delta_dbfs=db(np.sqrt(difference[i]/((b-a)*2))))
    return result


def review_mix(stems, effects, rows):
    """Separate individual decisions from a single treatment of the sum."""
    warnings, notes = [], []
    for slot in effects:
        if slot['stage'].startswith('stem:') and not slot['non_gain_change']:
            warnings.append(f"{slot['stage']} {slot['effect']} 只见固定增益或无变化，复核旁路与参数")
    signatures = [row.get('fx', []) for row in rows]
    same_chain = all(chain == signatures[0] for chain in signatures)
    if same_chain and signatures[0]:
        notes.append('所有干轨插入链和参数相同，分组旁路复听，确认每个声部都受益')
    gains = [s['change']['rms_shift_db'] for s in stems]
    static_only = not any(s['change']['non_gain_change'] for s in stems)
    distinct_send = len({r.get('send_db') for r in rows}) > 1
    distinct_balance = len({(r.get('gain_db',0),r.get('pan',0),tuple(map(tuple,r.get('gain_points',[]))))
                            for r in rows}) > 1
    if not distinct_send and ((static_only and max(gains)-min(gains) < .01)
                              or (same_chain and not distinct_balance)):
        warnings.append('无独立分轨处理证据，核对是否只做了整体增益、统一套链或共享返回')
    return warnings, notes


def audition_move(out, folder, sr, a, before, after, name):
    """A short, level-matched bypass pair. The original files remain untouched."""
    pair = [preview(x, sr) for x in (before,after)]
    if len(before) < .4*sr or any(np.max(abs(x)) < 1e-5 or not np.any(np.ptp(x,axis=0)) for x in pair):
        return dict(target=name, issues=['该段不足 400 ms 或有一版静音，请另选有声段复听'])
    factor = min(1., .95/max(np.max(abs(x)) for x in pair))
    records = [dict(id=k, name=k, source_start_s=a/sr) for k in ('bypass','processed')]
    matched = export(out/folder, 'files', [x*factor for x in pair], records, [])
    return dict(target=name, start_s=a/sr, end_s=(a+len(before))/sr, matched=folder+'/compare.wav',
                issues=matched['issues'])


def apply_effect(spec, x, sr, stage, out, records):
    """Single compensated call. reset=False across independent calls can shift audio."""
    sys.path.insert(0, str(fx.CACHE/f'deps{sys.version_info.major}{sys.version_info.minor}'))
    from pedalboard import load_plugin
    key = spec['effect']
    path = fx.plugin(key)
    if not path.is_file():
        raise ValueError('缺少指定的本机效果器 '+str(path))
    v = load_plugin(str(path))
    settings = spec.get('settings', {})
    for name, val in settings.items():
        if name not in v.parameters:
            raise ValueError(f'{key} 不存在 {name}，请先运行 fx.py params')
        setattr(v, name, val)
    wet = fx.MIX.get(key, [])
    for name in wet:
        v.parameters[name].raw_value = 1.
    expected = {name:v.parameters[name].raw_value for name in [*settings,*wet]}
    if wet:
        v(np.zeros((2,4096),dtype=np.float32), sr, buffer_size=512, reset=True)
        time.sleep(3.5 if key in ('seventh','stage') else .35)
    preroll = round(.2*sr)
    inp = np.pad(x.T, ((0,0),(preroll,0)))
    y = v(np.ascontiguousarray(inp), sr, buffer_size=512, reset=True).T[preroll:].copy()
    if y.shape != x.shape:
        raise ValueError(f'{key} 返回通道数或长度不符')
    stats(y)
    actual = {n:dict(display=str(getattr(v,n)), normalized=float(v.parameters[n].raw_value))
              for n in expected}
    if any(abs(actual[n]['normalized']-val) > .001 for n,val in expected.items()):
        raise ValueError(f'{key} 部分参数渲染前后不一致，请核查插件')
    if any(actual[n]['normalized'] < .999 for n in wet):
        raise ValueError(f'{key} 全湿未生效')
    if any(p.raw_value > .5 for n,p in v.parameters.items() if n in
           ('bypass','global_bypass','max_bypass','host_bypass')):
        raise ValueError(f'{key} 插件处于旁路')
    file = out/'states'/f'{len(records)+1:02d}-{key}.vstpreset'
    if not file.write_bytes(v.preset_data):
        raise ValueError(f'{key} 未能保存效果器状态')
    records.append(dict(stage=stage, effect=key, plugin=fx.FX[key], requested=settings, actual=actual,
                        reported_latency_samples=v.reported_latency_samples,
                        state=file.relative_to(out).as_posix(), sha256=digest(file), **change(x,y)))
    return y


def measure(path, x):
    """Meter the written floating-point WAV, at its native sample rate."""
    p = subprocess.run(['ffmpeg','-nostdin','-hide_banner','-nostats','-i',str(path),
                        '-af','loudnorm=print_format=json','-f','null','-'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600,
                       creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    log = p.stderr.decode('utf8','replace')
    if p.returncode or '{' not in log:
        raise ValueError('FFmpeg 响度测量失败 '+log[-300:])
    meter = json.JSONDecoder().raw_decode(log[log.rindex('{'):])[0]
    def finite(value):
        return float(value) if math.isfinite(float(value)) else None
    peak, rms = stats(x)
    mono = x.mean(axis=1)
    return dict(file=path.name, sha256=digest(path), lufs_i=finite(meter['input_i']),
                true_peak_dbtp=finite(meter['input_tp']), peak_dbfs=db(peak), rms_dbfs=db(rms),
                crest_db=db(peak/rms), mono_delta_db=db(np.sqrt(np.mean(mono**2))/rms))


def preview(x, sr):
    return x.copy() if sr == SR else resample_poly(x, SR, sr, axis=0)


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False),encoding='utf8')


def render(plan_path, out):
    plan = json.loads(plan_path.read_text(encoding='utf-8-sig'))
    validate(plan)
    out.mkdir(parents=True, exist_ok=False)
    (out/'states').mkdir()
    (out/'tracks').mkdir()
    effects, stems, warnings = [], [], []
    probes, comparisons = [], []
    sr = None
    used = set()
    for i, row in enumerate(plan['stems']):
        file = (plan_path.parent/row['file']).resolve(strict=True)
        if file in used:
            raise ValueError('重复引用同一分轨')
        used.add(file)
        stamp = digest(file)
        rate, x = source(file)
        if sr is None:
            sr, frames = rate, len(x)
            tail = round(plan.get('tail_s',5)*sr)
            shape = (frames+tail, 2)
            raw, dry, send = [np.zeros(shape,dtype=np.float32) for _ in range(3)]
        if (rate, len(x)) != (sr, frames):
            raise ValueError('采样率或长度不一致，请重新导出同轴等长分轨')
        raw[:frames] += x
        before = np.pad(x, ((0,tail),(0,0)))
        del x
        signal = trim_pan(before, row.get('gain_db',0), row.get('pan',0))
        for effect in row.get('fx', []):
            signal = apply_effect(effect,signal,sr,'stem:'+row['id'],out,effects)
        ride_delta=None
        if 'gain_points' in row:
            adjusted=ride(signal,row['gain_points'],sr,frames)
            ride_delta=stem_change(signal,adjusted,sr)
            if 'listen' not in ride_delta or ride_delta['delta_db_rel'] <= -80:
                warnings.append(row['id']+' 局部增益没有可辨认的信号变化，请核对拍位')
            else:
                a=max(0,min(round(ride_delta['listen']['start_s']*sr)-2*sr,len(signal)-4*sr))
                probes.append((f'gain-{i+1:02d}',a,adjusted[a:a+4*sr]-signal[a:a+4*sr],row['id']))
            signal=adjusted
            del adjusted
        delta = stem_change(before, signal, sr)
        if 'listen' in delta and delta['delta_db_rel'] > -80:
            a = max(0, min(round(delta['listen']['start_s']*sr)-2*sr, len(signal)-4*sr))
            probes.append((f'dry-{i+1:02d}',a,signal[a:a+4*sr]-before[a:a+4*sr],row['id']))
        del before
        dry += signal
        if 'send_db' in row:
            send += signal * 10**(row['send_db']/20)
        dest = out/'tracks'/f'{i+1:02d}.wav'
        wavfile.write(dest,sr,signal)
        stems.append(dict(id=row['id'],file=str(file),sha256=stamp,change=delta,
                          processed=dest.relative_to(out).as_posix(),processed_sha256=digest(dest)))
        if ride_delta is not None:
            stems[-1]['gain_change']=ride_delta
        row['file'] = str(file)
        del signal
    findings, review_notes = review_mix(stems, effects, plan['stems'])
    warnings.extend(findings)
    save(out/'recipe.json',plan)
    mix, wet_info = dry, None
    if 'return' in plan:
        stats(send)
        wet = apply_effect(plan['return'],send,sr,'return',out,effects)
        status, notes = fx.inspect_return(preview(send,sr),preview(wet,sr),
                                          delay=plan['return']['effect']=='delay')
        warnings.extend(notes)
        wavfile.write(out/'return.wav',sr,wet)
        wet_info = dict(file='return.wav',sha256=digest(out/'return.wav'),tail=status)
        mix = dry+wet
        a = max(0, min(int(np.argmax(abs(wet)))//2-2*sr, len(mix)-4*sr))
        comparisons.append(audition_move(out,'moves/return',sr,a,dry[a:a+4*sr],mix[a:a+4*sr],'return'))
        del wet
    del send, dry
    for folder,a,diff,name in probes:
        current = mix[a:a+len(diff)]
        bypass = current-diff
        pair = audition_move(out,'moves/'+folder,sr,a,bypass,current,name)
        pair['scope']='local_gain' if folder.startswith('gain-') else 'dry_strip'
        if 'matched' in pair and not change(bypass,current)['non_gain_change']:
            review_notes.append(name+' 在该选段只见整体电平变化，请另听与其他声部重叠处')
        comparisons.append(pair)
    probes.clear()
    master = mix
    for effect in plan['master']:
        master = apply_effect(effect,master,sr,'master',out,effects)
    ceiling = plan.get('ceiling_dbtp', -1)
    stages = {}
    trim = 0.
    for key, data in [('raw',raw), ('mix',mix), ('master',master)]:
        path = out/(key+'.wav')
        wavfile.write(path,sr,data)
        rec = measure(path,data)
        if key == 'master' and rec['true_peak_dbtp'] is not None and rec['true_peak_dbtp'] > ceiling:
            trim = ceiling-rec['true_peak_dbtp']-.1
            master = master * 10**(trim/20)
            wavfile.write(path,sr,master)
            rec = measure(path,master)
        if rec['true_peak_dbtp'] is None or rec['lufs_i'] is None:
            warnings.append(key+' 无有效响度或真峰值，请复核长度和门限')
        elif key == 'master' and rec['true_peak_dbtp'] > ceiling:
            warnings.append('母带超过指定真峰值上限')
        elif key == 'mix' and rec['true_peak_dbtp'] >= 0:
            warnings.append('混音真峰值达到满幅，建议为后级保留余量')
        stages[key] = rec
    changes = {}
    for key, before, after in (('mix',raw,mix),('master',mix,master)):
        try:
            changes[key] = evidence(before,after,sr)
        except ValueError as exc:
            changes[key] = change(before,after)
            warnings.append(key+' '+str(exc))
        else:
            if changes[key]['coverage']['local_only']:
                review_notes.append(key+' 变化集中在局部，复听其余有声段并说明保留理由')
    master_review = master_check(mix,master,sr)
    if (stereo := master_review.get('stereo')):
        warnings.append(f"母带 {stereo['start_s']:g} 秒附近{stereo['issue']}，请复核立体声路由")
    elif master_review['review']:
        warnings.append('母带配平后未确认动态或音色变化，复核旁路、时序与实际目的')
    focus = round((stereo['start_s'] if stereo else master_review['listen_s'])*sr)
    a = max(0,min(focus-2*sr,len(mix)-4*sr))
    comparisons.append(audition_move(out,'moves/master',sr,a,mix[a:a+4*sr],master[a:a+4*sr],'master'))
    for move in comparisons:
        review_notes.extend(move['issues'])
    start = round(plan.get('preview_start_s',0)*sr)
    end = min(start+round(plan.get('preview_seconds',20)*sr), len(raw))
    if end-start < sr*.4:
        raise ValueError('试听范围无效或少于 400 ms')
    clips = [preview(x[start:end],sr) for x in (raw,mix,master)]
    factor = min(1., .95/max(stats(x)[0] for x in clips))
    matched = export(out/'matched','files',[x*factor for x in clips],
                     [dict(id=k,name=k,source_start_s=start/sr) for k in stages],[])
    warnings.extend(matched['issues'])
    for row in stems:
        if digest(Path(row['file'])) != row['sha256']:
            raise ValueError(row['id']+' 渲染期间原分轨发生变化，请重新导出')
    report = dict(stems=stems, sample_rate=sr, source_frames=frames, tail_frames=tail, stages=stages,
                  recipe_sha256=digest(out/'recipe.json'),
                  effects=effects, changes=changes, wet_return=wet_info, master_trim_db=trim,
                  comparisons=comparisons, review_notes=review_notes, master_review=master_review,
                  ceiling_dbtp=ceiling, matched='matched/compare.wav', preview_trim_db=db(factor),
                  warnings=warnings, passed=not warnings,
                  scope='本机离线分轨和母带。去除单一增益后的残差仅证明信号不同，需复听音质、相位和动态。未操作宿主或推子。')
    save(out/'report.json',report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan',type=Path)
    parser.add_argument('--out',required=True,type=Path)
    parser.add_argument('--worker',action='store_true',help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.out.exists():
        raise ValueError('请使用新目录，禁止覆盖原件')
    if args.worker:
        report = render(args.plan,args.out)
        emit(dict(report=str(args.out/'report.json'), stages=report['stages'], changes=report['changes'],
                  comparisons=report['comparisons'], review_notes=report['review_notes'],
                  passed=report['passed'], warnings=report['warnings']))
        return 0 if report['passed'] else 2
    result = subprocess.run([sys.executable,'-IB','-X','utf8',str(HERE),'--worker',*sys.argv[1:]],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=3600,
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode not in (0,2):
        raise ValueError((result.stdout+result.stderr).decode('utf8','replace')[-800:]
                         or f'独立效果器进程退出 {result.returncode}')
    sys.stdout.buffer.write(result.stdout)
    return result.returncode


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        emit(dict(error=str(exc)))
        sys.exit(1)
