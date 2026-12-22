"""Probe FX parameters or audition an isolated full-wet send. No connection to open FL sessions."""
import argparse,sys,os,json,math,tempfile,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-audition/scripts'))
from audition import decode,stats,write,run,SR
from bank import VST,CACHE,emit
import numpy as np
FX={'seventh':'LiquidSonics/Seventh Heaven Professional','stage':'VSL/Synchron Stage Reverb x64','neo':'iZotope/Neoverb',
    'crystalline':'Crystalline','reach':'reach','supernova':'Nuro Audio/Supernova','verb':'Nuro Audio/Supernova Verb','delay':'Nuro Audio/Supernova Delay',
    'learn':'sonible/learnreverb','ozone':'iZotope/Ozone 12','max':'iZotope/Ozone 12 Maximizer','neutron':'iZotope/Neutron 5',
    'unmask':'iZotope/Neutron 5 Unmask','kickstart':'Kickstart 2','shaper':'ShaperBox 3',
    **{name:'FabFilter/FabFilter '+n for name,n in zip(['eq','comp','gate','mb','limit'],['Pro-Q 4','Pro-C 2','Pro-G','Pro-MB','Pro-L 2'])}}
MIX={'neo':['dry_wet'],'stage':['dry_wet'],'seventh':['dry_wet_mix'],'crystalline':['dry_wet_mix'],
     'reach':['mix','reverb_mix'],'supernova':['global_mix'],'verb':['global_mix'],'delay':['global_mix']}
def plugin(k):
    p=VST/(FX[k]+'.vst3')
    if p.is_dir():p=p/'Contents/x86_64-win'/p.name
    return p


def decay_evidence(dry,wet):
    """Compare tail shapes on the same relative gates. Not an RT60 estimate."""
    step=round(.01*SR)
    gates=(-24,-30,-36,-42,-48,-54,-60)
    def envelope(x):
        power=np.einsum('ij,ij->i',x,x,dtype=float)
        windows=np.add.reduceat(power,np.arange(0,len(x),step))
        return np.sqrt(windows/windows.max())
    a,b=envelope(dry),envelope(wet)
    def ends(e):
        return [int(np.flatnonzero(e>10**(g/20))[-1]) for g in gates]
    left,right=ends(a),ends(b)
    delta=[10*(v-u) for u,v in zip(left,right)]
    # A late noise burst can push many thresholds to the same block.
    # Check duration, continuity and progression into the quietest band.
    span=right[-1]-right[1]
    decay=b[right[1]:right[-1]+1]
    gaps=float(np.mean(decay<.001))
    # Check the *last* signal over the peak gate as well. A weak noise
    # floor or a single pop long after the release must not inherit the
    # evidence from an earlier, unrelated decay.
    peak=np.max(abs(wet),axis=1)
    last=int(np.flatnonzero(peak>peak.max()*.001)[-1])//step
    trailing=b[right[3]:max(last,right[-1])+1]
    length=max(1,len(trailing)//4)
    slope=20*math.log10(max(float(np.median(trailing[:length])),1e-10)/
                        max(float(np.median(trailing[-length:])),1e-10))
    active=int(np.count_nonzero(b[max(0,last-9):last+1]>=.0005))
    supported=bool(span>=10 and right[-1]-right[3]>=4 and gaps<=.25
                   and right[3]>right[1] and right[-1]>right[-3]
                   and active>=4 and slope>=3 and last-right[-1]<=10)
    sustained=bool(supported and left[-1]-left[1]>=10
                   and sum(ms>=60 for ms in delta)>=5
                   and sum(ms>=60 for ms in delta[-3:])>=2)
    return dict(gates_db=gates,extension_ms=delta,wet_decay_ms=10*span,
                end_fall_db=round(slope,2),last_active_frames=active,
                wet_progression=supported,sustained_extension=sustained)


def inspect_return(dry,wet,*,delay=False):
    """Screen a same-origin return before common trim. These are activity gates, not RT60."""
    if dry.shape!=wet.shape:raise ValueError('返回与干声的长度或通道不一致')
    dry_peak,_=stats(dry);wet_peak,_=stats(wet)
    i=np.argmax(np.abs(dry))
    if np.allclose(wet,dry*(wet.flat[i]/dry.flat[i]),rtol=1e-5,atol=wet_peak*1e-6):
        raise ValueError('返回只有干声的等比例副本，检查旁路与湿声参数')
    # Use the last active dry sample, not the clip boundary after a musical rest.
    end=int(np.flatnonzero(np.max(np.abs(dry),axis=1)>dry_peak*1e-4)[-1])+1
    tail=wet[end+round(.06*SR):]
    detected=bool(np.max(np.abs(tail))>wet_peak*.001) if len(tail) else None
    boundary=bool(np.max(np.abs(wet[-round(.01*SR):]))>wet_peak*.001)
    shape=decay_evidence(dry,wet)
    lag=(int(np.argmax(abs(wet)))//2-int(i)//2)
    # A discrete delayed copy can be valid for a delay effect. Keep it
    # separate from evidence of a diffuse reverb tail.
    if 0<lag<len(dry)-1:
        a=dry[:-lag]
        b=wet[lag:]
        dot=lambda x,y:np.einsum('ij,ij->',x,y,dtype=float)
        norm=math.sqrt(dot(a,a)*dot(b,b))
        if norm and abs(dot(a,b))/norm>.999999:
            gain=dot(a,b)/dot(a,a)
            error=float(np.max(abs(wet[:lag])))
            for start in range(0,len(b),4*SR):
                block=slice(start,start+4*SR)
                error=max(error,float(np.max(abs(b[block]-a[block]*gain))))
            if error<=wet_peak*1e-5:
                shape['delayed_copy_ms']=round(1000*lag/SR,3)
            else:
                shape['delayed_residual_peak']=error/wet_peak
    warnings=[]
    if detected is None:warnings.append('干声结束后不足 60 ms，无法检查晚期尾音')
    elif 'delayed_residual_peak' in shape:
        warnings.append('近似延迟副本还有额外信号，请复听尖峰或其他反射')
    elif 'delayed_copy_ms' in shape and (not delay or lag<=round(.06*SR)):
        warnings.append('检测到延后的干声副本，请区分独立回声与混响')
    elif 'delayed_copy_ms' in shape and delay:
        pass  # A confirmed long discrete repeat in an explicit delay slot.
    elif delay:
        warnings.append('延迟返回并非单次完整回声，请复听多重反射、滤波与尾音')
    elif not detected and not shape['sustained_extension']:
        warnings.append('未见明确的晚期尾音，核对短效果、资源加载和旁路')
    elif detected and not shape['wet_progression']:
        warnings.append('晚到信号缺少连续衰减线索，请复听独立回声、底噪与尾音截断')
    if boundary:warnings.append('输出末 10 ms 仍有信号，延长 --tail 复查截断')
    return dict(dry_active_end_s=round(end/SR,5),active_after_60ms=detected,
                active_at_boundary=boundary,dry_gate_db_rel=-80,wet_gate_db_rel=-60,
                decay=shape),warnings
def worker(task):
    sys.path.insert(0,str(CACHE/f'deps{sys.version_info.major}{sys.version_info.minor}'))
    from pedalboard import load_plugin
    k=task['effect'];v=load_plugin(str(plugin(k)))
    response=Path(task['response'])
    if task['mode']=='params':
        values={n:dict(normalized=p.raw_value,display=str(p)) for n,p in v.parameters.items() if task['match'].casefold() in n.casefold()}
    else:
        inp=np.load(task['input'],allow_pickle=False)
        for n,x in task['settings'].items():
            if n in MIX[k] or n not in v.parameters or 'bypass' in n:raise ValueError('不支持此返回设置 '+n)
            setattr(v,n,x)
        for n in MIX[k]:v.parameters[n].raw_value=1.0
        # Let impulse-response engines finish loading before feeding the test phrase.
        v(np.zeros((2,4096),dtype=np.float32),SR,buffer_size=512,reset=False)
        time.sleep(3.5 if k in ('seventh','stage') else .35)
        out=v(np.ascontiguousarray(inp.T),SR,buffer_size=512,reset=False).T
        if any(v.parameters[n].raw_value<.999 for n in MIX[k]):raise ValueError('全湿参数未生效')
        np.save(task['wet'],out)
        Path(task['state']).write_bytes(v.preset_data)
        values={n:str(v.parameters[n]) for n in [*MIX[k],*task['settings']]}
    response.write_text(json.dumps(values),encoding='utf-8')
def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='mode',required=True)
    sub.add_parser('list')
    c=sub.add_parser('params');c.add_argument('effect',choices=FX);c.add_argument('--match',default='')
    c=sub.add_parser('send');c.add_argument('effect',choices=MIX);c.add_argument('audio');c.add_argument('--out',type=Path,required=True)
    c.add_argument('--amount-db',type=float,default=-15);c.add_argument('--set',action='append',default=[],metavar='parameter=value')
    c.add_argument('--seconds',type=float,default=8);c.add_argument('--start',type=float,default=0);c.add_argument('--tail',type=float,default=5)
    a=p.parse_args()
    if a.mode=='list':
        emit({k:dict(path=str(plugin(k)),file=plugin(k).is_file(),send=k in MIX) for k in FX});return
    work=a.out.parent.resolve() if a.mode=='send' else Path.cwd()
    work.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='flfx-',dir=work) as td:
        d=Path(td)
        spec=dict(mode=a.mode,effect=a.effect,match=getattr(a,'match',''),response=str(d/'response.json'))
        if a.mode=='send':
            if a.out.exists() or not 1/SR<=a.tail<=25 or not -80<=a.amount_db<=0:raise ValueError('新建输出目录，tail 至少一个采样点、最多 25 秒，发送量 -80 至 0 dB')
            x=decode(a.audio,a.seconds,a.start);stats(x)
            x=np.pad(x,((0,round(a.tail*SR)),(0,0)))
            np.save(d/'input.npy',x*(10**(a.amount_db/20)))
            settings={}
            for pair in a.set:
                name,value=pair.split('=',1)
                try:value=json.loads(value)
                except ValueError:pass
                settings[name]=value
            spec.update(input=str(d/'input.npy'),settings=settings,wet=str(d/'wet.npy'),state=str(d/'fx.vstpreset'))
        (d/'job.json').write_text(json.dumps(spec),encoding='utf-8')
        run([sys.executable,'-IBu',Path(__file__).resolve(),'--worker',d/'job.json'],timeout=90)
        vals=json.loads((d/'response.json').read_bytes())
        if a.mode=='params':emit(vals);return
        y=np.load(d/'wet.npy',allow_pickle=False)
        tail,warnings=inspect_return(x,y,delay=a.effect=='delay')
        peak=max(stats(z)[0] for z in (x,y,x+y))
        gain=min(1.,.90/peak)
        a.out.mkdir(parents=True)
        for n,z in [('dry',x),('return',y),('sum',x+y)]:write(a.out/(n+'.wav'),z*gain)
        (a.out/'return.vstpreset').write_bytes((d/'fx.vstpreset').read_bytes())
        report=dict(effect=FX[a.effect],source=str(a.audio),start=a.start,send_db=a.amount_db,common_trim_db=round(20*math.log10(gain),3),
                    wet_peak_dbfs=round(20*math.log10(stats(y)[0]*gain),3),actual=vals,tail=tail,warnings=warnings,
                    scope='独立 VST3 湿声试算，未改 FLP。节拍同步依赖宿主速度。门限相对各自峰值，不能证明全湿、延迟补偿或 RT60。')
        (a.out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        emit(report)
if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--worker':worker(json.loads(Path(sys.argv[2]).read_bytes()))
    else:
        try:main()
        except Exception as e:emit(dict(error=str(e)));sys.exit(1)
