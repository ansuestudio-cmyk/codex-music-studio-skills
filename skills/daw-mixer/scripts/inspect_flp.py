"""Read-only FLP 2026 inspection. No FL process, no writer. Numeric IDs match observed Windows FL 26 events."""
from pathlib import Path
import argparse,collections,hashlib,struct,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-arrange/scripts'))
from prefs import emit
def uint(x):return int.from_bytes(x,'little')
def wide(d):return d.decode('utf-16le','replace').strip('\0')
def digest(d):return hashlib.sha256(d).hexdigest()[:16]
def events(b):
    if b[:8]!=b'FLhd\x06\0\0\0' or b[14:18]!=b'FLdt' or uint(b[18:22])!=len(b)-22:
        raise ValueError('FLP 文件头或长度不符，无法可靠检查')
    off=22
    while off<len(b):
        tag=size=b[off];off+=1
        if tag==172:
            tag=uint(b[off:off+3]);size=b[off+3];off+=4
        if size<192:n=1<<(size//64)
        else:
            n=0
            for shift in range(0,35,7):
                u=b[off];off+=1
                n|=(u&127)<<shift
                if u<128:break
            else:raise ValueError('无效事件长度')
        if off+n>len(b):raise ValueError('事件超出文件边界')
        yield tag,b[off:off+n]
        off+=n
def plugin(n,d):
    if n.casefold()!='fruity wrapper':return n
    off=4
    while off+12<=len(d):
        k,l=struct.unpack_from('<IQ',d,off);off+=12
        if off+l>len(d):break
        if k==54:return d[off:off+l].decode('utf-8','replace').strip('\0')
        off+=l
    return n
def read(path, *, layout=False):
    b=Path(path).read_bytes()
    e=list(events(b))
    if uint(b[8:10])!=0:raise ValueError('要求完整 FLP 工程')
    version=next((v.rstrip(b'\0').decode('ascii','replace') for k,v in e if k==199),'unknown')
    channels={};curves={};fx=[];links=[];raw=[];issues=[];initial={};static_raw={}
    insert_labels={}
    mix=-1; pending='';name='';state=b'';pattern=None
    static=[t for k,d in e if k==225 and len(d)%12==0 for _,t,_ in struct.iter_unpack('<III',d) if t&0xffff==0x1fc0]
    base=0x20001fc0 if 0x20001fc0 in static else 0x70001fc0
    def track(t):return (t-base)>>22
    def fader(t):return (t-base)%0x400000==0 and 0<=track(t)<max(127,mix_count) and t!=0xed401fc0
    mix_count=sum(k==236 for k,d in e)
    if not version.startswith(('25.','26.','2026.')):issues.append('该 FL 版本未单独验证')
    for i,(k,d) in enumerate(e):
        if k==65:pattern=uint(d)
        if k==64 and i+1<len(e) and e[i+1][0]==21 and mix<0:
            n=uint(d);v={}
            for a,z in e[i+1:i+180]:
                if a in (64,65,236,233,99):break
                if a not in v:v[a]=z
                if a==51:break
            typ=uint(v[21]);pl=plugin(wide(v.get(201,b'')),v.get(213,b''))
            ch={'channel_id':n,'label':wide(v.get(203,v.get(192,b''))),'type':typ,'instrument':pl or {0:'Sampler',4:'Audio Clip',5:'Automation'}.get(typ,'?')}
            if 104 in v:ch['insert']=int.from_bytes(v[104],'little',signed=True)
            if 213 in v:ch['state_hash']=digest(v[213])
            if 196 in v and v[196]:ch['sample']=wide(v[196])
            if 234 in v:curves[n]=digest(v[234])
            channels[n]=ch
        elif k==227:
            if len(d)!=20:issues.append('非标准控制链接，需手查');continue
            links.append((uint(d[2:4]),uint(d[8:12]),digest(d)))
        elif k in (223,225,216):
            if len(d)%12:issues.append(f'未解码的事件 {k}');continue
            for pos,t,value in struct.iter_unpack('<III',d):
                if not fader(t):continue
                if k==223:raw.append((pattern,pos,t,value))
                elif k==216:initial[str(track(t))]=value
                elif k==225:static_raw.setdefault(str(track(t)),[]).append([pos,value])
        elif k==204:pending=wide(d)
        elif k==236:
            mix+=1;name='';state=b'';label=pending;pending=''
            if layout and label.strip():insert_labels[mix]=label.strip()
        elif mix>=0 and k==201:name=wide(d)
        elif mix>=0 and k==213:state=d
        elif mix>=0 and k==98:
            if name:
                fx.append({'insert':mix,'label':label,'slot':uint(d)+1,'effect':plugin(name,state),'state_hash':digest(state)})
            name='';state=b''
    if any(t!=0xed401fc0 and not fader(t) for t in static):issues.append('发现不支持的混音器编号')
    if len(channels)!=uint(b[10:12]):issues.append('声部计数不一致')
    flinks=[];plugin_links=0
    for cid,t,fp in links:
        if fader(t):
            flinks.append(dict(insert=track(t),source=cid,label=channels.get(cid,{}).get('label','?'),target=hex(t),link=fp,curve=curves.get(cid)))
        elif 0<=track(t)<max(127,mix_count) and t&0x8000:plugin_links+=1
    c=collections.defaultdict(list)
    for pat,pos,t,value in raw:c[(track(t),pat)].append((pos,value))
    patt=[dict(insert=tr,pattern=pat,count=len(arr),data=digest(repr(arr).encode())) for (tr,pat),arr in c.items()]
    result=dict(path=str(path),version=version,sha256=hashlib.sha256(b).hexdigest(),channels=list(channels.values()),effects=fx,
                fader_links=flinks,fader_events=patt,fader_initializations=initial,fader_static_raw=static_raw,plugin_parameter_links=plugin_links,
                warnings=sorted(set(issues)),scope='仅检查已识别的 FLP 控制链接、Pattern 事件、初始值和疑似静态推子原始记录。未换算 dB，不验证播放、外部控制器、插件实际生效或所有扩展事件。')
    if layout:
        result['insert_labels']=insert_labels
        # A non-empty block is a reason to inspect the project, not a count of notes or clips.
        result['nonempty_events']={tag:sum(1 for k,d in e if k==code and d)
            for code,tag in ((224,'note_blocks'),(223,'pattern_event_blocks'),
                             (233,'playlist_blocks'),(234,'automation_blocks'))}
    return result
def audit(f,before=None):
    result=read(f)
    base=read(before) if before else None
    bad=False
    if base:
        old,new=base['fader_static_raw'],result['fader_static_raw']
        changed=sorted(int(k) for k in old.keys()|new.keys() if old.get(k)!=new.get(k))
        result['changed_static_inserts']=changed
        bad=bool(changed)
        if not old or not new:result['warnings'].append('至少一份文件未识别到静态推子记录，需在宿主复查')
        for k in ('fader_events','fader_links','fader_initializations'):
            if base[k]!=result[k]:bad=True
        if base['warnings']:result['warnings'].append('基线存在未识别项')
        result['baseline']=base['sha256']
        result['baseline_fader_changes']=bad
    else:bad=bool(result['fader_events'] or result['fader_links'] or result['fader_initializations'])
    result['status']='review_faders' if bad else ('partial' if result['warnings'] else 'unchanged_detected_targets' if base else 'none_detected')
    return result
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('flp');p.add_argument('--before');p.add_argument('--summary',action='store_true')
    a=p.parse_args()
    try:
        r=audit(a.flp,a.before)
        if a.summary:
            for k in ('effects','channels','fader_static_raw'):r[k]=len(r[k])
        emit(r)
        if r['status']=='review_faders':sys.exit(2)
        if r['status']=='partial':sys.exit(3)
    except (OSError,ValueError,IndexError,struct.error) as e:emit({'error':str(e)});sys.exit(1)
