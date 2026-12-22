"""Offline sound design for known local VST3 instruments. Run via isolated worker."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import numpy as np

HERE = Path(__file__).resolve()
sys.path[:0] = [str(HERE.parent), str(HERE.parents[2]/'daw-audition/scripts')]
from search import minimize, unit, validate
from audition import SR, decode, emit, export, notes, stats, write, write_stem
from bank import HOSTS, VST
from timbre import features, distance, VERSION
from hiss_guard import reference_target
from slices import inspect_probe
import matching


HOST = {'serum': HOSTS['serum'], 'vital': VST/'Vital.vst3'}


def normal_settings(values):
    if not isinstance(values, dict) or not all(isinstance(k,str) and k.strip() for k in values):
        raise ValueError('设置需按插件参数原名给出')
    return {name: unit(v) for name,v in values.items()}


def read_plan(path):
    plan = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(plan,dict) or set(plan)-set('synth preset fixed search initial budget seed fit check noise_policy'.split()):
        raise ValueError('请核对方案字段')
    if plan.get('noise_policy', 'auto') not in ('auto', 'intentional'):
        raise ValueError('noise_policy 取 auto 或 intentional')
    if plan.get('synth') not in HOST:
        raise ValueError('synth 支持 serum 或 vital')
    plan['fixed'] = normal_settings(plan.get('fixed', {}))
    if 'preset' in plan:
        preset = (path.parent/plan['preset']).resolve(strict=True)
        if preset.suffix.lower() not in ('.serumpreset','.vstpreset') or not preset.is_file():
            raise ValueError('请使用匹配的 .vstpreset 或 Serum 2 .SerumPreset 文件')
        plan['preset'] = preset
    return plan


def probe(item, base):
    if not isinstance(item,dict) or set(item)-set('file start seconds key velocity hold'.split()):
        raise ValueError('每个单音请给出 file、key、velocity、hold，可带 start 和 seconds')
    key, vel, hold = item['key'], item['velocity'], item['hold']
    start, seconds = item.get('start', 0), item.get('seconds', 2.)
    if type(key) is not int or type(vel) is not int or not (0<=key<=127 and 1<=vel<=127):
        raise ValueError('请核对 MIDI 键号和力度')
    if (not all(type(x) in (int,float) and math.isfinite(x) for x in (hold,start,seconds))
            or start < 0 or not .1 <= seconds <= 2 or not .01 <= hold < seconds-.04):
        raise ValueError('选段 0.1–2 秒，hold 从按键算起，须预留 40 ms 起点及放键时间')
    file = (base/item['file']).resolve(strict=True)
    audio = decode(file, seconds, start)
    length = len(audio)/SR
    if length <= hold+.04:
        raise ValueError(f'{file.name} 实际导出长度不足以覆盖按键和放键')
    quality = inspect_probe(audio, SR, key)
    if quality['issues']:
        raise ValueError(f"{file.name} {'；'.join(quality['issues'])}。改选干净单音或用 slices.py 重新检查。")
    events = [(bytes([144,key,vel]),.04),(bytes([128,key,0]),.04+hold)]
    return dict(info=dict(file=str(file), key=key, velocity=vel, hold=hold, start=start, seconds=length,
                          slice_check=quality),
                audio=audio, target=features(audio,SR), events=events, duration=length,
                digest=hashlib.sha256(audio.tobytes()).hexdigest())


def examples(plan, base):
    fit, check = plan['fit'], plan.get('check', [])
    if not isinstance(fit,list) or not isinstance(check,list) or not 1 <= len(fit) <= 4 or len(check)>4:
        raise ValueError('需要 1–4 个拟合音，可另附最多 4 个独立复核音')
    signals = [probe(note,base) for note in fit+check]
    if len({x['digest'] for x in signals}) != len(signals):
        raise ValueError('发现重复音频，拟合与复核需使用不同的选段')
    for a in signals[:len(fit)]:
        for b in signals[len(fit):]:
            x,y = a['info'],b['info']
            if x['file']==y['file'] and max(x['start'], y['start']) < min(x['start']+x['seconds'], y['start']+y['seconds'])-1/SR:
                raise ValueError('同一文件的拟合与复核选段不能重叠')
    return signals[:len(fit)], signals[len(fit):]


class Instrument:
    def __init__(self, synth, preset=None):
        # Pedalboard 0.9.26 exposes name-based controls. A reset after loading
        # can replace Serum processor parameters with the controller defaults.
        from vst_worker import load_plugin, serum
        self.synth = synth
        self.plugin = load_plugin(str(HOST[synth]), **({'plugin_name':'Serum 2'} if synth=='serum' else {}))
        self.base = None
        original = self.plugin.preset_data
        if preset:
            if preset.suffix.lower() not in ('.vstpreset','.serumpreset'):
                raise ValueError('预设格式不支持，请用匹配的 VST3 或 Serum 2 原生预设')
            raw = preset.read_bytes()
            if preset.suffix.casefold()=='.serumpreset':
                if synth != 'serum':
                    raise ValueError('Serum 原生预设仅限 serum')
                raw = serum(raw,original)
            if len(raw)<48 or raw[:4]!=b'VST3' or raw[8:40]!=original[8:40]:
                raise ValueError('预设与插件类 ID 不匹配')
            self.base = raw
            self.plugin.preset_data = raw
            time.sleep(.3)
        self.names = [p.name for p in self.plugin._parameters]

    def param(self, name):
        if self.names.count(name)!=1:
            raise ValueError(f'未能唯一定位参数 {name}，请使用 params 查当前版本')
        # Reacquire on each access. Plugin resets invalidate native handles.
        return self.plugin._get_parameter(name)

    def describe(self, names):
        out = {}
        for name in names:
            p = self.param(name)
            out[name] = dict(raw=p.raw_value,display=p.string_value.strip(),unit=p.label,
                             at=[p.get_text_for_raw_value(v).strip() for v in (0,.25,.5,.75,1)])
        return out

    def play(self, values, events, duration):
        v = self.plugin
        v.reset()
        if self.base is not None:
            v.preset_data = self.base
        for name, val in values.items():
            p = self.param(name)
            if self.base is not None and abs(p.raw_value-val)<1.e-6:
                # Re-send a changed value so a stale controller cannot elide the update.
                p.raw_value = .25 if val>.5 else .75
            p.raw_value = val
            del p
        # A reset or preset change can emit a transient before any key is
        # pressed. Flush it separately so it never becomes the measured attack.
        v([], sample_rate=SR, duration=.7, buffer_size=512, reset=False)
        x = v(events, sample_rate=SR, duration=duration, buffer_size=512, reset=False)
        if x.ndim!=2 or x.shape[0]!=2:
            raise ValueError('需要立体声乐器输出')
        return np.ascontiguousarray(x.T)


def save_json(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False,indent=2),encoding='utf-8')


def summary(values):
    return {k:v for k,v in values.items() if k not in ('envelope','spectra','partial_power','motion')}


def review(fit, check, before, reopened, issues):
    """Check the reloaded winner once, never optimize on held-out recordings."""
    measured = {}
    keep_baseline = False
    for name, items, section in [('fit', fit, slice(0,len(fit))), ('check', check, slice(len(fit),None))]:
        if not items:
            continue
        old = matching.evaluate(items, [note for _,note in before[section]])
        new = matching.evaluate(items, [note for _,note in reopened[section]])
        measured[name] = dict(before=old, after=new)
        if old['distance'] - new['distance'] < .001:
            issues.append(f'{name} 重载后未见明确改善，保留起始版，核实旋钮和发声结构。')
            keep_baseline = True
        for n, (a,b) in enumerate(zip(old['notes'],new['notes']),1):
            if b > a + .002:
                issues.append(f'{name}{n} 重载后比起始版更远，不能用其他音的改善抵消。')
                keep_baseline = True
        for a,b in zip(old['velocity_pairs'],new['velocity_pairs']):
            if b['error_db'] >= 3:
                issues.append(f"{name}{b['soft']} 与 {name}{b['loud']} 强弱差偏离参考 {b['error_db']:.1f} dB，核对力度路由与录音增益。")
                if b['error_db'] > a['error_db'] + .5:
                    keep_baseline = True
    decision = 'keep_baseline' if keep_baseline else ('review_only' if issues else 'audition')
    return decision, measured


def fit_patch(plan, base, out):
    fit, check = examples(plan,base)
    for item in fit+check:
        item['raw_target'] = matching.profile(item['audio'], SR, item['target'])
        item['target'], item['noise_guard'] = reference_target(
            item['audio'], SR, item['raw_target'], plan.get('noise_policy', 'auto'), extract=matching.profile)
    knobs, fixed = plan['search'], plan['fixed']
    initial = normal_settings(plan.get('initial', {}))
    validate(knobs, initial)
    if set(fixed) & set(knobs):
        raise ValueError('fixed 与 search 不可重复指定同一控制')
    synth = plan['synth']
    voice = Instrument(synth,plan.get('preset'))
    for key in [*knobs,*fixed]:
        voice.param(key)
    errors = []

    def test(values, item):
        audio = voice.play(values, item['events'], item['duration'])
        peak,_ = stats(audio)
        if np.max(abs(audio[:round(.030*SR)])) > .01*peak:
            raise ValueError('按键前已有明显信号，核对拖尾、噪声或自运行音序器')
        return audio,matching.profile(audio,SR)

    def objective(trial):
        try:
            # Held-out examples never participate in selection.
            rendered = [test({**fixed,**trial},item)[1] for item in fit]
            return matching.evaluate(fit,rendered)['distance']
        except ValueError as exc:
            if len(errors)<3:
                errors.append(str(exc))
            return None

    best, history = minimize(objective, knobs, initial, plan.get('budget',96), plan.get('seed',42))
    if history[0]['distance'] is None:
        raise ValueError('起始音色无效，先用 render 调整初始发声')
    values = {**fixed,**best['settings']}
    first = {**fixed,**history[0]['settings']}
    before = [test(first, item) for item in fit+check]
    after = [test(values, item) for item in fit+check]
    # Serialize the winning state, never the last optimizer proposal.
    raw = voice.plugin.preset_data
    controls = voice.describe(values)
    del voice
    dest = out/'candidate.vstpreset'
    with tempfile.TemporaryDirectory(dir=out) as folder:
        staged = Path(folder)/dest.name
        staged.write_bytes(raw)
        voice = Instrument(synth,staged)
        reopened = [test({},item) for item in fit+check]
    differences = {k:round(voice.param(k).raw_value-controls[k]['raw'],6) for k in values
                   if abs(voice.param(k).raw_value-controls[k]['raw'])>1.e-4}
    issues, evidence = [], []
    if differences:
        issues.append('重载后控制器显示与保存前不同，需核对宿主显示。下列距离按重载后实际发声计算。')
    if not check:
        issues.append('未提供独立音高或力度复核，不能推断其他演奏的效果。')
    elif not ({(n['info']['key'],n['info']['velocity']) for n in check}
              - {(n['info']['key'],n['info']['velocity']) for n in fit}):
        issues.append('复核未覆盖新的音高与力度组合，建议另取一个音。')
    played = {}
    for i,(item,(a,fa),(b,fb),(c,fc)) in enumerate(zip(fit+check,before,after,reopened)):
        group = 'fit' if i<len(fit) else 'check'
        label = group+str((i if group=='fit' else i-len(fit))+1)
        event = (item['info']['key'],item['info']['velocity'])
        fingerprint = hashlib.sha256(c.tobytes()).digest()
        if fingerprint in played and played[fingerprint][1] != event:
            issues.append(f"{played[fingerprint][0]} 和 {label} 的键号或力度不同，重载后却输出完全相同的波形，核实映射。")
        played[fingerprint] = (label,event)
        target = item['target']
        original = matching.comparison(target,fa,triggered=True)
        final = matching.comparison(target,fc,triggered=True)
        reload_gap = matching.score(fb,fc,triggered=True)
        for warning in item['info'].get('slice_check', {}).get('warnings', []):
            issues.append(f'{label} {warning}')
        if final['pitch_delta_cents'] is not None and abs(final['pitch_delta_cents']) >= 50:
            issues.append(label+' 候选与参考估算音高相差至少半音，先核查键号、移调或音高误识别。')
        if final['pitch_delta_cents'] is None:
            issues.append(label+' 未能同时确认参考与候选的周期，先独立复核音高和发声结构。')
        if reload_gap>.03:
            issues.append(f'{label} 重载前后音色变化较大，检查随机相位、采样、效果尾音和状态召回。')
        elif reload_gap > .001 and reload_gap >= original['distance'] - final['distance']:
            issues.append(f'{label} 改善量未超过重载差异，先复测随机性与召回。')
        row = dict(group=group,input=item['info'],reference=summary(target),before=original,
                   candidate=summary(fc),after=final,pre_reload_distance=matching.score(target,fb,triggered=True),
                   reload_distance=reload_gap, noise_guard=item['noise_guard'])
        if item['noise_guard']['weighted']:
            raw_target = item['raw_target']
            row.update(raw_reference=summary(raw_target),
                       raw_distances=dict(before=matching.score(raw_target,fa,triggered=True),
                                          after=matching.score(raw_target,fc,triggered=True)))
            final['advice'].insert(0,'原参考含持续宽带底噪候选。先核实声部和演奏意图，勿为贴近底噪而加噪或提亮。')
        clips = [np.array(x,copy=True) for x in (item['audio'],a,c)]
        records = [dict(id=n,name=n) for n in ('reference','baseline','candidate')]
        matched = export(out/label,'files',clips,records,[])
        issues.extend(label+' '+warning for warning in matched['issues'])
        row['compare'] = label+'/compare.wav'
        evidence.append(row)
    decision, evaluation = review(fit,check,before,reopened,issues)
    report = dict(synth=synth, instrument=str(HOST[synth]),preset=dest.name, sha256=hashlib.sha256(raw).hexdigest(),
                  decision=decision, evaluation=evaluation, fit_metric=matching.METRIC,
                  feature_version=VERSION, trials=len(history), invalid_trials=sum(x['distance'] is None for x in history),
                  examples_of_failures=errors,initial=first, requested=values, controls=controls,
                  reload_control_delta=differences, notes=evidence, issues=issues,
                  scope='启发式单音距离，只可同目标比较。复核音不参与调参。audition 仅表示可进入乐句试听，未确认还原度或宿主召回。')
    with dest.open('xb') as stream:
        stream.write(raw)
    save_json(out/'trials.json',history)
    save_json(out/'report.json',report)
    recipe = dict(synth=synth,fixed=values)
    if plan.get('preset'):
        recipe['preset'] = str(plan['preset'])
    save_json(out/'recipe.json',recipe)
    save_json(out/'baseline.json',dict(recipe, fixed=first))
    save_json(out/'recall.json',dict(synth=synth, preset=dest.name))
    return dict(decision=decision,preset=str(dest),trials=len(history),report=str(out/'report.json'),issues=issues,
                comparisons=[dict(group=r['group'],key=r['input']['key'],before=r['before']['distance'],
                                  compare=r['compare'],
                                  after=r['after']['distance'],reload=r['reload_distance'],
                                  noise_weighted=r['noise_guard']['weighted']) for r in evidence])


def render(plan, mid, out, *, stem=False):
    if set(plan)-{'synth','fixed','preset'}:
        raise ValueError('render 读 recipe.json 或仅含 synth、fixed、preset 的方案')
    midi_stamp=hashlib.sha256(mid.read_bytes()).hexdigest()
    seq, duration = notes(mid,full=stem)
    voice = Instrument(plan['synth'],plan.get('preset'))
    x = voice.play(plan['fixed'],seq,duration)
    if hashlib.sha256(mid.read_bytes()).hexdigest()!=midi_stamp:
        raise ValueError('演奏中 MIDI 已更改，请核实原谱后重试')
    peak,_ = stats(x)
    gain = min(1.,.88/peak)
    if not stem:
        write(out/'render.wav', x*gain)
    (out/'patch.vstpreset').write_bytes(voice.plugin.preset_data)
    report = dict(synth=plan['synth'],seconds=duration, common_trim_db=20*math.log10(gain),
                  controls=voice.describe(plan['fixed']), source=str(mid),file=str(out/'render.wav'),
                  note='单通道离线演奏，生成音色须独立重载核实，音符时间按 MIDI 速度图处理，VST 内同步另验。')
    if stem:
        report.update(write_stem(out,x,duration,mid))
    save_json(out/'report.json',report)
    return report


def worker(args):
    if args.cmd=='params':
        v = Instrument(args.synth,args.preset)
        names = [n for n in v.names if args.match.casefold() in n.casefold() and v.names.count(n)==1]
        return dict(synth=args.synth,matched=len(names),parameters=v.describe(names[:args.limit]),
                    scope='at 对应归一化位置 0、0.25、0.5、0.75、1。载入既有预设时显示可能滞后，须试听。')
    plan = read_plan(args.plan)
    args.out.mkdir(parents=True,exist_ok=False)
    if args.cmd=='fit':
        return fit_patch(plan,args.plan.parent,args.out)
    return render(plan,args.midi,args.out,stem=args.stem)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='cmd',required=True)
    c = sub.add_parser('params')
    c.add_argument('synth',choices=HOST)
    c.add_argument('--preset',type=Path)
    c.add_argument('--match',required=True)
    c.add_argument('--limit',type=int,default=40)
    for mode in ('fit','render'):
        c = sub.add_parser(mode)
        c.add_argument('plan',type=Path)
        c.add_argument('--out',required=True,type=Path)
        if mode=='render':
            c.add_argument('--midi',type=Path,required=True)
            c.add_argument('--stem',action='store_true',help='按原速度图导出整轨，保留浮点原始电平')
    p.add_argument('--worker',type=Path,help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.worker:
        with args.worker.open('x',encoding='utf-8') as f:
            json.dump(worker(args),f,ensure_ascii=False,allow_nan=False)
        return
    if args.cmd!='params' and args.out.exists():
        raise ValueError('请指定全新目录，禁止覆盖原件')
    if args.cmd=='params' and not 1<=args.limit<=500:
        raise ValueError('limit 取 1–500')
    base = args.out.parent if args.cmd!='params' else Path.cwd()
    base.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base,prefix='synth-') as temp:
        tmp = Path(temp)/'response.json'
        cmd = [sys.executable,'-IBu','-X','utf8',str(HERE),'--worker',str(tmp),*sys.argv[1:]]
        r = subprocess.run(cmd,capture_output=True,stdin=subprocess.DEVNULL,timeout=600,
                           creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if r.returncode or not tmp.is_file():
            message = (r.stdout+r.stderr).decode('utf-8','replace').strip()[-600:]
            raise ValueError(message or f'合成器工作进程异常退出 {r.returncode}')
        result = json.loads(tmp.read_bytes())
        emit(result)
        if result.get('issues'):
            sys.exit(2)


if __name__=='__main__':
    try:
        main()
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError, ImportError,
            subprocess.TimeoutExpired, EOFError) as exc:
        emit({'error':str(exc)})
        sys.exit(1)
