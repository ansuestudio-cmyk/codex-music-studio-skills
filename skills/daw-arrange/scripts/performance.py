"""Flag MIDI pedal and dynamics spots for listening. Read only. Channels use port:channel, zero-based ports and one-based channels."""
from pathlib import Path
import argparse,sys,collections,math
import mido
sys.path.insert(0,str(Path(__file__).resolve().parent))
from prefs import emit
def decode(m):
    if m.type==2 or m.ticks_per_beat<=0:raise ValueError('需要同步 PPQ MIDI')
    merged=[];labels={};tempo=500000;last=0;sec=0;tempo_tick=None
    for ti,track in enumerate(m.tracks):
        t=port=0;labels[ti]=track.name
        if getattr(m, 'charset', None) == 'latin1':
            try:labels[ti]=track.name.encode('latin1').decode('utf-8')
            except UnicodeError:pass
        for i,msg in enumerate(track):
            t+=msg.time
            if msg.type=='midi_port':port=msg.port
            if msg.type=='set_tempo' or hasattr(msg,'channel'):merged.append((t,ti,i,port,msg))
    routes=collections.defaultdict(list)
    for tick,ti,i,port,msg in sorted(merged):
        sec+=mido.tick2second(tick-last,m.ticks_per_beat,tempo);last=tick
        if msg.type=='set_tempo':
            if msg.tempo<=0 or (tempo_tick==tick and tempo!=msg.tempo):
                raise ValueError(f'tick {tick} 速度无效或多轨速度冲突，请核对速度图')
            tempo=msg.tempo;tempo_tick=tick
        else:routes[f'{port}:{msg.channel+1}'].append((tick,sec,ti,msg))
    return routes,labels
def disagreements(points):
    # A track can itself contain several values at this tick.
    from itertools import groupby
    for tick, group in groupby(points, key=lambda p:p[0]):
        lanes,values=set(),set()
        for _,_,track,value in group:
            lanes.add(track)
            values.add(value)
        if len(lanes)>1 and len(values)>1:
            yield tick

def rapid_changes(points,jump,window_ms):
    """Largest change to each endpoint within a moving time window, in O(n)."""
    low,high=collections.deque(),collections.deque()
    for y in points:
        for q in (low,high):
            while q and (y[1]-q[0][1])*1000>window_ms+1.e-6:
                q.popleft()
        if low:
            x=max((low[0],high[0]),key=lambda p:abs(y[3]-p[3]))
            delta=y[3]-x[3]
            if abs(delta)>=jump:
                yield dict(from_tick=x[0],tick=y[0],sec=round(y[1],3),delta=delta,
                           ms=round((y[1]-x[1])*1000,1))
        while low and low[-1][3]>=y[3]:low.pop()
        while high and high[-1][3]<=y[3]:high.pop()
        low.append(y)
        high.append(y)

def review(m,pianos,strings,jump=14,window_ms=60):
    if not 1<=jump<=127 or not math.isfinite(window_ms) or window_ms<0:
        raise ValueError('jump 应在 1–127，window-ms 应为非负有限数')
    routes,labels=decode(m)
    if (set(pianos)|set(strings))-set(routes):raise ValueError('选择的端口或通道不存在，先不带参数列出路由')
    if set(pianos)&set(strings):raise ValueError('钢琴和弦乐共享目标，先确认宿主内独立路由，不能把不同实例的控制器混为一条')
    result={}
    for addr,events in routes.items():
        c=collections.defaultdict(list);notes=0;tracks=set()
        for tick,sec,ti,msg in events:
            tracks.add(ti)
            if msg.type=='control_change':c[msg.control].append((tick,sec,ti,msg.value))
            if msg.type=='note_on' and msg.velocity:notes+=1
        row=dict(tracks={i:labels[i] for i in sorted(tracks)},note_ons_including_keyswitches=notes,cc64=len(c[64]),cc1=len(c[1]),cc11=len(c[11]))
        result[addr]=row
        if addr in pianos:
            spans=[];down=None;quick=[];release=None;conflicts=list(disagreements(c[64]))
            for t,s,i,v in c[64]:
                if v>=64 and down is None:
                    if release is not None and s-release<.018:quick.append(t)
                    down=(t,s)
                if v<64 and down is not None:
                    spans.append([down[0],t,round((s-down[1])*1000,1)])
                    release=s;down=None
            row['pedal']=dict(no_pedal=not c[64],no_standard_press=not spans and down is None,
               open_from_tick=down[0] if down else None,last_value=c[64][-1][-1] if c[64] else None,
               intermediate_values=sorted(set(v for _,_,_,v in c[64])-{0,127}),lanes=sorted(set(i for _,_,i,_ in c[64])),
               rapid_repedal_ticks=quick[:16],cross_track_disagreement_ticks=conflicts[:16],
               held_tick_start_end_ms=spans)
        if addr in strings:
            changes=list(rapid_changes(c[1],jump,window_ms))
            row['dynamics']=dict(no_cc1=not c[1],values=len({v for _,_,_,v in c[1]}),lanes=sorted({i for _,_,i,_ in c[1]}),
                cross_track_disagreement_ticks=list(disagreements(c[1]))[:16],
                jump=jump,window_ms=window_ms,rapid_changes=len(changes),review=changes[:24])
    return dict(ppq=m.ticks_per_beat,routes=result,scope='按 MIDI 端口与通道合并。开关踏板阈值 64。连续踏板依音源复核。CC1 统计窗口内达到差值的终点数，可重复覆盖同一斜坡。18 ms 重踩和 CC1 阈值仅供复听。跨轨同刻不同值须核实宿主顺序。无法判断和声是否干净、奏法、插件映射、宿主内独立轨道和实际听感。')
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('midi')
    p.add_argument('--piano',action='append',default=[]);p.add_argument('--strings',action='append',default=[])
    p.add_argument('--jump',type=int,default=14);p.add_argument('--window-ms',type=float,default=60)
    a=p.parse_args()
    try:emit(review(mido.MidiFile(a.midi),a.piano,a.strings,a.jump,a.window_ms))
    except (OSError,ValueError,EOFError,KeyError) as e:emit(dict(error=str(e)));sys.exit(1)
