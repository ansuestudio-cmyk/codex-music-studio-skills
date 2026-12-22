"""Check the same editable source, mix and master with real audio and a host record."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

import mido
import numpy as np

HERE = Path(__file__).resolve()
sys.path[:0] = [str(HERE.parent), str(HERE.parents[2]/'daw-instruments/scripts'),
                str(HERE.parents[2]/'daw-arrange/scripts')]
import finish
from finish import evidence
from mix_review import rms
import inspect_flp
import layout
import layout_flp
import selection
import transport
from selection import text, load, sha


def stages(paths, ceiling):
    levels, changes = {}, {}
    previous = None
    for key in ('raw','mix','master'):
        rate, x = finish.source(paths[key])
        if previous is not None:
            if sr != rate or previous.shape != x.shape:
                raise ValueError('原始合奏、混音和母带必须是同轴同格式全长导出')
            changes[key] = evidence(previous, x, rate)
            if key == 'master':
                review = finish.master_check(previous,x,rate)
                if review['stereo']:
                    issue = review['stereo']
                    raise ValueError(f"母带 {issue['start_s']:g} 秒附近{issue['issue']}，请复核导出")
                if review['review']:
                    raise ValueError('母带配平后未确认动态或音色变化，请复核处理目的和旁路')
        levels[key] = r = finish.measure(paths[key],x)
        if r['lufs_i'] is None or r['true_peak_dbtp'] is None:
            raise ValueError('缺少可复核的响度或真峰值')
        previous, sr = x, rate
    if levels['master']['true_peak_dbtp']>finish.number(ceiling,-12,0):
        raise ValueError('母带超过本次指定的真峰值上限')
    return dict(stages=levels, changes=changes, sample_rate=sr, frames=len(previous),master_review=review)


def check_effects(plan, effects, base):
    """Match the saved ordered instances to the recipe without loading plug-ins."""
    expected = [('stem:'+row['id'], spec) for row in plan['stems'] for spec in row.get('fx',[])]
    if 'return' in plan:
        expected.append(('return',plan['return']))
    expected.extend(('master',spec) for spec in plan['master'])
    if len(effects) != len(expected):
        raise ValueError('效果器记录不完整，请核对分轨、返回和母带链')
    for (stage,spec), item in zip(expected,effects):
        key = spec['effect']
        settings = spec.get('settings',{})
        if (item['stage'] != stage or item['effect'] != key or item['requested'] != settings
                or item['plugin'] != finish.fx.FX[key]):
            raise ValueError(stage+' 效果器或参数与处理方案不符')
        wet = finish.fx.MIX.get(key,[])
        for name in [*settings,*wet]:
            value = item['actual'].get(name,{})
            if not value:
                raise ValueError(stage+' 缺少参数读回 '+name)
            text(value,'display')
            finish.number(value['normalized'],.999 if name in wet else 0,1)
        if sha(base/item['state']) != item['sha256']:
            raise ValueError('效果器状态变更')
    if not any(i['stage']=='master' and i['non_gain_change'] is True for i in effects):
        raise ValueError('缺有效母带效果器记录')


def offline(report_path):
    data = load(report_path)
    if data.get('passed') is not True or data.get('warnings'):
        raise ValueError('离线渲染仍有未处理警告')
    base = report_path.parent
    paths = {k:base/text(data['stages'][k],'file') for k in ('raw','mix','master')}
    if 'recipe_sha256' in data and sha(base/'recipe.json') != data['recipe_sha256']:
        raise ValueError('分轨处理方案变更，请重新渲染')
    plan = load(base/'recipe.json')
    finish.validate(plan)
    rate, raw = finish.source(paths['raw'])
    total = np.zeros_like(raw)
    summed = np.zeros_like(raw)
    send = np.zeros_like(raw) if 'return' in plan else None
    measured = []
    for row, r in zip(plan['stems'], data['stems'], strict=True):
        if row['id'] != r['id'] or (base/row['file']).resolve() != (base/r['file']).resolve():
            raise ValueError('处理方案与渲染分轨不一致')
        if sha(base/r['file'])!=r['sha256'] or sha(base/r['processed'])!=r['processed_sha256']:
            raise ValueError('分轨变更，请重新渲染')
        sr, x = finish.source(base/r['file'])
        processed_sr, y = finish.source(base/r['processed'])
        if (sr != rate or processed_sr != rate or len(x) != data['source_frames']
                or len(x)+data['tail_frames'] != len(raw) or y.shape != raw.shape):
            raise ValueError('分轨与合奏时间轴不符')
        total[:len(x)] += x
        summed += y
        if 'send_db' in row:
            send += y * 10**(row['send_db']/20)
        source = np.pad(x,((0,data['tail_frames']),(0,0)))
        if not row.get('fx'):
            expected=finish.trim_pan(source,row.get('gain_db',0),row.get('pan',0))
            if 'gain_points' in row:
                expected=finish.ride(expected,row['gain_points'],rate,len(x))
            if not np.array_equal(expected,y):
                raise ValueError(row['id']+' 的电平、声像或局部增益与方案不一致')
            del expected
        delta = finish.stem_change(source, y, rate)
        del source
        measured.append(dict(id=r['id'], change=delta))
        del x, y
    if not np.array_equal(total, raw):
        raise ValueError('原始分轨相加与 raw.wav 不符')
    del total, raw
    wet=data.get('wet_return')
    tail=None
    if bool(wet) != (send is not None):
        raise ValueError('处理方案与实际全湿返回记录不符')
    if wet:
        wet_sr, y = finish.source(base/wet['file'])
        if sha(base/wet['file'])!=wet['sha256'] or rate != wet_sr or y.shape != summed.shape:
            raise ValueError('返回文件变更')
        tail,issues=finish.fx.inspect_return(finish.preview(send,rate),finish.preview(y,rate),
                                             delay=plan['return']['effect']=='delay')
        if issues:
            raise ValueError('返回需复核，'+'，'.join(issues))
        summed += y
        del y
    del send
    if not np.array_equal(summed, finish.source(paths['mix'])[1]):
        raise ValueError('处理后干轨加返回与 mix.wav 不符')
    del summed
    if (data['ceiling_dbtp'] != plan.get('ceiling_dbtp',-1)
            or data['tail_frames'] != round(plan.get('tail_s',5)*rate) or data['sample_rate'] != rate):
        raise ValueError('渲染报告与处理方案、返回或时间轴不一致')
    check_effects(plan, data['effects'], base)
    warnings, notes = finish.review_mix(measured, data['effects'], plan['stems'])
    if warnings:
        raise ValueError('，'.join(warnings))
    result = stages(paths, data['ceiling_dbtp'])
    for k, level in result['stages'].items():
        if level['sha256']!=data['stages'][k]['sha256']:
            raise ValueError('音频与原报告不符')
    return dict(**result,result='offline_audio_only', stems=measured, review_notes=notes,return_tail=tail,
                scope='仅离线音频检查，未证明来源、宿主路由、听感和走带。')


def bypass_check(item, names, base, mix_path, master_path):
    """Check the selected tracks and groups against excerpts from the delivered mix."""
    from mix_review import same_probe

    probes = item.get('bypass')
    if probes is None and len(names)==1:
        return dict(tracks=sorted(names), scope='单声部仅比较未混与混音导出，未另验插入旁路')
    if isinstance(probes,dict):
        probes=[probes]
    if not isinstance(probes,list) or not probes:
        raise ValueError('多轨混音需提供实际旁路片段 mix_evidence.bypass')
    rate, mix = finish.source(mix_path)
    _, master = finish.source(master_path)
    checked, files, results = set(), set(), []
    prior = {}
    for probe in probes:
        targets = probe.get('tracks')
        if (not isinstance(targets,list) or not targets or not all(isinstance(k,str) and k in names for k in targets)
                or len(set(targets)) != len(targets)):
            raise ValueError('旁路轨道须对应工程中已核对的声部')
        start = round(finish.number(probe.get('start_s'),0,86400)*rate)
        if 'keep' in probe:
            if 'file' in probe or start >= len(mix):
                raise ValueError('保留原声时给出实际复听位置和理由，旁路文件另列')
            results.append(dict(tracks=targets,start_s=start/rate,keep=text(probe,'keep')))
        else:
            if len(names)>1 and set(targets)==set(names):
                raise ValueError('全轨一起开关不能核对具体声部，请导出单轨或分组旁路')
            path = base/text(probe,'file')
            stamp = sha(path)
            sr, excerpt = finish.source(path)
            stop = start+len(excerpt)
            if rate != sr or len(excerpt) < .4*sr or stop > len(mix):
                raise ValueError('旁路片段与混音采样率或选段范围不符，至少导出 400 ms')
            window = mix[start:stop]
            # Screen equal-length excerpts cheaply. Re-read the entire file
            # before rejecting a match to preserve distinct, quiet edits.
            pcm = hashlib.sha256(np.ascontiguousarray(excerpt)).digest()
            sample = excerpt[::max(1,len(excerpt)//4096)].copy()
            candidates = prior.setdefault(len(excerpt),[])
            if pcm in files or same_probe(excerpt,master[start:stop]) or any(
                    same_probe(sample,part) and same_probe(excerpt,finish.source(old)[1])
                    for part,old in candidates):
                raise ValueError('旁路音频重复或使用了母带片段')
            files.add(pcm)
            candidates.append((sample,path))
            delta = evidence(excerpt,window,rate)
            corr = delta['best_scalar'] * rms(excerpt)/rms(window)
            if corr < .1:
                raise ValueError('旁路片段与混音相关过低，核对同一乐句、路由及极性')
            results.append(dict(tracks=targets,start_s=start/sr,end_s=stop/sr,sha256=stamp,
                                correlation=round(float(corr),5),change=delta,heard=text(probe,'heard')))
        checked.update(targets)
    if not files or checked != set(names):
        raise ValueError('需有实际分轨旁路对比，并覆盖全部声部。未核对 '+str(sorted(set(names)-checked)))
    return dict(probes=results,scope='核对同轴音频差异，保留原声的理由、实际旁路位置与听感需在宿主中确认')


def check_layout(base, spec, project, plan, fingerprint):
    """Rebuild expectations from the score and inspect the actual submission."""
    if not isinstance(spec,dict):
        raise ValueError('FLP 交付须提供 layout 下的全曲 midi 与 mapping，核对每个音色的样式、播放列表和混音台')
    midi, mapping = (base/text(spec,k) for k in ('midi','mapping'))
    chart, _, notes = layout.plan(mido.MidiFile(midi),load(mapping))
    tracks = selection.tracks(plan)
    if set(notes)!=set(tracks):
        raise ValueError('分组与实际选音轨名不一致 '+str(sorted(set(notes)^set(tracks))))
    for group in chart['groups']:
        for voice in group['channels']:
            chosen=tracks[voice['name']]['chosen']
            if any(text(chosen,field).casefold()!=voice[field].casefold() for field in ('plugin','preset')):
                raise ValueError(voice['name']+' 分组与实际选音的插件或预设身份不符')
    readback=layout_flp.verify(project,chart,notes)
    if readback['sha256']!=fingerprint:
        raise ValueError('分组核对时工程已更改，请用同一保存版本重验')
    if readback['issues']:
        raise ValueError('FLP 布局未通过 '+str(readback['issues']))
    if readback['warnings']:
        if not isinstance(spec.get('host_review'),str) or not spec['host_review'].strip():
            raise ValueError('请在宿主复核并写入 layout.host_review '+str(readback['warnings']))
        readback['host_review']=text(spec,'host_review')
    readback.update(midi_sha256=sha(midi),mapping_sha256=sha(mapping))
    return readback


def verify(path):
    record = load(path)
    base = path.parent
    def file(k):
        return base/text(record,k)
    plan_path = file('selection')
    plan = load(plan_path)
    receipt = file('receipt')
    check = selection.verify(plan_path,load(file('seal')),receipt)
    if check['result']!='evidence_consistent':
        raise ValueError('可编辑工程重开及逐轨改音未通过 '+str(check['errors']))
    preview = record.get('preview_stage')
    if preview not in ('mix','master'):
        raise ValueError('preview_stage 须说明工程直接输出 mix 或 master')
    if preview!='mix' and 'returns' in check['repeat']:
        raise ValueError('同遍并联返回核对只适用于未母带的线性合奏')
    if 'finish' in record:
        result=offline(file('finish'))
        if preview!='mix':
            raise ValueError('独立母带须与同工程混音导出衔接')
    else:
        result=stages({k:file(k) for k in ('raw','mix','master')},record['ceiling_dbtp'])
    if result['stages'][preview]['sha256']!=check['preview_sha256']:
        raise ValueError('同工程重开通过的输出与提交阶段不一致')
    if sha(file('release'))!=result['stages']['master']['sha256']:
        raise ValueError('交付试听与核验过的母带不是同一份文件')
    if record.get('project_sha256')!=check['project_sha256']:
        raise ValueError('来源工程不一致')
    for stage in ('mix','master'):
        section = stage+'_evidence'
        item=record[section]
        for k in ('decisions','routing','actual_settings','matched_listening','original_listening'):
            text(item,k)
        if item.get('bypass_checked') is not True:
            raise ValueError('需要实际旁路复听')
        coverage = result['changes'][stage]['coverage']
        if coverage['local_only']:
            note = item.get('coverage_review')
            if not isinstance(note,str) or not note.strip():
                raise ValueError(f"{section} 仅 {coverage['changed_windows']}/{coverage['active_windows']} "
                                 f"个有声窗有变化，请复听 {coverage['recheck_s']:g} 秒附近等其余段落，"
                                 '在 coverage_review 写明保留理由')
    if 'finish' not in record or 'bypass' in record['mix_evidence']:
        paths = {k:file(k) if 'finish' not in record else file('finish').parent/result['stages'][k]['file']
                 for k in ('mix','master')}
        result['mix_probe'] = bypass_check(record['mix_evidence'],selection.tracks(plan),base,
                                           paths['mix'],paths['master'])
    elif not set(selection.tracks(plan)).issubset({s['id'] for s in result['stems']}):
        raise ValueError('离线分轨名未覆盖工程声部，请补充宿主分组旁路对比')
    run=load(file('transport'))
    if (run.get('project_sha256')!=check['project_sha256'] or
        run.get('host')!=load(receipt)['host'] or transport.verify(run)['result']!='record_complete'):
        raise ValueError('缺少同工程实际走带记录，不能按完成交付')
    project=plan_path.parent/plan['project']
    if project.suffix.casefold()=='.flp':
        report=inspect_flp.audit(project,file('before') if 'before' in record else None)
        if report['status'] in ('partial','review_faders') or report['warnings']:
            raise ValueError('FLP 推子或未覆盖事件需复核')
        result['layout']=check_layout(base,record.get('layout'),project,plan,check['project_sha256'])
    result.update(result='records_consistent',selection=check,
                  scope='文件及证据记录一致。人工记录、音乐质量和实际走带真实性须由操作者负责。')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['offline','verify'])
    parser.add_argument('record',type=Path)
    args=parser.parse_args()
    sys.stdout.reconfigure(encoding='utf8')
    try:
        result=(offline if args.action=='offline' else verify)(args.record)
        print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
    except (ValueError,OSError,KeyError,TypeError,AttributeError,IndexError,struct.error,EOFError) as e:
        print(json.dumps(dict(result='unverified',error=str(e)),ensure_ascii=False))
        sys.exit(2)
