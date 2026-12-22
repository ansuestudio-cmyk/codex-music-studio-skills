"""Shortlist instruments. Bind the chosen trial, delivered project and preview to a reopen/edit check."""
from pathlib import Path
import argparse
import hashlib
import json
import math
import re
import struct
import sys

import mido
import numpy as np
from scipy.io import wavfile

SCRIPTS = Path(__file__).resolve().parent
sys.path[:0] = [str(SCRIPTS), str(SCRIPTS.parents[1] / 'daw-mixer/scripts')]
import bank
import inspect_flp
from performance import decode
from score import Bars, read_notes


PREFERRED = {'piano': ('pianoteq', 'kontakt'), 'strings': ('vsl', 'kontakt')}
FAMILIES = {'piano', 'strings', 'guitar', 'synth', 'bass', 'drum', 'any'}
PRINT = re.compile(r'(?:^|[ _.-])(print|freeze|bounce|stem)(?:$|[ _.-])|冻结|预渲染', re.I)
PLACEHOLDER = re.compile(r'placeholder|dummy|temp(?:orary)?[ _.-]|占位|临时替代|廉价替代', re.I)


def text(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{key} 需要非空文本证据')
    return value.strip()


def number(obj, key):
    if type(obj.get(key)) is not int or obj[key] < 0:
        raise ValueError(f'{key} 应为非负整数')
    return obj[key]


def load(path):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError('需要 JSON 对象')
    return data


def sha(path):
    with Path(path).open('rb') as f:
        if not f.read(1):
            raise ValueError('证据文件为空')
        f.seek(0)
        return hashlib.file_digest(f, 'sha256').hexdigest()


def tracks(plan):
    rows = plan.get('tracks')
    if not isinstance(rows, list) or not rows or any(not isinstance(r, dict) for r in rows):
        raise ValueError('tracks 须逐轨列出对象')
    table = {text(r, 'name'): r for r in rows}
    if len(rows) != len(table):
        raise ValueError('轨名重复，请使用唯一声部名')
    return table


def engine(plugin):
    label = bank.key(plugin)
    if label.startswith(('viennasynchron', 'vslsynchron', 'synchronplayer')):
        return 'vsl'
    return next((h for h in bank.HOSTS if label.startswith(h)), None)


def requested(row):
    if 'required' not in row:
        return None
    rule = row['required']
    text(rule, 'instruction')
    return identity(rule)


def identity(item):
    return tuple(text(item, k).casefold() for k in ('plugin', 'preset'))


def needs(row):
    family = text(row, 'family')
    if family not in FAMILIES:
        raise ValueError('请按 bank.py 的 family 分类')
    return dict(family=family, purpose=text(row, 'purpose'), articulation=text(row, 'articulation'),
                role=row.get('role'), required=requested(row))


def recommend(plan, limit=3):
    """Text/role matches are leads only. Do not auto-select a sound or silently replace a requirement."""
    if not bank.INDEX.is_file():
        raise ValueError('无本机音源索引，先在已确认目录的制作任务中运行 bank.py scan')
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError('limit 范围为每库 1–20')
    style = text(plan, 'style')
    report = {}
    for name, row in tracks(plan).items():
        spec = needs(row)
        required = spec['required']
        host = engine(required[0]) if required else None
        preferred = (host,) if required else PREFERRED.get(spec['family'], ())
        query = required[1] if required else row.get('query')
        # A library container may lack the technique tag. Keep it as a manual inspection lead.
        queries = [query] if query else [spec['articulation'], None]
        groups = {}
        for term in queries:
            result = bank.find(argparse.Namespace(family=spec['family'], role=spec['role'], style=style,
                               text=term, host=host, format=None, strict_style=False, preview=False, limit=limit))
            for hit in result['hits']:
                if required and (host is None or hit['host'] != host or not hit.get('exact_name')):
                    continue
                if preferred and hit['host'] not in preferred:
                    continue
                group = groups.setdefault(hit['host'], [])
                if len(group) < limit and not any(item['id'] == hit['id'] for item in group):
                    item = {k: hit[k] for k in ('id','name','bank','format','test','tags','style_match',
                                                'plugin_present') if k in hit}
                    item.update(matched_text=term, container_only=hit['format']=='syvolume')
                    group.append(item)
        report[name] = dict(**spec, candidates={k:groups.get(k, []) for k in preferred if k} or groups,
                            missing=[h or required[0] for h in preferred if h not in groups])
    return dict(style=style, tracks=report, roots_changed=result['roots_changed'], scanned=result['scanned'],
                unreadable=result['unreadable'],
                notice='只列检索候选。奏法未命中需查库内映射。指定音源缺失先修复，未试听不做定稿。')


def inspect(path):
    """Expose the actual generator, ignoring optimistic channel labels."""
    raw = inspect_flp.read(path, layout=True)
    flags = []
    for ch in raw['channels']:
        instrument = bank.key(ch['instrument'])
        why = []
        if instrument == 'flkeys':
            why.append('FL Keys 需用户明确指定')
        if instrument in ('sampler', 'audioclip') or ch['type'] in (0, 4):
            why.append('采样或音频片段，复核是否为原始演奏')
        if PRINT.search(ch['label']) or PRINT.search(ch.get('sample', '')):
            why.append('PRINT 或冻结层不能代替原轨')
        if why:
            flags.append(dict(channel_id=ch['channel_id'], label=ch['label'], plugin=ch['instrument'], why=why))
    return dict(sha256=raw['sha256'], channels=raw['channels'], flags=flags,
                warnings=raw['warnings'], nonempty_events=raw['nonempty_events'], scope=raw['scope'])


def _layout(plan, data):
    channels = {c['channel_id']: c for c in data['channels']}
    instruments, auxiliary, issues = {}, [], []
    if data['warnings'] or not data['nonempty_events']['note_blocks']:
        issues.append('FLP 未可靠解码或没有识别到音符块，请复核版本和可编辑原谱')
    for name, row in tracks(plan).items():
        cid = number(row, 'channel_id')
        ch = channels.get(cid)
        if cid in instruments or not ch:
            issues.append(f'{name} 的通道 ID 重复或不存在')
            continue
        instruments[cid] = name
        plugin = bank.key(ch['instrument'])
        if plugin != bank.key(text(row['chosen'], 'plugin')) or number(row, 'insert') != ch.get('insert'):
            issues.append(f"{name} 实际为 {ch['instrument']} → {ch.get('insert')}，与选定乐器或插入轨不符")
        if ch['type'] in (4, 5) or plugin in ('audioclip','automation','fruitywrapper','midiout','') or (
                PRINT.search(ch['label']) or PRINT.search(ch.get('sample', ''))):
            issues.append(f'{name} 只找到音频、控制或未识别的实例，需实际可发声的原始乐器')
        if plugin == 'sampler' or ch['type'] == 0:
            if row['family'] != 'drum' or not ch.get('sample'):
                issues.append(f'{name} 不能用普通 Sampler 代替乐器')
        elif ch.get('state_hash'):
            if row['chosen'].get('state_hash') != ch['state_hash']:
                issues.append(f'{name} 选定状态与交付 FLP 不符，重新核对实际补丁')
        elif plugin != 'flkeys':
            issues.append(f'{name} 没有识别到音源状态，需核对补丁')
    for aux in plan.get('aux', []):
        cid = number(aux, 'channel_id')
        ch = channels.get(cid)
        if not ch or cid in instruments or cid in auxiliary:
            issues.append(f'辅助轨 {cid} 的通道 ID 重复或不存在')
            continue
        text(aux, 'purpose')
        kind = text(aux, 'kind')
        if kind == 'freeze':
            if ch['type'] not in (0, 4) or not ch.get('sample'):
                issues.append(f'冻结轨 {cid} 应为辅助录音')
            if aux.get('original') not in instruments.values():
                issues.append(f'冻结轨 {cid} 缺少可恢复的原始声部')
        elif kind == 'recording':
            if ch['type'] not in (0,4) or PRINT.search(ch['label']) or PRINT.search(ch.get('sample','')):
                issues.append(f'通道 {cid} 非独立录音或标有 PRINT')
        elif kind != 'muted':
            issues.append(f'通道 {cid} 未说明辅助用途')
        auxiliary.append(cid)
    for cid, ch in channels.items():
        if cid not in instruments and cid not in auxiliary and ch['type'] != 5:
            issues.append(f"未核对通道 {cid} {ch['label']} / {ch['instrument']}")
    return issues


def _wave(path):
    if path.suffix.lower() != '.wav':
        raise ValueError('验收需要同采样率未归一化 WAV')
    try:
        rate, samples = wavfile.read(path, mmap=True)
    except ValueError:
        rate, samples = wavfile.read(path)
    if (not 8000 <= rate <= 192000 or not len(samples) or samples.dtype.kind not in 'if'
            or samples.ndim == 2 and samples.shape[1] > 2):
        raise ValueError('需有效的有符号 PCM 或浮点 WAV')
    return rate, samples.reshape(len(samples), -1)


def _float(samples):
    audio = samples.astype(float)
    if not audio.size or not np.isfinite(audio).all():
        raise ValueError('音频为空或含非有限样本')
    return audio / (2 ** (8*samples.dtype.itemsize - 1)) if samples.dtype.kind == 'i' else audio


def _trial(row, base):
    spec = needs(row)
    chosen = row['chosen']
    key = identity(chosen)
    for field in ('reason', 'controls', 'routing'):
        text(chosen, field)
    if spec['required'] and key != spec['required']:
        raise ValueError('与用户指定补丁不符，先修复或取得明确换库授权')
    plugin = bank.key(key[0])
    if plugin in ('audioclip','automation','') or PRINT.search(' '.join(key)):
        raise ValueError('不能用 PRINT 与音频片段替代原乐器')
    if (plugin in ('flkeys','sampler') or PLACEHOLDER.search(' '.join(key))) and not spec['required']:
        raise ValueError('缺少用户明确指定，拒绝占位音源')
    if plugin == 'sampler' and spec['family'] != 'drum':
        raise ValueError('不能用 Sampler 替代演奏音源')
    renders, hosts, signatures = {}, set(), []
    for item in row.get('trials', []):
        instrument = identity(item)
        text(item, 'heard')
        text(item, 'in_mix')
        sound = base / text(item, 'audio')
        rate, raw = _wave(sound)
        if len(raw) > rate * 60:
            raise ValueError('试奏选段过长，应提交同乐句 60 秒内的对照')
        samples = _float(raw)
        if np.max(np.std(samples, axis=0)) < 1e-6:
            raise ValueError('试奏无有效发声')
        # Probe across the phrase, then recheck possible gain/polarity copies on the whole file.
        signature = samples[::1+len(samples)//32768].copy().ravel()
        signature /= max(1e-12, np.linalg.norm(signature))
        if instrument in renders:
            raise ValueError('候选重复，检查实际补丁')
        for sr, shape, y, path in signatures:
            if rate == sr and samples.shape == shape and abs(float(np.dot(signature, y))) > .9999999:
                prior = _float(_wave(path)[1])
                ratio = float(np.sum(samples*prior)) / float(np.sum(prior**2))
                if _rms(samples-ratio*prior) < 1e-4 * _rms(samples):
                    raise ValueError('候选波形重复，检查实际补丁')
        signatures.append((rate, samples.shape, signature, sound))
        hosts.add(engine(instrument[0]))
        renders[instrument] = sha(sound)
    if key not in renders:
        raise ValueError('选中补丁缺少真实乐句和合奏听辨')
    text(row, 'phrase')
    if not spec['required']:
        preferred = PREFERRED.get(row['family'], ())
        for host in preferred:
            if host not in hosts:
                text(row.get('unavailable', {}), host)
        if preferred and not hosts.intersection(preferred):
            raise ValueError('优先音源均未实测，先修复或取得用户明确替代授权')
        if len(renders) < 2:
            text(row, 'no_alternative')
    return list(renders.values())


def snapshot(plan_path):
    """Hash the actual delivery, audio renders and selection. No project or audio writes."""
    plan = load(plan_path)
    text(plan, 'style')
    base = plan_path.parent
    project, preview = (base / text(plan, key) for key in ('project','preview'))
    data = inspect(project) if project.suffix.casefold() == '.flp' else None
    issues = _layout(plan, data) if data else []
    if plan.get('prints_off') is not True:
        issues.append('试听导出前须关闭所有 PRINT 和冻结辅助轨')
    for field in ('channel_id', 'insert'):
        numbers = [number(row, field) for row in tracks(plan).values()]
        if field == 'channel_id' and len(set(numbers)) != len(numbers):
            issues.append('声部通道 ID 不能重复')
    sounds = {}
    for name, row in tracks(plan).items():
        try:
            sounds[name] = _trial(row, base)
        except ValueError as err:
            issues.append(name + ' ' + str(err))
    if issues:
        raise ValueError(' / '.join(issues))
    _wave(preview)
    return dict(plan_sha256=sha(plan_path), project_sha256=data['sha256'] if data else sha(project),
                preview_sha256=sha(preview), trials=sounds,
                states={str(c['channel_id']):c.get('state_hash') for c in data['channels']} if data else {})


def _notes(path):
    midi = mido.MidiFile(path)
    routes, _ = decode(midi)
    lanes, issues = read_notes(routes, Bars(midi, 0))
    if issues or len(lanes) != 1:
        raise ValueError('请从宿主导出单轨、单路由、无配对歧义的 MIDI')
    lane, notes = next(iter(lanes.items()))
    metadata = [(route, tick, ti, msg.bytes()) for route, events in routes.items()
                for tick, _, ti, msg in events if msg.type not in ('note_on','note_off')]
    # Keep tempo and meter, ignoring track names and header text.
    for ti, track in enumerate(midi.tracks):
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type in ('set_tempo','time_signature'):
                metadata.append((ti, tick, msg.bytes()))
    return (midi.ticks_per_beat, lane, metadata), notes


def _note_change(before, after):
    header, original = _notes(before)
    check, edited = _notes(after)
    if header != check or len(original) != len(edited):
        raise ValueError('MIDI 速度、控制、路由或音符数改变')
    # Sorted rows alone mismatch a note moved across another voice in the same chord.
    old, new = set(original) - set(edited), set(edited) - set(original)
    if len(old) != 1 or len(new) != 1:
        raise ValueError('需要恰好一个音符发生变化')
    x, y = old.pop(), new.pop()
    if x.key == y.key or (x.start, x.end, x.velocity) != (y.start, y.end, y.velocity):
        raise ValueError('只改一个键号，保留其余演奏参数')
    return dict(old=x.key, new=y.key, tick=x.start, time=x.seconds)


def _db(rms):
    return round(20 * math.log10(max(rms, 1e-9)), 3)


def _rms(data):
    return float(np.sqrt(np.mean(data**2)))


def _repeat(preview, reopened, returns=None):
    if preview.samefile(reopened):
        raise ValueError('重开后需另存一份独立导出')
    rate, x = _wave(preview)
    sr, y = _wave(reopened)
    if sr != rate or y.shape != x.shape:
        raise ValueError('试听和重开重导的采样率、声道或时长不符')
    # Stream blocks to bound memory for full songs. No gain, polarity or delay compensation.
    power = residual = mix_power = mix_error = wet_power = other_power = 0.
    wet_blocks = []
    if returns is not None:
        a_wet, b_wet = returns
        if a_wet.shape != x.shape or b_wet.shape != x.shape:
            raise ValueError('同遍录制的全湿返回必须和各自的总混完全同轴')
    worst = -180.
    for i in range(0,len(x), rate):
        a, b = _float(x[i:i+rate]), _float(y[i:i+rate])
        if returns is not None:
            u, v = _float(a_wet[i:i+rate]), _float(b_wet[i:i+rate])
            mix_power += float(np.sum(a*a))
            mix_error += float(np.sum((a-b)**2))
            wet_power += float(np.sum(u*u))
            other_power += float(np.sum(v*v))
            wet_blocks.append((_rms(u),_rms(v)))
            a, b = a-u, b-v
        err = a - b
        power += float(np.sum(a*a))
        residual += float(np.sum(err*err))
        worst = max(worst, _db(_rms(err) / max(1e-3, _rms(a))))
    if power < x.size * 1e-12:
        raise ValueError('试听无有效声音')
    ratio = _db(math.sqrt(residual/power))
    if ratio > -40 or worst > -30:
        raise ValueError(f'重导差异过大，整体 {ratio} dB，最差秒 {worst} dB。核查随机相位、冻结和插件召回')
    report = dict(relative_error_db=ratio, worst_second_db=worst)
    if returns is not None:
        if min(mix_power,wet_power,other_power) < x.size*1e-12 or max(wet_power,other_power) >= power:
            raise ValueError('返回无有效声音或比干声更强，请人工核对分轨和路由')
        threshold=max(map(max,wet_blocks))*.01
        deviation=max(abs(_db(a)-_db(b)) for a,b in wet_blocks if max(a,b)>=threshold)
        wet_shift=_db(math.sqrt(other_power/wet_power))
        if deviation>3 or abs(wet_shift)>1:
            raise ValueError('返回的局部或全曲电平变化过大，核对发送与预设')
        report.update(mode='dry_plus_parallel_return',mix_error_db=_db(math.sqrt(mix_error/mix_power)),
                      wet_rms_shift_db=wet_shift,wet_worst_second_db=round(deviation,3))
    return rate, x, y, report


def _edit(row, base, rate, x, y, returns=None):
    sources = {k:base / text(row, k) for k in ('midi', 'edited_midi', 'edited_audio')}
    note = _note_change(sources['midi'], sources['edited_midi'])
    start, end = row['start'], row['end']
    if not all(type(t) in (float, int) and math.isfinite(t) for t in (start, end)) or not (
            0 <= start <= note['time'] < end <= len(y)/rate and end - start <= 60):
        raise ValueError('改音试验窗口需包含目标音符，按原曲绝对秒数截取至多 60 秒')
    a, b = round(start*rate), round(end*rate)
    before, repeat = _float(x[a:b]), _float(y[a:b])
    sr, z = _wave(sources['edited_audio'])
    if sr != rate or z.shape != before.shape:
        raise ValueError('改音重导窗口须与原版片段同格式等长')
    edit = _float(z)
    if returns is not None:
        if _rms(edit-repeat) < .001*max(1e-6,_rms(repeat)):
            raise ValueError('改音后总混没有独立变化，不能只改返回证据')
        sources['edited_return'] = base/text(row,'edited_return')
        wet_rate, wet = _wave(sources['edited_return'])
        if wet_rate != rate or wet.shape != edit.shape:
            raise ValueError('改音时同步录制的返回需与改音选段同格式等长')
        if _rms(_float(wet)) > _rms(edit):
            raise ValueError('改音返回超过总混电平，请复核路由')
        before -= _float(returns[0][a:b])
        repeat -= _float(returns[1][a:b])
        edit -= _float(wet)
    pre = max(0, round((note['time']-.02)*rate) - a)
    noise = max(1e-6, _rms(before - repeat))
    if pre and _rms(edit[:pre] - repeat[:pre]) > noise*4:
        raise ValueError('目标音符前已有变化，复查全局延时和其他声部')
    # A gain jump exactly at the MIDI onset must not be mistaken for a pitch edit.
    onset = max(0, round(note['time']*rate) - a)
    ref, changed = repeat[onset:], edit[onset:]
    if len(ref) < rate * .01:
        raise ValueError('改音后选段不足 10 ms，需复听完整发声')
    gain = float(np.sum(ref * changed)) / max(1e-20, float(np.sum(ref**2)))
    delta = _rms(changed - gain*ref)
    if min(_rms(ref), _rms(changed)) < 1e-6 or delta < max(4*noise, .001*_rms(ref)):
        raise ValueError('改音后未测到超过复测误差的独立变化，检查静音、PRINT 或纯增益差')
    return dict(**note, residual_dbfs=_db(delta), repeat_floor_dbfs=_db(noise),
                files_sha256={k:sha(path) for k,path in sources.items()},
                heard=text(row, 'heard'))


def verify(plan_path, seal, receipt_path):
    if snapshot(plan_path) != seal:
        raise ValueError('工程、选择、试听或候选与导出记录不一致，请用同一可编辑工程重新导出')
    plan, receipt = load(plan_path), load(receipt_path)
    base = receipt_path.parent
    if receipt.get('project_sha256') != seal['project_sha256'] or (
            sha(base / text(receipt,'project')) != seal['project_sha256']):
        raise ValueError('重开工程校验值与试听来源不一致')
    text(receipt, 'host')
    text(receipt, 'reopen_evidence')
    if receipt.get('prints_off') is not True:
        raise ValueError('原版和重导均需关闭 PRINT 和冻结辅助轨')
    muted = receipt.get('muted', [])
    if not isinstance(muted, list) or any(type(i) is not int for i in muted):
        raise ValueError('muted 应列出静音通道 ID')
    for aux in plan.get('aux', []):
        if aux['kind'] != 'recording' and aux['channel_id'] not in muted:
            raise ValueError('未确认辅助轨静音')
    expected, actual = tracks(plan), tracks(receipt)
    if expected.keys() != actual.keys():
        raise ValueError('缺少逐轨验收或声部清单不符')
    preview = plan_path.parent / plan['preview']
    reopened = base / text(receipt,'reopened')
    returns, wet_record = None, None
    if 'linear_returns' in receipt:
        # Only simultaneous, linearly summing sends. Never apply to a limiter,
        # bus compressor, isolated insert bounce or separately rerun reverb.
        item = receipt['linear_returns']
        if item.get('parallel_pre_master') is not True:
            raise ValueError('只支持总线处理前线性相加的同遍全湿返回')
        paths = [base/text(item,k) for k in ('original','reopened')]
        if paths[0].samefile(paths[1]) or any(p.samefile(q) for p in paths for q in (preview,reopened)):
            raise ValueError('每一遍需独立同步录制返回，不能复用同一个文件或总混')
        wet = [_wave(p) for p in paths]
        if any(sr!=_wave(preview)[0] for sr,_ in wet):
            raise ValueError('全湿返回采样率与总混不符')
        returns = [w for _,w in wet]
        wet_record = dict(sha256=[sha(p) for p in paths],heard=text(item,'heard'))
    rate, x, y, repeat = _repeat(preview, reopened, returns)
    if wet_record:
        repeat['returns']=wet_record
    errors, evidence, edits = {}, {}, set()
    for name, row in expected.items():
        item = actual[name]
        try:
            chosen = row['chosen']
            if identity(chosen) != identity(item) or any(
                    text(chosen, k) != text(item, k) for k in ('controls','routing')):
                raise ValueError('重开音源、补丁、控制或混音路由与选择不一致')
            if item.get('editable') is not True or number(item, 'channel_id') in muted or any(
                    number(item, k) != number(row, k) for k in ('channel_id','insert')):
                raise ValueError('实际轨道静音、不可编辑或通道 ID / 插入轨不符')
            proof = _edit(item, base, rate, x, y, returns)
            signature = proof['files_sha256']['edited_audio']
            if signature in edits:
                raise ValueError('多轨共用同一改音导出，请逐轨单改和复原')
            edits.add(signature)
            evidence[name] = proof
        except (OSError, KeyError, ValueError) as err:
            errors[name] = str(err)
    return dict(result='needs_review' if errors else 'evidence_consistent', project_sha256=seal['project_sha256'],
                preview_sha256=seal['preview_sha256'], reopened_sha256=sha(base / receipt['reopened']),
                receipt_sha256=sha(receipt_path), repeat=repeat, tracks=evidence, errors=errors,
                scope='只验证已提交文件和记录的一致性。哈希不能证明导出来源或签名人。宿主重开、静音、补丁、'
                      '演奏控制、路由及改音听感须真实见证。静态 FLP 不能确认每个音符或实例已发声。')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    for command in ('recommend','inspect','seal','verify'):
        sub = commands.add_parser(command)
        sub.add_argument('path', type=Path)
        if command == 'recommend':
            sub.add_argument('--limit', type=int, default=3)
        if command == 'seal':
            sub.add_argument('--out', type=Path, required=True)
        if command == 'verify':
            sub.add_argument('seal', type=Path)
            sub.add_argument('receipt', type=Path)
    args = parser.parse_args()
    if args.action == 'recommend':
        result = recommend(load(args.path), args.limit)
    elif args.action == 'inspect':
        result = inspect(args.path)
    elif args.action == 'seal':
        result = snapshot(args.path)
        with args.out.open('x', encoding='utf-8') as f:
            json.dump(result, f, indent=2, ensure_ascii=False, allow_nan=False)
    else:
        result = verify(args.path, load(args.seal), args.receipt)
    bank.emit(result)
    if result.get('errors'):
        sys.exit(2)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError, struct.error, EOFError) as err:
        bank.emit(dict(result='unverified', error=str(err)))
        sys.exit(1)
