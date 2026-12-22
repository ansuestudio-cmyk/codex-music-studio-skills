"""Recover relative accents from a monophonic draft using three real preset renders."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import wave

import mido
import numpy as np
from scipy.io import wavfile

LEVELS = (52, 80, 108)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_draft(path):
    seq = mido.MidiFile(path)
    if seq.type == 2 or seq.ticks_per_beat <= 0:
        raise ValueError('需要同步 PPQ 的单旋律草稿')
    voice = [t for t in seq.tracks if any(not m.is_meta for m in t)]
    if len(voice) != 1:
        raise ValueError('仅处理一条单旋律草稿')
    notes, active, time = [], None, 0.
    for msg in seq:
        time += msg.time
        if msg.is_meta:
            continue
        if msg.type not in ('note_on','note_off') or msg.channel != 0:
            raise ValueError('需使用原始单线草稿，不改写控制、叠音或多通道')
        if msg.type == 'note_on' and msg.velocity:
            if active is not None or msg.velocity != 80:
                raise ValueError('已有强弱或复音，只处理力度为 80 的单线草稿')
            active = (time, msg.note)
        else:
            if active is None or msg.note != active[1] or time <= active[0]:
                raise ValueError('按键与松键不配对')
            notes.append((active[0],time,msg.note))
            active = None
    if active is not None or len(notes) < 4 or time > 600:
        raise ValueError('至少 4 个完整音，时间不得超过 600 秒')
    return seq, notes


def velocities(seq, values):
    targets = [m for t in seq.tracks for m in t if m.type=='note_on' and m.velocity]
    if len(values) != len(targets):
        raise ValueError('音符数量不一致')
    for msg, value in zip(targets, values):
        msg.velocity = int(value)


def prepare(draft, out):
    seq, notes = read_draft(draft)
    out.mkdir(parents=True, exist_ok=False)
    for v in LEVELS:
        velocities(seq, [v]*len(notes))
        seq.save(out/f'v{v}.mid')
    return dict(notes=len(notes), levels=list(LEVELS))


def measure(path, notes):
    try:
        sr, raw = wavfile.read(path, mmap=True)
    except ValueError:
        sr, raw = wavfile.read(path)
    if (not 8000 <= sr <= 192000 or raw.ndim not in (1,2)
            or (raw.ndim==2 and raw.shape[1] not in (1,2)) or raw.dtype.kind not in 'if'):
        raise ValueError('需单声道或双声道浮点或有符号 PCM WAV')
    scale = float(2**(8*raw.dtype.itemsize-1)) if raw.dtype.kind=='i' else 1.
    # In signed PCM the highest positive code is below +1.0 after scaling.
    # SciPy also left-aligns packed 24-bit samples in a 32-bit container.
    ceiling = 1.
    if raw.dtype.kind == 'i':
        width = raw.dtype.itemsize
        if width == 4:
            try:
                with wave.open(str(path), 'rb') as audio:
                    width = audio.getsampwidth()
            except (wave.Error, EOFError):
                # When the container is ambiguous, cover both 24 and 32 bits.
                width = 3
        ceiling = 1. - 2.**(1-8*width)
    levels = []
    win = round(sr*.022)
    for start, end, _ in notes:
        a = max(0, round(sr*(start-.012)))
        b = round(sr*min(start+.125, end))
        if b > len(raw):
            raise ValueError(f'{path.name} 未覆盖待测音头')
        x = raw[a:b].astype(float)/scale
        if not np.isfinite(x).all() or np.any(x >= ceiling) or np.any(x <= -1):
            raise ValueError(f'{path.name} 存在满幅或无效数值，请复核原电平')
        power = [np.mean(x[i:i+win]**2) for i in range(0,len(x)-win+1,win//4)]
        levels.append(float(10*np.log10(1e-12+np.mean(sorted(power)[-3:]))) if len(power)>=3 else -120.)
    return np.asarray(levels)


def stem(folder, mid):
    data = json.loads((folder/'report.json').read_bytes())
    path = folder/'stem.wav'
    if (data.get('source_sha256') != digest(mid) or data.get('sha256') != digest(path)
            or data.get('common_trim_db',0) != 0):
        raise ValueError(f'{folder.name} 的 MIDI、整轨录音或增益与记录不一致')
    return path, data.get('id')


def infer(target, lo, mid, hi):
    good = ((mid-lo>.6) & (hi-mid>.6) & (hi-lo>2)
            & (lo>-75) & (target>-75))
    enough = good.sum() >= max(4, .6*len(good))
    offset = float(np.median((target-mid)[good])) if enough else None
    proposal = np.full(len(target),80)
    if enough:
        for i in np.flatnonzero(good):
            proposal[i] = round(np.interp(target[i]-offset, [lo[i],mid[i],hi[i]], LEVELS))
    return good, offset, proposal


def fit(draft, reference, renders, out, after=None):
    seq, notes = read_draft(draft)
    y = measure(reference, notes)
    levels, ids = [], []
    for v in LEVELS:
        velocities(seq,[v]*len(notes))
        buffer = io.BytesIO()
        seq.save(file=buffer)
        midi = renders/f'v{v}.mid'
        if midi.read_bytes() != buffer.getvalue():
            raise ValueError('试奏 MIDI 与草稿不对应')
        path, preset = stem(renders/f'v{v}',midi)
        ids.append(preset)
        levels.append(measure(path, notes))
    if any(i!=ids[0] for i in ids):
        raise ValueError('三次试奏的预设 ID 不一致')
    good, offset, values = infer(y,*levels)
    velocities(seq,values)
    usable = bool(np.any(values!=80))
    result = dict(notes=len(notes), responsive=int(good.sum()), offset_db=offset,
                  draft_sha256=digest(draft), reference_sha256=digest(reference),
                  preset_id=ids[0], status='audition' if usable else 'no_change',
                  events=[dict(start_s=start,key=key,velocity=int(v),responsive=bool(g))
                          for (start,_,key),v,g in zip(notes,values,good)])
    if not usable:
        result['reason']='没有可靠的相对力度变化，核实预设映射、起音同步和声部独立性'
    if after:
        if not usable:
            raise ValueError('没有可核对的改动')
        proposed = after.parent/'touch.mid'
        buf = io.BytesIO()
        seq.save(file=buf)
        if proposed.read_bytes()!=buf.getvalue():
            raise ValueError('试调谱与本轮结果不符')
        path, preset = stem(after,proposed)
        if preset != ids[0]:
            raise ValueError('复核预设不一致')
        replay = measure(path, notes)
        if (replay[good] <= -75).any():
            raise ValueError('重奏有音头消失')
        def residual(row):
            diff = (y-row)[good]
            return float(np.mean(np.abs(diff-np.median(diff))))
        before, updated = residual(levels[1]),residual(replay)
        result.update(before_db=before,after_db=updated,
                      status='compare_by_ear' if before-updated>.1 else 'keep_original')
    out.mkdir(parents=True,exist_ok=False)
    if usable and not after:
        seq.save(out/'touch.mid')
    (out/'touch.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='action',required=True)
    for action in ('prepare','fit','check'):
        p=sub.add_parser(action)
        p.add_argument('draft',type=Path)
        if action!='prepare':
            p.add_argument('reference',type=Path)
            p.add_argument('renders',type=Path)
        if action=='check':
            p.add_argument('after',type=Path,help='与 touch.mid 同级的重奏目录')
        p.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    if args.action=='prepare':
        result=prepare(args.draft,args.out)
    else:
        result=fit(args.draft,args.reference,args.renders,args.out,getattr(args,'after',None))
    print(json.dumps({k:v for k,v in result.items() if k!='events'},ensure_ascii=False))
    return 2 if result.get('status') in ('no_change','keep_original') else 0


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf8')
    try:
        sys.exit(main())
    except (ValueError,OSError,EOFError,KeyError,TypeError,AttributeError) as exc:
        print(json.dumps(dict(error=str(exc)),ensure_ascii=False))
        sys.exit(1)
