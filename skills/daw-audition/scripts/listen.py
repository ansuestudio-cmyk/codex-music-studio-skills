"""Read-only staged listening. Keep the blind first pass separate from evidence."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import numpy as np
from scipy import signal

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(Path(__file__).resolve().parents[2]/'daw-mixer/scripts'))
import compare
import overlap
from listen_io import load, prepare, read_json, save, resample, stereo, finite
from listen_events import change, hits, overview, texture, low_occupancy
from listen_score import analyze_score, position


ROLES = {
    'snare': ('军鼓候选','偏晚','偏早','拍手或其他中频瞬态','对照独立军鼓和固定参照，只改触发时差再渲染。'),
    'hat': ('踩镲候选','交替反差增强','交替反差减弱','军鼓高频、镲片开合或叠层','单听镲片，固定节拍，只改隔次重音。'),
    'bass': ('低音候选','延续变长','延续变短','底鼓重叠、松键、释放或闪避','保持音源和速度，门长、释放、侧链各做一版。'),
    'gain': ('总混','电平升高','电平降低','导出增益或总线电平','撤销固定增益后检查残差，再听原电平。')
}

CHANGES=dict(both_silent='两段均休止',enters='进入',drops_out='退出',timing_same_key_sequence='同音列时值或落点改变',
             timing_or_texture='节奏或织体改变',pitches='音高变化',transposed='整体移调',
             same_notes='重复原音符',velocity_only='仅力度变化')


def fit_level(a,b):
    # Single scalar shared between both channels. Never fit an envelope.
    norm=float(np.sum(a*a))
    if norm < 1e-15:
        return 0.,1.
    scale=float(np.sum(a*b))/norm
    error=float(np.sqrt(np.sum((b-scale*a)**2)/max(float(np.sum(b*b)),1e-15)))
    return scale,error


def alignment(plan,a,b):
    sr=a['meta']['sample_rate']
    other=b['meta']['sample_rate']
    ref=plan.get('reference_stem')
    if ref and any(t['stem_info'][ref]['kind'] not in ('original','reference') for t in (a,b)):
        raise ValueError('对齐参照须为确认的公共原轨')
    x=a['stems'][ref] if ref else a['audio']
    y=b['stems'][ref] if ref else b['audio']
    y=resample(y,other,sr)
    # Probe several independent windows. Match a shared export only on strong evidence.
    ch=int(np.argmax((x*x).mean(axis=0)))
    x,y=x[:,ch],y[:,min(ch,y.shape[1]-1)]
    n=min(len(x),len(y))
    limit=min(round(.24*sr),n//5)
    records=[]
    for i,j in zip(np.linspace(0,n,5,dtype=int)[:-1],np.linspace(0,n,5,dtype=int)[1:]):
        v=x[i:j]
        if len(v)<.06*sr or np.std(v)<1e-6:
            continue
        lo=max(0,i-limit)
        z=y[lo:j+limit]
        r=signal.correlate(z,v,mode='valid',method='fft')
        power=np.r_[0.,np.cumsum(z*z)]
        denominator=np.sqrt(np.maximum(1e-18,(power[len(v):]-power[:-len(v)])*np.sum(v*v)))
        similarity=r/denominator
        best=int(np.argmax(abs(similarity)))
        records.append(dict(time=a['meta']['start_s']+i/sr,lag_ms=(best+lo-i)*1000/sr,
                            correlation=round(float(similarity[best]),5)))
    usable=[r['lag_ms'] for r in records if abs(r['correlation'])>.94]
    spread=float(np.ptp(usable)) if usable else None
    agreed=len(usable)>=2 and spread<=max(1.,2000/sr)
    offset=0.
    reason='未确认公共偏移，保留原时差'
    if 'export_delay_ms' in plan:
        offset=finite(plan['export_delay_ms'])
        if not isinstance(plan.get('delay_evidence'),str) or not plan['delay_evidence'].strip():
            raise ValueError('手动校正需要工程或公共参照证据 delay_evidence')
        if abs(offset)>=n/sr*1000:
            raise ValueError('校正后无公共区间')
        reason=plan['delay_evidence']
    elif agreed and ref:
        offset=float(np.median(usable))
        reason='公共原轨跨窗相关一致'
    return dict(probes=records,reference=ref or 'mix',correction_ms=offset,reason=reason,
                possible_drift=bool(spread is not None and spread>2),
                offset_candidate_ms=float(np.median(usable)) if agreed else None)


def track_report(plan,track,base):
    meta=track['meta']
    sr=meta['sample_rate']
    start=meta['start_s']
    score=analyze_score(plan,track['spec'],base,start,start+meta['duration_s'])
    beats=[60/r['bpm'] for r in score['tempo'] if r.get('bpm')]
    beat=float(np.median(beats)) if beats else .5
    x=track['audio']
    stems=track['stems']
    info=track['stem_info']
    report=dict(meta=meta,stem_info=info,score=score,beat_window_s=beat,
                meter_44100_stereo=compare.measure(stereo(x,sr)),
                overview=overview(x,sr,start,score,beat),events={},noise={})
    for role in ('snare','hat','bass'):
        use=role in stems and info[role]['kind'] in ('original','estimated')
        source=info[role]['kind'] if use else 'mix'
        events=hits(stems[role] if use else x,sr,role,beat,use)
        for e in events:
            e['t']=round(start+e['t'],7)
            e['position']=position(score,e['t'])
            if 'end' in e:
                e['end']=round(e['end']+start,7)
        report['events'][role]=dict(source=source,items=events)
    for name,y in [('mix',x),*stems.items()]:
        if name=='mix' or name not in ('snare','hat','bass','kick') and info[name]['kind'] not in ('minus','reference'):
            report['noise'][name]=texture(y,sr,start,score)
    if 'bass' in stems and 'kick' in stems and len(x)>=.2*sr:
        pair=[stereo(stems[k],sr) for k in ('bass','kick')]
        if pair[0].shape==pair[1].shape:
            report['overlap']=overlap.measure(*pair,start=start)
    if 'bass' in stems:
        report['bass_pitch']=overview(stems['bass'],sr,start,score,beat)
    return report


def compare_tracks(report,plan,tracks):
    a,b=tracks['a'],tracks['b']
    x,y=a['audio'],b['audio']
    sr,other=[t['meta']['sample_rate'] for t in (a,b)]
    warnings=report['warnings']
    identical=sr==other and np.array_equal(x,y)
    report['sample_equal']=identical
    lag=report['alignment']=alignment(plan,a,b)
    if abs(len(x)/sr-len(y)/other)>1.1/min(sr,other):
        warnings.append('选段长度不同，检查释放、混响尾音及导出范围')
    if sr!=other:
        warnings.append('采样率不同，相关与增益检查重采样，计时使用各自原始采样率')
    if x.shape[1]!=y.shape[1]:
        warnings.append('声道数不同，增益比较将单声道复制到双声道')
    if lag['possible_drift'] or report['tracks']['a']['score']['tempo']!=report['tracks']['b']['score']['tempo']:
        warnings.append('可能变速或漂移，检查各窗时差，禁止逐击拉齐')
    offset=lag['correction_ms']/1000
    if identical:
        report['comparison']='选段解码后逐样本相同'
        return
    if not offset and abs(lag['offset_candidate_ms'] or 0)>1:
        warnings.append('可能有整体导出延时，无独立参照暂不归因')
        report['comparison']='待核对整体偏移'
        return
    xx=x[max(0,-round(offset*sr)):]
    yy=resample(y,other,sr)[max(0,round(offset*sr)):]
    n=min(len(xx),len(yy))
    if not n:
        raise ValueError('校正后无可比采样')
    scale,error=fit_level(xx[:n],yy[:n])
    report.update(scale=scale,relative_residual=error,comparison='候选变化待复听')
    if error<(.01 if sr!=other else .0015):
        if scale<0:
            warnings.append('两版极性相反，请核对相位和接线')
        delta=20*np.log10(max(1.e-9,abs(scale)))
        report['comparison']='公共区间近似固定增益或极性变化' if abs(delta)>.015 or scale<0 else '公共区间近似一致'
        if abs(delta)>.015:
            report['predictions'].append(dict(role='gain',unit='dB',value=round(float(delta),4),source='mix',
                events=[dict(a=a['meta']['start_s']+max(0,-offset),b=b['meta']['start_s']+max(0,offset),value=float(delta))]))
        return
    ra,rb=report['tracks'].values()
    for role in ('snare','hat','bass'):
        ea,eb=ra['events'][role],rb['events'][role]
        if ea['source']!=eb['source']:
            warnings.append(role+' 两版分轨证据不对等，暂不对比')
            continue
        source=ea['source']
        if role=='bass' and source=='mix':
            prediction=low_occupancy(a,b,ea['items'],offset,ra['beat_window_s'])
        else:
            prediction=change(role,ea['items'],eb['items'],offset,ra['beat_window_s'],source!='mix')
        if prediction:
            prediction['source']=source
            if role=='bass' and (len(ea['items'])!=len(eb['items']) or
                                 any(i.get('censored') for i in ea['items']+eb['items'])):
                warnings.append('低频活动被邻音截断或段数不同，检查闪避造成的假起音；不可换算成按键时长')
            report['predictions'].append(prediction)
    if not report['predictions']:
        report['comparison']='波形不同，声部或方向未定'


def analyze(plan_path):
    plan_path=Path(plan_path)
    plan,tracks=load(plan_path)
    report=dict(tracks={},predictions=[],warnings=[],sample_equal=None,comparison='单版定位',
                policy='intentional' if plan.get('noise_policy')=='intentional' else 'avoid_unverified_noise',
                scope='音频候选与 MIDI 触发分列。未验证的门长、力度、插件、预设与生成来源均未知。')
    for k,t in tracks.items():
        r=report['tracks'][k]=track_report(plan,t,plan_path.parent)
        report['warnings'].extend(r['score']['warnings'])
        if any(info['kind']=='estimated' for info in t['stem_info'].values()):
            report['warnings'].append('分离轨为估计，串音须回查原混')
        if r['meter_44100_stereo']['mono_rms_delta_db'] < -6:
            report['warnings'].append(k+' 单声道折叠损失较大')
        meta=t['meta']
        if plan.get('end') is None and (meta['file_duration_s'] or 0)>meta['start_s']+60:
            report['warnings'].append('每次最多分析 60 秒，后续段落需另选')
    if 'b' in tracks:
        compare_tracks(report,plan,tracks)
    for p in report['predictions']:
        role=p['role']
        desc=ROLES[role]
        p.update(direction=desc[1 if p['value']>0 else 2],alternative=desc[3],experiment=desc[4])
        for item in p['events']:
            for key,t in report['tracks'].items():
                item[key+'_position']=position(t['score'],item[key])
    return report


def location(t,pos):
    label=f'{t:.3f} s'
    if pos:
        label+=f"（第{pos['bar']}小节 {pos['beat']:.2f}拍）"
    return label


def heard_role(item):
    name=str(item.get('role') or '').strip().casefold()
    if re.search('底噪|白噪|持续嘶声|宽带噪声|hiss|noise',name):
        return 'noise'
    return {'军鼓':'snare','小鼓':'snare','踩镲':'hat','镲片':'hat','贝斯':'bass','低音':'bass',
            '整体电平':'gain','全局电平':'gain','相同':'same','无变化':'same'}.get(name,name)


def review(first,report,out,mapping=None):
    heard=first.get('received') is True
    order=first.get('order',[])
    if heard:
        if (not first.get('encoding') or type(first.get('mono')) is not bool or
            not isinstance(first.get('range_s'),list) or len(first['range_s'])!=2 or
            not 0<=finite(first['range_s'][0])<finite(first['range_s'][1])):
            raise ValueError('请记录实际收到的编码、声道折叠和片段范围')
        if not first.get('observations') or any(not isinstance(o.get('heard'),str) or not o['heard'].strip()
                                                 for o in first['observations']):
            raise ValueError('已听时请记录听感，可写无法判断')
    obs=first.get('observations',[]) if heard else []
    sign=1
    if order:
        if not mapping:
            raise ValueError('匿名顺序需要 --mapping 解盲')
        sides=[mapping['mapping'][k]['version'] for k in order]
        if sorted(sides)!=sorted(report['tracks']):
            raise ValueError('试听顺序与证据版本不符')
        sign=1 if sides[0]=='a' else -1
    lines=['# 听辨复核','','## 听到的内容','']
    if heard:
        lines.extend([f"接收 {first['encoding']}，范围 {first['range_s']} 秒，单声道 {'是' if first['mono'] else '否'}。"
                      f"先前信息 {str(first.get('prior') or '未记录').rstrip('。')}。{'试听顺序为 B、A，量测按 B 减 A。' if sign<0 else ''}",''])
        for o in obs:
            lines.append('- '+' · '.join(str(o.get(k) or '未知') for k in
                          ('time','role','heard','direction','alternative','confidence','unknown')))
    else:
        lines.append('未听，以下仅有测量。')
    noise_sources={k:{name for name,entry in track['noise'].items() if entry.get('spans')}
                   for k,track in report['tracks'].items()}
    summary=report['comparison']
    if any(noise_sources.values()):
        summary+='。下表另列持续宽带能量，声源和生成原因待复核。'
    lines+=['','## 测量、推断和下一次实验','',summary,'',
        '| 原曲时间 A → B | 候选声部 | 方向及量值 | 依据 | 与初听冲突 | 其他解释和未确认项 | 下次只改一项 |',
        '|---|---|---|---|---|---|---|']
    rows=[]
    for p in report['predictions']:
        role=p['role']
        event=max(p['events'],key=lambda e:abs(e['value']))
        point=' → '.join(location(event[k],event[k+'_position']) for k in ('a','b'))
        selected=[o for o in obs if heard_role(o)==role]
        signs=[sign*(1 if o['direction']=='+' else -1) for o in selected if o.get('direction') in ('+','-')]
        conflict=('未听' if not heard else '初听未指出' if not selected else '方向未定' if not signs else
                  '方向冲突' if any(d*p['value']<0 for d in signs) else '同向')
        metric=p.get('metric') or dict(hat='奇偶次重音反差',snare='起音差中位数',bass='可听延续差中位数',gain='固定增益')[role]
        rows.append([point,ROLES[role][0],f"{p['direction']} {p['value']:+.3f} {p['unit']}",
                     f"{p['source']} · {metric}，{len(p['events'])} 处，列最大差位置",
                     conflict,p['alternative']+'，因果未定',p['experiment']])
    predicted={p['role'] for p in report['predictions']}
    noise_obs=[o for o in obs if heard_role(o)=='noise']
    if any(noise_sources.values()):
        predicted.add('noise')
    for o in obs:
        role=heard_role(o)
        if role in predicted or role=='same' and report['sample_equal']:
            continue
        rows.append([o.get('time','未知'),role or '未定','未获量测支持','初听',
                     '逐样本相同' if report['sample_equal'] else '待复听',
                     o.get('alternative','未知'),'反序复听，核对原轨、范围和增益。'])
    for key,track in report['tracks'].items():
        for role,noise in track['noise'].items():
            for span in noise.get('spans',[]):
                other='b' if key=='a' else 'a'
                contrast='未作跨版判断'
                agreement='未听' if not heard else '初听未单列'
                if other in noise_sources and role in report['tracks'][other]['noise'] and role not in noise_sources[other]:
                    contrast=f"仅 {key.upper()} 达持续门限"
                    if noise_obs:
                        directions=[o.get('direction') for o in noise_obs if o.get('direction') in ('+','-')]
                        expected='+' if (key=='b')==(sign==1) else '-'
                        agreement=('方向冲突' if any(v!=expected for v in directions) else '方向相符') if directions else '复核位置'
                elif noise_obs:
                    agreement='存在宽带能量，需复核位置和方向'
                rows.append([key.upper()+' '+location(span['time'],span['position'])+f" 至 {span['end']:.3f} s",
                    role,'持续宽带能量 '+str(span['floor_dbfs'])+' dBFS','高频平坦度和持续性，'+contrast,agreement,
                    '弓毛、镲片、空间或生成瑕疵，来源未定',
                    '按明确意图保留，单独旁路验证。' if report['policy']=='intentional' else
                    '不照抄底噪。用原乐器重奏，对比换弓、休止和干声。'])
    for row in rows:
        lines.append('| '+' | '.join(str(x).replace('|','／').replace('\n',' ') for x in row)+' |')
    if not rows:
        lines.append('| 选段全程 | 总混 | '+report['comparison']+' | 解码信号 | 无可比方向 | 其他段未知 | 反序复听原电平 |')
    lines+=['','## 结构与复听位置','']
    for k,t in report['tracks'].items():
        for change in t['score']['comparisons']:
            for name,part in change['parts'].items():
                lines.append(f"- {k.upper()} {' → '.join(change['pair'])}，{location(change['time'],change['position'])}，"
                             f"{name}，{CHANGES.get(part['change'],part['change'])}。"
                             f"{part.get('candidate') or '保留原句，复听重音与应答。'}")
        for section in t['score']['sections']:
            for response in section.get('response_candidates',[]):
                lines.append(f"- {section['name']}，{location(response['time'],response['position'])}，"
                             f"{response['part']} 在主线空隙进入，保留原句，只改应答重音再听。")
        if not t['score']['comparisons'] and t['overview']['boundary_candidates']:
            lines.append('- '+k.upper()+' 能量或音色突变候选，非确证段落。'+
                         '、'.join(location(e['time'],e['position']) for e in t['overview']['boundary_candidates']))
    if not lines[-1]:
        lines.append('没有足够的段落对照或突变证据，按选段上下文复听。')
    lines+=['','## 已由实验验证','',
            '仅确认本选段解码后逐样本相等。' if report['sample_equal'] else '未提交独立改动、重渲染与复听证据，因果未验证。',
            '',report['scope'],*['- '+w for w in report['warnings']]]
    out.mkdir(parents=True,exist_ok=False)
    save(out/'review.json',dict(first=first,reverse=sign<0,rows=rows,evidence=report))
    (out/'review.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    return dict(received=heard,rows=len(rows))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    subs=parser.add_subparsers(dest='command',required=True)
    for name in ('prepare','analyze','review'):
        sub=subs.add_parser(name)
        sub.add_argument('input',type=Path)
        if name=='review':
            sub.add_argument('report',type=Path)
            sub.add_argument('--mapping',type=Path)
        sub.add_argument('--out',type=Path,required=True)
    a=parser.parse_args()
    if a.out.exists():
        raise ValueError('拒绝覆盖，请使用新目录')
    if a.command=='prepare':
        result=prepare(a.input,a.out)
    elif a.command=='analyze':
        report=analyze(a.input)
        a.out.mkdir(parents=True,exist_ok=False)
        save(a.out/'report.json',report)
        result=dict(comparison=report['comparison'],candidates=len(report['predictions']),warnings=report['warnings'])
    else:
        result=review(read_json(a.input),read_json(a.report),a.out,read_json(a.mapping) if a.mapping else None)
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf8')
    try:
        main()
    except (ValueError,OSError,EOFError,KeyError,TypeError,ImportError,AttributeError,subprocess.TimeoutExpired) as e:
        print(json.dumps(dict(error=str(e)),ensure_ascii=False))
        sys.exit(1)

