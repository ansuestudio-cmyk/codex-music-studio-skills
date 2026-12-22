"""Check a proposed DAW routing plan before mapping its actions to a host. Does not write projects."""
import argparse,json,sys,math
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-arrange/scripts'))
from prefs import emit
def valid(s):return isinstance(s,str) and bool(s.strip())
def check(p):
    if not isinstance(p,dict) or set(p)-{'tracks','sends','sidechains','automation'}:raise ValueError('仅允许 tracks/sends/sidechains/automation')
    errors=[];warnings=[];rows=p['tracks'];names={};edges={};wet=set();fed=set()
    for row in rows:
        n=row['name']
        if not valid(n) or n in names or n=='Master' or set(row)-{'name','kind','out','plugins','wet'}:raise ValueError('每轨需唯一名称，不重复声明 Master')
        if not isinstance(row['plugins'],list) or not all(valid(q) for q in row['plugins']):raise ValueError('plugins 要列出插件名')
        names[n]=row;edges[n]=[row['out']]
        if row['kind'] not in ['track','bus','return']:errors.append('轨道类型不明 '+n)
        if row['kind']=='return':
            wet.add(n)
            if type(row.get('wet')) not in (int,float) or row['wet']!=1 or not row['plugins']:errors.append('返回轨必须有插件，100% 湿声 '+n)
    if not names:errors.append('无轨道')
    for n,row in names.items():
        t=row['out']
        if t!='Master' and (t not in names or names[t]['kind']!='bus'):errors.append(n+' 缺少独立干声或有效分组输出')
    sends=set()
    for s in p.get('sends',[]):
        a,b=s['from'],s['to']
        if set(s)!={'from','to','db'} or a not in names or b not in wet or type(s['db']) not in (float,int) or not math.isfinite(s['db']):
            errors.append('无效发送或目标不是独立返回轨 '+str(s));continue
        if (a,b) in sends:errors.append('重复发送 '+a+' → '+b)
        sends.add((a,b));edges[a].append(b);fed.add(b)
    # Follow audible main outputs only. Detector inputs carry no audible signal.
    for source,ret in sorted(sends):
        seen={source};bus=names[source]['out']
        while bus in names and bus not in seen:
            if (bus,ret) in sends:
                warnings.append(f'{source} → {ret} 和 {source} 经分组 {bus} → {ret} 同时存在，确认叠加是有意的')
            seen.add(bus);bus=names[bus]['out']
    for n in wet-fed:errors.append('无发送源 '+n)
    detectors=set()
    for sc in p.get('sidechains',[]):
        a,b=sc['from'],sc['to']
        if set(sc)!={'from','to','plugin','detector_only'} or sc.get('detector_only') is not True or a not in names or b not in names or names[b]['plugins'].count(sc['plugin'])!=1:
            errors.append('侧链须指向目标轨唯一插件实例的检测输入 '+str(sc));continue
        target=(a,b,sc['plugin'])
        if target in detectors:errors.append('重复侧链 '+str(sc))
        detectors.add(target)
        edges[a].append(b)
    done=set()
    def visit(n,stack):
        if n in stack:errors.append('路由存在回路 '+n);return
        if n in done:return
        for nxt in edges.get(n,[]):visit(nxt,stack|{n})
        done.add(n)
    for n in names:visit(n,set())
    for a in p.get('automation',[]):
        if set(a)!={'kind','track','plugin','parameter'} or a.get('kind')!='plugin_parameter' or names.get(a.get('track'),{}).get('plugins',[]).count(a.get('plugin'))!=1 or not valid(a.get('parameter')):
            errors.append('保留推子，只接受可唯一定位的插件实例内部参数 '+str(a))
    return dict(ok=not errors,errors=errors,warnings=warnings,scope='检查路由方案。需在宿主确认侧链、插件参数、返回和实际自动化。')
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('plan')
    try:r=check(json.loads(Path(p.parse_args().plan).read_text(encoding='utf-8-sig')))
    except (ValueError,OSError,TypeError,KeyError,AttributeError) as e:r=dict(ok=False,errors=[str(e)])
    emit(r);sys.exit(0 if r['ok'] else 2)
