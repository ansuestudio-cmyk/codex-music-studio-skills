"""Read-only DAW process monitor plus a separate evidence check. Never starts playback or certifies a DAW from CPU alone."""
from pathlib import Path
import argparse,os,sys,time,math,json
sys.path.insert(0,str(Path(__file__).resolve().parent))
from prefs import emit
CHECKS=['open','full_play','dense_section','seek','loop','stop_resume','end_tail','reopen']
def monitor(pid,seconds):
    import psutil
    if not 1<=seconds<=3600:raise ValueError('seconds 1..3600')
    proc=psutil.Process(pid);proc.cpu_percent(None);psutil.cpu_percent(None,percpu=True)
    report={'pid':pid,'process':proc.name(),'logical_cores':psutil.cpu_count(),'started':time.strftime('%Y-%m-%d %H:%M:%S'),'samples':[]}
    start=time.monotonic()
    while time.monotonic()-start<seconds:
        time.sleep(.5)
        if not proc.is_running():
            report['interrupted']=True;break
        cpu=proc.cpu_percent(None)
        cores=psutil.cpu_percent(None,percpu=True)
        status=None
        if os.name=='nt':
            import win32gui,win32process,ctypes
            handles=[]
            def check(h,_):
                if win32process.GetWindowThreadProcessId(h)[1]==pid and win32gui.IsWindowVisible(h):
                    handles.append(bool(ctypes.windll.user32.IsHungAppWindow(h)))
                return True
            win32gui.EnumWindows(check,None)
            if handles:status=any(handles)
        report['samples'].append(dict(sec=round(time.monotonic()-start,2),process_core_pct=cpu,
                                       busiest_system_core_pct=max(cores),rss_mb=round(proc.memory_info().rss/1048576),hung_window=status))
    report['note']='100% 进程 CPU 约为一颗逻辑核心。繁忙核心含其他程序。窗口无响应只是疑点，不能代替宿主欠载计数、播放位置和实际监听。'
    return report
def template():
    return dict(host='',project_version='',sample_rate=None,buffer_samples=None,observed_dropouts=None,hangs=None,overload=None,
                checks={k:dict(status='untested',evidence='') for k in CHECKS})
def verify(d):
    if not isinstance(d,dict):raise ValueError('记录需为 JSON 对象')
    missing=[];failed=[]
    for k in ('host','project_version'):
        if not isinstance(d.get(k),str) or not d[k].strip():missing.append(k)
    for k in ('sample_rate','buffer_samples'):
        if type(d.get(k))!=int or d[k]<=0:missing.append(k)
    for k in ('observed_dropouts','hangs','overload'):
        if type(d.get(k))!=int or d[k]<0:missing.append(k)
        elif d[k]:failed.append(k)
    checks=d.get('checks')
    for k in CHECKS:
        row=checks.get(k) if isinstance(checks,dict) else None
        if not isinstance(row,dict):
            missing.append(k)
            continue
        if row.get('status')=='fail':failed.append(k)
        elif row.get('status')!='pass' or not isinstance(row.get('evidence'),str) or not row['evidence'].strip():missing.append(k)
    return dict(result='issues' if failed else 'unverified' if missing else 'record_complete',
                failed=failed,missing=missing,notice='只检查证据记录是否完整，不能证明记录真实，也不等于自动走带。')
def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='cmd',required=True)
    c=sub.add_parser('monitor');c.add_argument('pid',type=int);c.add_argument('--seconds',type=int,default=20)
    sub.add_parser('template');c=sub.add_parser('verify');c.add_argument('record',type=Path)
    a=p.parse_args()
    if a.cmd=='monitor':emit(monitor(a.pid,a.seconds))
    elif a.cmd=='template':emit(template())
    else:
        r=verify(json.loads(a.record.read_text(encoding='utf-8-sig')));emit(r)
        if r['result']!='record_complete':sys.exit(2)
if __name__=='__main__':
    try:main()
    except (OSError,ValueError,ImportError) as err:emit({'error':str(err)});sys.exit(1)
