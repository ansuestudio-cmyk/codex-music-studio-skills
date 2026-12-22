"""Durable, user-directed DAW production preferences. No DAW state changes."""
from __future__ import annotations
import argparse, hashlib, json, os, sys, tempfile, time, unicodedata
from pathlib import Path
from contextlib import contextmanager

HOME = Path(os.environ.get("FL_ARRANGE_HOME") or Path(os.environ.get("APPDATA",Path.home()))/"FLStudioArrange")
DATA = HOME/"preferences.json"
CACHE = HOME if os.environ.get("FL_ARRANGE_HOME") else Path(os.environ.get("LOCALAPPDATA",HOME))/"FLStudioArrange"
def key(s):
    return ''.join(c for c in unicodedata.normalize('NFKC',s).casefold() if c.isalnum())
def emit(data):
    sys.stdout.reconfigure(encoding='utf-8')
    print(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False))
def dump(obj):
    return (json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
def atomic(path,raw):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as t:
        t.write(raw)
        t.flush()
        os.fsync(t.fileno())
    try: os.replace(t.name,path)
    finally: Path(t.name).unlink(missing_ok=True)
def read():
    raw=DATA.read_bytes() if DATA.exists() else dump({'version':1,'rules':[]})
    obj=json.loads(raw.decode('utf-8-sig'))
    if obj.get('version')!=1 or not isinstance(obj.get('rules'),list): raise ValueError('偏好文件格式不符，已保留原文件')
    ids=set()
    for r in obj['rules']:
        if not all(isinstance(r.get(k),str) and r[k].strip() for k in ('id','style','text')) or r['id'] in ids:
            raise ValueError('规则不完整或编号重复，未覆盖原文件')
        ids.add(r['id'])
    return raw,obj
def rev(raw):return hashlib.sha256(raw).hexdigest()[:16]
# Only filter known built-in topics. User-added rules stay visible until assigned.
FOCUS = {
    'arrange': 'genre groove orchestration electronic symphonic_template template_review fl_pattern_layout discovery',
    'write': 'genre groove chorus orchestration electronic symphonic_template template_review fl_pattern_layout musical_judgment',
    'transcribe': 'source infer groove quality analysis review fl_pattern_layout',
    'tone': 'source analysis quality review repair cc_manual',
    'piano': 'source quality review repair piano cc_manual pedal',
    'strings': 'source quality review repair strings articulation expression orchestration cc_manual',
    'guitar': 'source quality review repair guitar cc_manual',
    'synth': 'source analysis quality review repair synth electronic',
    'drum': 'source analysis quality review repair groove',
    'bass': 'source analysis quality review repair groove synth',
    'mix': 'mix faders duck reverb analysis fl_pattern_layout',
    'deliver': 'transport delivery repair fl_pattern_layout faders',
}
TOPICS = set(' '.join(FOCUS.values()).split())


def focused(rules, focus):
    if focus and focus!='all':
        wanted=set(FOCUS[focus].split())
        return [r for r in rules if r['id'] in wanted or r['id'] not in TOPICS]
    return rules


def view(style=None, focus=None):
    raw,obj=read()
    rules=obj['rules']
    selected=[r for r in rules if not style or r['style']=='*' or key(style)==key(r['style'])]
    return dict(file=str(DATA),revision=rev(raw),styles=sorted({r['style'] for r in rules if r['style']!='*'}),
                rules=focused(selected, focus))
@contextmanager
def locked():
    HOME.mkdir(parents=True,exist_ok=True)
    with (HOME/'profile.lock').open('a+b') as lock:
        if not lock.tell():lock.write(b' '); lock.flush()
        lock.seek(0)
        if sys.platform=='win32':
            import msvcrt
            msvcrt.locking(lock.fileno(),msvcrt.LK_LOCK,1)
        else:
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX)
        yield
def edit(a):
    with locked():
        raw,obj=read()
        old=next((r for r in obj['rules'] if r['id']==a.id),None)
        if a.revision!=rev(raw): raise ValueError('偏好已被修改，先重新读取并合并')
        if a.cmd=='forget':
            if not old:raise ValueError('没有这个编号')
            obj['rules'].remove(old)
        else:
            if not key(a.id) or not a.text.strip():raise ValueError('请提供编号与内容')
            item=dict(id=a.id,style=(a.style or (old or {}).get('style','*')).strip(),text=a.text.strip())
            if not item['style']:raise ValueError('风格不能为空')
            if old: old.update(item)
            else: obj['rules'].append(item)
        if DATA.is_file() and dump(obj)!=raw:
            atomic(HOME/'history'/f'{time.time_ns()}-{rev(raw)}.json',raw)
        atomic(DATA,dump(obj))
        return view()
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='cmd',required=True)
    show=sub.add_parser('show')
    show.add_argument('--style')
    show.add_argument('--focus', choices=['all', *FOCUS], default='all')
    for k in ('set','forget'):
        p=sub.add_parser(k)
        p.add_argument('id')
        if k=='set':
            p.add_argument('text')
            p.add_argument('--style')
        p.add_argument('--revision',required=True,help='show 返回的 revision')
    a=parser.parse_args()
    emit(view(a.style,a.focus) if a.cmd=='show' else edit(a))
if __name__=='__main__':
    try: main()
    except (OSError, ValueError, TypeError, KeyError) as ex: emit({'error':str(ex)});sys.exit(1)
