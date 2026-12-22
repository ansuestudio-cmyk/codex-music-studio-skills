"""Draft or check one isolated, pitched line against a synchronous tempo map.

The audio event sequence is estimated without consulting MIDI pitches. Never
stretch the timing to improve the match. Retain gaps, uncertain areas and rests.
"""
import argparse
import collections
import json
import math
from pathlib import Path
import sys

import mido
import numpy as np
from scipy.ndimage import median_filter, uniform_filter1d
from scipy.signal import find_peaks

sys.path.insert(0, str(Path(__file__).resolve().parent))
import listen_io
import piano_line
import harmony
from listen_score import _Clock, position
from timbre import _pitch
from performance import decode
from score import Bars, read_notes

RATE = 12000
HOP = 120


def _measure(x, center):
    """Short windows avoid common subharmonics across transitions. Allow
    longer windows only for low notes, whose periods need more samples.
    """
    for half, scale, ceiling in ((240, 1, 1800), (480, 1, 125), (780, 2, 100)):
        # _pitch searches down to 40 Hz. Changing the nominal rate expands
        # its lag search; undo that scale before using the physical frequency.
        frame = x[center-half:center+half].T
        hz, quality = _pitch(frame, RATE*scale)
        if hz and quality >= .78 and 25 <= hz/scale <= ceiling:
            return 69 + 12*math.log2(hz/scale/440.)
    return np.nan


def _harmonic_caution(x, hz):
    """A shared period can imply an absent bass note in e.g. a fifth."""
    size = min(len(x), round(.18*RATE))
    if size*hz < 3*RATE:
        return None
    i = (len(x)-size)//2
    frame = x[i:i+size]
    y = (frame-frame.mean(axis=0))*np.hanning(size)[:,None]
    # Sum channel powers, so opposite polarities cannot erase the fundamental.
    power = np.sum(abs(np.fft.rfft(y,axis=0))**2,axis=1)
    freq = np.fft.rfftfreq(size,1/RATE)
    def present(order):
        band = abs(freq-hz*order) <= max(RATE/size, .04*hz*order)
        return np.any(power[band] > .01*power.max())
    if present(1):
        return None
    if present(2) and present(3):
        return 'weak_fundamental'
    return 'unsupported_period'


def _reattacks(x, hz):
    """Look for narrow, deep valleys with a fresh attack inside a stable run."""
    if len(x) < 12*HOP:
        return
    # Smooth over a cycle before measuring valleys, especially for bass.
    period = RATE/hz
    env = uniform_filter1d(np.mean(x*x,axis=1), max(36,round(period)))
    dips = find_peaks(-env, distance=6*HOP)[0]
    for i in dips:
        if i < 5*HOP or i > len(x)-5*HOP:
            continue
        left = env[i-5*HOP:i-2*HOP].mean()
        right = env[i+2*HOP:i+5*HOP].mean()
        if env[i] > .06*min(left,right) or env[i+2*HOP] < .5*right:
            continue
        # A continuous carrier can be a duck, tremolo or expression change.
        # Compare equal-phase windows on either side, excluding the valley.
        lag = round(round(6*HOP/period)*period)
        a = i - lag//2 - HOP
        before = x[a:a+2*HOP]
        after = x[a+lag:a+lag+2*HOP]
        norm = math.sqrt(float(np.sum(before**2)*np.sum(after**2)))
        if norm and np.sum(before*after) < .98*norm:
            yield round(i/HOP)


def _bass_start(a, b, keys, energy, active):
    """A bass period may not become measurable until after its attack.
    Only extend into unpitched hops after a clear local energy rise.
    """
    level = np.median(energy[a:min(a+6,b)])
    left = a
    while left > max(0,a-5) and keys[left-1] < 0:
        if not active[left-1] or energy[left-1] < .15*level:
            return left
        left -= 1
    return left if left == 0 else a


def trace(x, sr, start=0.):
    """Return robust runs at 10 ms stride. Require energy in the central hop."""
    x = np.asarray(x, dtype=float)
    if (x.ndim not in (1,2) or (x.ndim == 2 and x.shape[1] not in (1,2))
            or not np.isfinite(x).all() or len(x) < .1*sr):
        raise ValueError('请检查声道、音频时长或非有限采样值')
    x = x.reshape(len(x), -1)
    x = listen_io.resample(x-x.mean(axis=0), sr, RATE)
    count = len(x)//HOP
    energy = np.mean(x[:count*HOP].reshape(count,-1)**2,axis=1)
    if energy.max() < 1e-12:
        raise ValueError('无有效声音')
    active = energy > energy.max()*1e-4
    phase = np.pad(x, ((780,780),(0,0)))
    values = np.full(count, np.nan)
    for i in np.flatnonzero(active):
        values[i] = _measure(phase, 780+i*HOP+HOP//2)
    smooth = median_filter(np.where(np.isfinite(values), values, -1.),size=3,mode='nearest')
    keys = np.rint(smooth).astype(int)
    # A slightly detuned note need not alternate between two semitones.
    for i in np.flatnonzero(keys >= 0):
        if i and keys[i-1] >= 0 and abs(smooth[i]-keys[i-1]) < .68:
            keys[i] = keys[i-1]
        elif (not i or keys[i-1] < 0) and abs(smooth[i]-keys[i]) > .35:
            # A vibrato may begin on the far side of a rounding boundary.
            initial = smooth[i:i+10]
            if np.ptp(initial) < 1.4:
                keys[i] = round(float(np.median(initial)))
    keys[~active] = -1
    # Fill only short pitch dropouts with active energy between equal keys.
    for i in range(1,count-1):
        if keys[i] == -1 and active[i] and keys[i-1] >= 0:
            for j in range(i+1, min(count,i+4)):
                if not active[j]:
                    break
                if keys[j] >= 0:
                    if keys[j] == keys[i-1]:
                        keys[i:j] = keys[j]
                    break
    runs = np.r_[0, np.flatnonzero(np.diff(keys))+1, count]
    notes, cautions = [], []
    covered = np.zeros(count, dtype=bool)
    def time(i):
        return round(start+i*HOP/RATE,6)
    for a,b in zip(runs,runs[1:]):
        key = int(keys[a])
        good = values[a:b]
        good = good[np.isfinite(good)]
        if key < 0 or b-a < 5 or len(good)<3:
            continue
        # Continuous pitch movement through a semitone is not a stable attack.
        q = len(good)//4
        if (q >= 2 and abs(np.median(good[:q])-np.median(good[-q:])) > .5
                and abs(good[-q]-good[q]) > .25):
            cautions.append(dict(time=time(a), off=time(b), kind='glide'))
            continue
        median = float(np.median(good))
        key = round(median)
        hz = 440*2**((median-69)/12)
        segment = x[a*HOP:b*HOP]
        caution = _harmonic_caution(segment,hz)
        if caution:
            cautions.append(dict(time=time(a), off=time(b), kind=caution))
            if b-a < 9 or caution == 'unsupported_period':
                continue  # Suspect common period at a note transition.
        start_hop = _bass_start(a,b,keys,energy,active) if hz < 100 else a
        splits = [a, *(a+i for i in _reattacks(segment,hz)), b]
        for left,right in zip(splits,splits[1:]):
            if left != a:
                cautions.append(dict(time=time(left), off=time(right), kind='reattack'))
            observed = values[left:right]
            observed = observed[np.isfinite(observed)]
            if not observed.size:
                continue
            onset = start_hop if left == a else left
            notes.append(dict(time=time(onset), off=time(right), key=key,
                              cents=round(float(100*(np.median(observed)-key)),1),
                              span_cents=round(float(100*np.ptp(observed)),1)))
            if onset < left:
                notes[-1]['periodic_from'] = time(left)
            covered[onset:right] = True
    uncertain = active & ~covered
    edges = np.flatnonzero(np.diff(np.r_[False,uncertain,False]))
    gaps = [[time(a),time(b)] for a,b in edges.reshape(-1,2) if b-a >= 4]
    return dict(events=notes, uncertain_s=gaps, cautions=cautions, active_frames=int(active.sum()),
                unmatched_active_frames=int(uncertain.sum()))


def align(reference, candidate):
    """Monotonic edit alignment. Never use a lost note to shift the entire rest."""
    n,m = len(reference),len(candidate)
    if max(n,m)>1800:
        raise ValueError('音符过多，请缩短选段或拆出单独旋律')
    costs = np.empty((n+1,m+1))
    costs[:,0] = np.arange(n+1)
    costs[0] = np.arange(m+1)
    ops = np.zeros_like(costs, dtype='uint8')
    ops[1:,0], ops[0,1:] = 1,2
    for i,a in enumerate(reference,1):
        for j,b in enumerate(candidate,1):
            lag = abs(b['time']-a['time'])
            pitch = .72 if b['key']!=a['key'] else 0.
            match = costs[i-1,j-1]+lag/.16+pitch if lag<=.18 else math.inf
            choices = match, costs[i-1,j]+1, costs[i,j-1]+1
            code = min(range(3), key=choices.__getitem__)
            ops[i,j],costs[i,j] = code,choices[code]
    pairs = []
    i,j = n,m
    while i or j:
        code = ops[i,j]
        pairs.append((reference[i-1] if code!=2 else None, candidate[j-1] if code!=1 else None))
        i -= int(code!=2)
        j -= int(code!=1)
    return list(reversed(pairs))


def review(reference, candidate, clock):
    rows = []
    for a,b in align(reference,candidate):
        t = (a or b)['time']
        row = dict(time=round(t,5), position=position(dict(tempo=clock.tempo),t),
                   actual_position=position(dict(tempo=clock.tempo),b['time']) if b else None,
                   reference=a, actual=b, flags=[])
        if a is None or b is None:
            row['flags'].append('extra' if a is None else 'missing')
        else:
            row.update(onset_ms=round((b['time']-t)*1000,1),
                       end_ms=round((b['off']-a['off'])*1000,1))
            if a['key']!=b['key']:
                row['flags'].append('pitch')
            if abs(row['onset_ms'])>=40:
                row['flags'].append('timing')
            if (a.get('length_estimated') and 'tick' in b) or (b.get('length_estimated') and 'tick' in a):
                row['release_review'] = 'estimated_piano_tail'
            elif abs(row['end_ms'])>=100:
                row['flags'].append('end')
        rows.append(row)
    return dict(events=rows, flags=dict(collections.Counter(f for row in rows for f in row['flags'])))


def draft(midi, clock, events, path):
    if not events or not clock.tempo:
        raise ValueError('导出草稿需稳定音和已确认的起始速度与拍号')
    seq = mido.MidiFile(type=1,ticks_per_beat=midi.ticks_per_beat)
    grid = seq.add_track('Original tempo')
    # Reuse MIDI's original note-free timeline, including tempo/meter changes.
    elapsed = 0
    for msg in mido.merge_tracks(midi.tracks):
        elapsed += msg.time
        if msg.type in ('set_tempo','time_signature','key_signature','marker','end_of_track'):
            grid.append(msg.copy(time=elapsed))
            elapsed = 0
    track = seq.add_track('Pitch draft')
    last = 0
    for note in events:
        a,b = clock.tick(note['time']),clock.tick(note['off'])
        if a < last or b<=a:
            raise ValueError('弱起早于 MIDI 起点或 PPQ 太低，请修正时间轴')
        track.append(mido.Message('note_on',note=note['key'],velocity=80,time=a-last))
        track.append(mido.Message('note_off',note=note['key'],velocity=0,time=b-a))
        last=b
    with path.open('xb') as stream:
        seq.save(file=stream)


def chord_review(args, routes, bars, clock):
    if not args.render or args.draft or getattr(args,'piano_line',False):
        raise ValueError('和声复核需提供 --render，不能同时生成单音草稿或启用钢琴单线')
    events,issues=read_notes(routes,bars)
    lanes={f'{t}@{r}':notes for (t,r),notes in events.items()}
    if args.lane and args.lane not in lanes:
        raise ValueError('请选择和弦所在声部 '+', '.join(lanes))
    notes=[(clock.seconds(n.start),clock.seconds(n.end),n.key,n.start,lane)
           for lane,part in lanes.items() if not args.lane or lane==args.lane for n in part]
    warnings=list(bars.warnings)
    if issues:
        warnings.append('MIDI 存在音符配对歧义')
    if not args.lane and len(lanes)>1:
        warnings.append('结果列出同拍所有声部，先用 --lane 限定和弦轨再修改')
    clips,originals=[],[]
    frames=round(args.seconds*harmony.RATE)
    for path in (args.reference,args.render):
        x,meta=listen_io.source(path,args.start,args.start+args.seconds)
        originals.append((x,meta['sample_rate']))
        clip=listen_io.resample(x,meta['sample_rate'],harmony.RATE)
        clips.append(clip[:frames])
    frames=min(map(len,clips))
    diff=harmony.compare(clips[0][:frames],clips[1][:frames],harmony.RATE,args.start)
    for r in diff:
        mid=round((r['start_s']+r['end_s'])/2,6)
        held=[dict(key=k,tick=tick,lane=lane) for on,off,k,tick,lane in notes if on<=mid<off]
        r.update(focus_s=mid,position=position(dict(tempo=clock.tempo),mid),active_midi=held)
        # A missing low key may have been moved an octave up. The upper
        # peak may instead be a harmonic, so keep this outside the detections.
        if r['side']=='reference' and not any(n['key']==r['key'] for n in held):
            related=[n for n in held if abs(n['key']-r['key'])==12]
            if related:
                r['check_octave']=related
    counts=dict(collections.Counter(r['side'] for r in diff))
    out=dict(chords=dict(flags=counts,events=diff),warnings=warnings,
             start=args.start,end=args.start+args.seconds,needs_review=bool(diff or warnings),
             scope='仅供独立持续和声轨复听。reference 和 render 表示该侧较强的音高线索，'
                   '不等于实际演奏的键。泛音、转位、踏板、叠八度与音色变化会误报或漏报。')
    args.out.mkdir(parents=True,exist_ok=False)
    out['clips']=harmony.excerpts(originals,args.start,diff,args.out)
    listen_io.save(args.out/'review.json',out)
    return out


def run(args):
    if (not all(math.isfinite(v) and v>=0 for v in (args.start,args.offset,args.seconds))
            or not .1<=args.seconds<=60):
        raise ValueError('起点与 MIDI 偏移须非负，选段 0.1–60 秒')
    end = args.start+args.seconds
    midi = mido.MidiFile(args.midi)
    routes,_ = decode(midi)
    bars = Bars(midi,args.pickup_ticks)
    clock = _Clock(midi,bars,args.offset)
    if getattr(args,'chords',False):
        return chord_review(args,routes,bars,clock)
    analyze = piano_line.trace if getattr(args,'piano_line',False) else trace
    def read(path):
        x,meta = listen_io.source(path,args.start,end)
        return analyze(x,meta['sample_rate'],meta['start_s'])
    source = read(args.reference)
    warnings = list(bars.warnings)
    report = dict(reference=source, start=args.start, end=end, warnings=warnings,
                  scope='仅供孤立单声部复听。自动估计的音头与音尾不等同于按键，滑音、气声、串音与和弦须另听。')
    if not source['events']:
        warnings.append('参考没有足够稳定的单音，检查选段和分离质量')
    if source.get('mode')=='piano_line':
        report['length_policy'] = '钢琴按新敲键与余振估算时值。MIDI 松键与余音之差只供复听，踏板和指法需另核。'
    def check_pitch(take, label):
        if any(abs(e['cents'])>35 or e.get('span_cents',0)>80 for e in take['events']):
            warnings.append(label+'接近半音边界或有较大音高起伏，先听弯音、颤音和滑音')
        kinds = {c['kind'] for c in take['cautions']}
        if kinds & {'weak_fundamental','unsupported_period'}:
            warnings.append(label+'基频较弱，可能是缺基频、叠音或过渡处误判，请复核 cautions')
        if 'reattack' in kinds:
            warnings.append(label+'疑似同音重奏，需排除闪避、颤音或音量变化，见 cautions')
        if 'glide' in kinds:
            warnings.append(label+'存在持续音高变化，未把中间经过的半音写成独立音符，见 cautions')
        if 'partial_overlap' in kinds:
            warnings.append(label+'的钢琴泛音归属不清，请排查和弦、踏板和上一音余振，见 cautions')
    check_pitch(source,'参考')
    if source['uncertain_s']:
        warnings.append('参考存在未确认的发声区间，见 uncertain_s')
    if args.lane:
        parts, issues = read_notes(routes,bars)
        lanes = {f'{t}@{r}':v for (t,r),v in parts.items()}
        if args.lane not in lanes:
            raise ValueError('请选择源轨号@端口:通道，当前可用 '+', '.join(lanes))
        notes = lanes[args.lane]
        if issues:
            warnings.append('MIDI 存在音符配对歧义，请核对原谱')
        selected = []
        for note in notes:
            a,b = clock.seconds(note.start),clock.seconds(note.end)
            if a>=end or b<=args.start:
                continue
            selected.append(dict(time=max(args.start,a), off=min(end,b),key=note.key,
                                 tick=note.start, carry_in=a<args.start, continues=b>end))
        if any(b['time'] < a['off'] for a,b in zip(selected,selected[1:])):
            raise ValueError('选中声部有重叠音，请先拆出单声部分析副本，保留原工程连奏')
        if any(n['carry_in'] or n['continues'] for n in selected):
            warnings.append('选段边界截断了 MIDI 音符，截取处不能当作实际按键或松键时间')
        if any(msg.type=='pitchwheel' and msg.pitch for _,_,_,msg in routes[args.lane.split('@')[1]]):
            warnings.append('所选通道有弯音，按键音高未计入音高轮和音源弯音范围')
        report['midi'] = review(source['events'],selected,clock)
    if args.render:
        rendered = read(args.render)
        check_pitch(rendered,'重奏')
        report['render'] = review(source['events'],rendered['events'],clock)
        report['render']['uncertain_s'] = rendered['uncertain_s']
        report['render']['cautions'] = rendered['cautions']
        if rendered['uncertain_s'] or not rendered['events']:
            warnings.append('重奏中存在未确认的发声，需独听复核')
    if not args.lane and not args.render and not args.draft:
        raise ValueError('请选择 --lane、--render 或 --draft')
    args.out.mkdir(parents=True, exist_ok=False)
    if args.draft and source['events']:
        draft(midi,clock,source['events'],args.out/'draft.mid')
        report['draft']='draft.mid'
    report['needs_review'] = bool(warnings or any(report.get(k,{}).get('flags') for k in ('midi','render')))
    listen_io.save(args.out/'review.json',report)
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference',type=Path)
    parser.add_argument('midi',type=Path)
    parser.add_argument('--lane')
    parser.add_argument('--render',type=Path)
    parser.add_argument('--draft',action='store_true')
    parser.add_argument('--piano-line',action='store_true',help='按敲键与余振检查独立钢琴单旋律')
    parser.add_argument('--chords',action='store_true',help='比较同轴的独立持续和声轨与重奏')
    parser.add_argument('--start',type=float,default=0)
    parser.add_argument('--seconds',type=float,required=True)
    parser.add_argument('--offset',type=float,default=0)
    parser.add_argument('--pickup-ticks',type=int,default=0)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        r = run(args)
        summary = {k:r[k]['flags'] for k in ('midi','render','chords') if k in r}
        amount = dict(chord_cues=len(r['chords']['events'])) if args.chords else dict(notes=len(r['reference']['events']))
        print(json.dumps(dict(**amount, flags=summary,
                              warnings=r['warnings'], report=str(args.out/'review.json')),ensure_ascii=False))
        sys.exit(2 if r['needs_review'] else 0)
    except (ValueError, OSError, EOFError, KeyError, IndexError) as exc:
        print(json.dumps(dict(error=str(exc)),ensure_ascii=False))
        sys.exit(1)
