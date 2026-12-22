"""Native timebase I/O. Audition copies are never used as evidence."""
import json
import math
from pathlib import Path
import secrets
import numpy as np
from scipy.io import wavfile
from scipy.signal import resample_poly

import audition
import compare


def finite(v):
    if type(v) not in (float, int) or not math.isfinite(v):
        raise ValueError('时间和数值须为有限数字')
    return v


def read_json(path):
    def check(v):
        if isinstance(v, dict):
            for x in v.values():
                check(x)
        elif isinstance(v, list):
            for x in v:
                check(x)
        elif isinstance(v, float):
            finite(v)
    d = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(d, dict):
        raise ValueError('需要 JSON 对象')
    check(d)
    return d


def save(path, data):
    with path.open('x', encoding='utf8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)


def resample(x, sr, target):
    if sr == target:
        return x
    g = math.gcd(sr, target)
    return resample_poly(x, target//g, sr//g, axis=0)


def stereo(x, sr):
    y = resample(x, sr, audition.SR)
    return np.repeat(y, 2, axis=1) if y.shape[1] == 1 else y


def source(path, start, end):
    path = path.resolve(strict=True)
    if not path.is_file():
        raise ValueError('需要本地音频文件')
    if path.suffix.lower() == '.wav':
        try:
            sr, x = wavfile.read(path, mmap=True)
        except ValueError:  # packed 24 bit
            sr, x = wavfile.read(path)
        channels = x.shape[1] if x.ndim == 2 else 1
        n = len(x)
        x = x[round(start*sr):round((start+60 if end is None else end)*sr)]
        if x.dtype.kind == 'i':
            x = x.astype(float) / (2**(8*x.dtype.itemsize-1))
        elif x.dtype == np.uint8:
            x = (x.astype(float)-128)/128
        x = np.asarray(x, dtype=float).reshape(-1, channels)
    else:
        stream = json.loads(audition.run(['ffprobe','-v','error','-select_streams','a:0',
                        '-show_entries','stream=sample_rate,channels,duration','-of','json',path]))['streams']
        if not stream:
            raise ValueError('文件无音轨')
        sr, channels = (int(stream[0][k]) for k in ('sample_rate','channels'))
        n = round(float(stream[0].get('duration',0))*sr)
        samples = audition.run(['ffmpeg','-nostdin','-v','error','-i',path,'-ss',start,
                        '-t',60 if end is None else end-start,'-map','0:a:0','-f','f64le','-'])
        x = np.frombuffer(samples, '<f8').reshape(-1, channels)
    sr = int(sr)
    if channels not in (1,2) or not 8000 <= sr <= 192000:
        raise ValueError('仅支持 8–192 kHz、单声道或双声道')
    if end is not None and len(x) < round(end*sr)-round(start*sr) - (path.suffix.lower() != '.wav'):
        raise ValueError('选段超出音频末尾')
    audition.stats(x)
    return x, dict(sample_rate=sr, channels=channels, start_s=round(start*sr)/sr,
                   duration_s=len(x)/sr, frames=len(x), file_duration_s=n/sr if n else None)


def load(path):
    plan = read_json(path)
    start, end = finite(plan.get('start', 0)), plan.get('end')
    if start < 0 or end is not None and not 0 < finite(end)-start <= 60.0000001:
        raise ValueError('每次选择 0–60 秒的非空区间')
    tracks = {}
    for key in ('a', 'b'):
        if key == 'b' and key not in plan:
            break
        spec = plan[key]
        if not isinstance(spec,dict) or not isinstance(spec.get('mix'), str):
            raise ValueError('每版需要 mix 文件')
        x, meta = source(path.parent/spec['mix'], start, end)
        stems, info = {}, {}
        for name, item in spec.get('stems', {}).items():
            if not name or name == 'mix':
                raise ValueError('声部名为空或与 mix 冲突')
            item = dict(path=item) if isinstance(item,str) else item
            kind = item.get('kind','original')
            if kind not in ('original','return','estimated','minus','reference'):
                raise ValueError('未知分轨种类')
            y, details = source(path.parent/item['path'], start, end)
            if abs(details['duration_s']-meta['duration_s']) > 1.1/min(details['sample_rate'],meta['sample_rate']):
                raise ValueError('分轨须与本版混音等长并共用时间轴，请核实范围和尾音')
            stems[name] = resample(y, details['sample_rate'], meta['sample_rate'])[:len(x)]
            info[name] = dict(**details,kind=kind)
        minus = spec.get('subtract', [])
        if minus and (not isinstance(minus,list) or any(spec.get(k) is not True for k in
                   ('linear_sum','common_start','unity_stems')) or spec.get('bus_processing',True) is not False):
            raise ValueError('相减须明确同起点、同增益、线性相加、无总线处理')
        for name in minus:
            y = stems[name]
            if (x.shape != y.shape or info[name]['sample_rate'] != meta['sample_rate']
                    or info[name]['kind'] != 'original' or 'minus_'+name in stems):
                raise ValueError('相减只用原始同格式干声，并保留已有轨道')
            z = x-y
            audition.stats(z)
            stems['minus_'+name] = z
            info['minus_'+name] = dict(**meta, kind='minus', derived=True)
        tracks[key] = dict(audio=x,meta=meta,stems=stems,stem_info=info,spec=spec)
    return plan, tracks


def prepare(path, out):
    plan, tracks = load(path)
    order = list(tracks)
    secrets.SystemRandom().shuffle(order)
    # Keep stem names and absolute source positions out of the anonymous directory.
    names = sorted(set().union(*(t['stems'] for t in tracks.values())))
    secrets.SystemRandom().shuffle(names)
    out.mkdir(parents=True,exist_ok=False)
    public = out/'audio'
    public.mkdir()
    private = out/'private'
    private.mkdir()
    issues, mapping, matching = [], {}, {}
    for slot, name in enumerate(['mix']+names):
        tag = 'context' if slot == 0 else f'part{slot:02d}'
        clips, records = [], []
        for i,key in enumerate(order):
            t = tracks[key]
            x = t['audio'] if slot == 0 else t['stems'].get(name)
            if x is None:
                continue
            meta = t['meta'] if slot == 0 else t['stem_info'][name]
            label = f'{tag}-{i+1}'
            z = stereo(x,t['meta']['sample_rate'])
            raw = z.astype('float32')
            wavfile.write(public/(label+'-original.wav'),audition.SR,raw)
            record = dict(name=label,version=key,role=name,source=meta,original=compare.measure(raw))
            if np.max(abs(raw)) >= 1:
                issues.append(label+' 原电平达到满幅，复听前检查播放余量')
            records.append(record)
            mapping[label] = record
            clips.append(z.copy())
        matching[tag] = audition.balance(clips,records,issues,fade_tail=False)
        for rec, audio in zip(records,clips):
            audition.write(public/(rec['name']+'-matched.wav'),audio)
    result = dict(mapping=mapping,matching=matching,issues=issues,
                  format='44100 Hz stereo, original float32, matched PCM16, mono duplicated')
    save(private/'mapping.json',result)
    save(out/'first.template.json', dict(received=False,encoding='',mono=None,range_s=[],
         order=[],prior='',observations=[dict(heard='',time='',role='',direction='',alternative='',confidence='',unknown='')]))
    return dict(clips=len(mapping),status='先听 audio，再保存 first.json，最后读取 private 映射和分析结果')
