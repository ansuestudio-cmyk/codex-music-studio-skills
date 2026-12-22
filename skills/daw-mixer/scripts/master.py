"""Master one complete host mix with local VST3s. Never sums stems or writes a DAW project."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
from scipy.io import wavfile

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
import finish


def validate(plan):
    finish.fields(plan, 'master ceiling_dbtp preview_start_s preview_seconds source_sha256')
    chain = plan.get('master')
    if not isinstance(chain, list) or not chain:
        raise ValueError('请指定实际母带链，最后使用一个 max 或 limit')
    for item in chain[:-1]:
        finish.validate_fx(item, finish.INSERTS)
    finish.validate_fx(chain[-1], finish.LIMITERS)
    finish.number(plan.get('ceiling_dbtp', -1), -12, 0)
    finish.number(plan.get('preview_start_s', 0), 0, 86400)
    finish.number(plan.get('preview_seconds', 20), .4, 60)


def render(mix_path, plan_path, out):
    plan = json.loads(plan_path.read_bytes())
    validate(plan)
    mix_path = mix_path.resolve(strict=True)
    if mix_path.suffix.casefold() != '.wav':
        raise ValueError('请使用宿主导出的全长 WAV 混音')
    stamp = finish.digest(mix_path)
    if plan.get('source_sha256', stamp) != stamp:
        raise ValueError('宿主混音与方案绑定的文件不一致，请核实来源')
    sr, mix = finish.source(mix_path)
    start = round(plan.get('preview_start_s', 0)*sr)
    frames = round(plan.get('preview_seconds', 20)*sr)
    if len(mix)-start < .4*sr:
        raise ValueError('试听范围不足 400 ms，请检查起点或整曲长度')
    out.mkdir(parents=True, exist_ok=False)
    (out/'states').mkdir()
    plan['source_sha256'] = stamp
    finish.save(out/'recipe.json', plan)
    source = finish.measure(mix_path, mix)
    source['file'] = str(mix_path)
    if source['sha256'] != stamp:
        raise ValueError('读取期间宿主混音发生变化，请重试')
    effects, warnings = [], []
    master = mix
    for item in plan['master']:
        master = finish.apply_effect(item, master, sr, 'master', out, effects)
    target = out/'master.wav'
    ceiling = plan.get('ceiling_dbtp', -1)
    trim = 0.
    wavfile.write(target, sr, master)
    final = finish.measure(target, master)
    if final['true_peak_dbtp'] is not None and final['true_peak_dbtp'] > ceiling:
        trim = ceiling-final['true_peak_dbtp']-.1
        master = master * 10**(trim/20)
        wavfile.write(target, sr, master)
        final = finish.measure(target, master)
    for rec in (source, final):
        if rec['lufs_i'] is None or rec['true_peak_dbtp'] is None:
            warnings.append(rec['file']+' 缺少可核实响度或真峰值')
    if final['true_peak_dbtp'] is not None and final['true_peak_dbtp'] > ceiling:
        warnings.append('母带真峰值超出本次上限')
    if source['true_peak_dbtp'] is not None and source['true_peak_dbtp'] >= 0:
        warnings.append('宿主混音已达到满幅，先检查过载')
    try:
        delta = finish.evidence(mix, master, sr)
    except ValueError as exc:
        delta = finish.change(mix, master)
        warnings.append(str(exc))
    review = finish.master_check(mix, master, sr)
    if (stereo := review.get('stereo')):
        warnings.append(f"母带 {stereo['start_s']:g} 秒附近{stereo['issue']}，请复核立体声路由")
    elif review['review']:
        warnings.append('配平后未确认动态或音色变化，请复核是否只拉响及是否值得保留')
    if 'preview_start_s' not in plan:
        center = round(sr*stereo['start_s']) if stereo else (round(sr*review['listen_s']) or int(np.argmax(abs(mix)))//2)
        start = max(0, min(center-frames//2, len(mix)-frames))
    stop = min(start+frames, len(mix))
    comparison = finish.audition_move(out, 'matched', sr, start, mix[start:stop], master[start:stop], 'master')
    warnings.extend(comparison['issues'])
    if len(effects) != len(plan['master']):
        warnings.append('母带处理器记录不完整')
    for item in effects:
        state = out/item['state']
        if not state.stat().st_size or finish.digest(state) != item['sha256']:
            warnings.append(f'{state.name} 状态为空或发生变化，需重存')
    if finish.digest(mix_path) != stamp:
        raise ValueError('渲染期间宿主混音发生变化，不能用于交付')
    report = dict(result='master_only', sample_rate=sr, source_frames=len(mix),
                  stages=dict(mix=source, master=final), effects=effects,
                  changes=dict(master=delta), master_review=review, master_trim_db=trim,
                  comparison=comparison, matched=comparison.get('matched'), ceiling_dbtp=ceiling,
                  passed=not warnings, warnings=warnings,
                  scope='仅处理输入的整曲混音。未检查分轨、宿主导出来源、实际走带或听感。')
    finish.save(out/'report.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mix', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.out.exists():
        raise ValueError('请使用新目录，禁止覆盖原件')
    if args.worker:
        report = render(args.mix, args.plan, args.out)
        finish.emit(dict(report=str(args.out/'report.json'), result=report['result'], stages=report['stages'],
                         comparison=report['comparison'], passed=report['passed'], warnings=report['warnings']))
        return 0 if report['passed'] else 2
    child = subprocess.run([sys.executable, '-IB', '-X', 'utf8', str(HERE), '--worker', *sys.argv[1:]],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=3600,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if child.returncode not in (0, 2):
        raise ValueError((child.stdout+child.stderr).decode('utf8', 'replace')[-800:]
                         or f'独立母带进程退出 {child.returncode}')
    sys.stdout.buffer.write(child.stdout)
    return child.returncode


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        finish.emit(dict(error=str(exc)))
        sys.exit(1)
