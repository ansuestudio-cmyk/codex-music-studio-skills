"""Local VST inventory, category evidence and optional bounded aggregate project history. Does not load plugins."""
from pathlib import Path
import argparse,os,sys,collections,re,json,time,struct
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-arrange/scripts'))
from prefs import CACHE,HOME,atomic,emit,view,key,FOCUS
FL=Path.home()/'Documents/Image-Line/FL Studio'
DB=FL/'Presets/Plugin database'
PF=Path(os.environ.get('ProgramFiles','C:/Program Files'))
DEFAULT=[PF/'Common Files/VST3',PF/'Common Files/VST2',PF/'VstPlugins',PF/'Steinberg/VstPlugins',Path('D:/VST'),
         Path(os.environ.get('LOCALAPPDATA',Path.home()))/'Programs/Common/VST3',Path('C:/Program Files (x86)/VstPlugins')]
CACHEFILE=CACHE/'vst-scan.json'
def norm(path):
    full=os.path.normcase(os.path.normpath(str(path)))
    nested=full.find('.vst3'+os.sep+'contents'+os.sep)
    return full[:nested+5] if nested>=0 else full
def meta():
    mapping=collections.defaultdict(list);cats=collections.defaultdict(set)
    for role in ('Generators','Effects'):
        for p in (DB/role).rglob('*.fst'):
            cats[key(p.stem)].add(p.parent.name)
        for p in (DB/'Installed'/role).rglob('*.nfo'):
            try:raw=p.read_bytes()
            except OSError:continue
            try:s=raw.decode('utf-8-sig')
            except UnicodeError:s=raw.decode('gb18030','replace')
            data=dict(l.split('=',1) for l in s.splitlines() if '=' in l)
            for k,filepath in data.items():
                if not k.startswith('ps_file_filename_') or not filepath.lower().endswith(('.dll','.vst3')):continue
                item=lambda tag:data.get('ps_file_'+tag+'_'+k.rsplit('_',1)[-1],'')
                name=item('name') or data.get('ps_name') or p.stem
                if '%' in filepath:filepath=os.path.expandvars(filepath)
                row=(name,'instrument' if role=='Generators' else 'effect',item('vendorname'),item('category'),item('bitsize'))
                if row not in mapping[norm(filepath)]:mapping[norm(filepath)].append(row)
    return mapping,cats
def paths(roots):
    for base in roots:
        if not base.is_dir():continue
        for folder,subs,files in os.walk(base):
            for f in subs+files:
                if (f.lower().endswith('.vst3') or (base.name.lower()!='vst3' and f.lower().endswith('.dll'))) and not re.match(r'ptq\d+[apvw]\.dll$',f,re.I):
                    yield Path(folder)/f
            subs[:]=[f for f in subs if not f.lower().endswith('.vst3') and not (hasattr(os.path,'isjunction') and os.path.isjunction(os.path.join(folder,f)))]
def usage(extras,recent):
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-mixer/scripts'))
    from inspect_flp import read
    counts=collections.Counter();seen=set();fail=dup=empty=warnings=0
    items=[Path(x) for x in extras]
    if recent:
        files=sorted((FL/'Projects/Backup').glob('*.flp'),key=lambda p:(p.stat().st_mtime_ns,p.name),reverse=True)
        items.extend(files[:recent])
    for f in items:
        try:
            if f.stat().st_size>120*1024*1024:raise ValueError('size')
            if f.suffix.lower()=='.flp':
                r=read(f)
                if r.get('warnings'):warnings+=1
                names={c['instrument'] for c in r['channels'] if c['instrument'] not in ('Sampler','Automation','Audio Clip','?')}
                names|={x['effect'] for x in r['effects']}
            elif f.suffix.lower()=='.rpp':
                names={re.split(r' \(',n)[0] for n in re.findall(r'<VST\s+"VST(?:3)?i?:\s*([^"]+)',f.read_text(encoding='utf-8-sig',errors='replace'))}
            else:raise ValueError('unsupported')
            fn=re.split(r'\s*\((?:autosaved |overwritten )',f.stem,flags=re.I)[0].casefold()
            tags={key(n) for n in names}-{'','fruitywrapper'}
            if not tags:empty+=1;continue
            identity=(fn,tuple(sorted(tags)))
            if identity in seen:dup+=1;continue
            seen.add(identity)
            counts.update(sorted(tags))
        except (OSError,ValueError,IndexError,struct.error):fail+=1
    return dict(files=len(items),sets=len(seen),skipped=fail,no_identified_names=empty,flp_warnings=warnings,
                collapsed=dup,counts=dict(counts),note='按工程基本名及识别出的规范化插件名集合去重。同名不同版、模板或自动保存可能影响计数。没有可统计集合时次数留空。')
def usage_hint(name,uses):
    """Only a name-based lead, even if a documentation link was recorded."""
    for row in uses:
        match=re.search(row[0],name,re.I)
        if not match:continue
        # Allow a version after the product, but not "Prismatic" for Prism or "40" for version 4.
        suffix=name[match.end():match.end()+1]
        if match[0][-1].isalnum() and suffix.isalpha():continue
        if match[0][-1].isdigit() and suffix.isdigit():continue
        return dict(use=row[1],source=row[2] if len(row)>2 else '',use_basis='name_rule')
    return dict(use='按宿主分类初筛，选用前查产品文档',source='',use_basis='unmatched')
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--extra',action='append',default=[],type=Path,help='additional plugin folder')
    p.add_argument('--project',action='append',default=[],help='specific FLP or RPP, read only')
    p.add_argument('--recent',type=int,default=0,choices=range(0,31),metavar='0..30')
    p.add_argument('--match',default='');p.add_argument('--all',action='store_true')
    p.add_argument('--focus',choices=['all',*FOCUS],default='arrange')
    p.add_argument('--style')
    a=p.parse_args()
    cfg=HOME/'vst-roots.json'
    extra=json.loads(cfg.read_text(encoding='utf-8-sig')) if cfg.exists() else []
    if not isinstance(extra,list) or not all(isinstance(x,str) and x.strip() for x in extra):
        raise ValueError('vst-roots.json 需要由非空目录字符串组成的数组')
    roots=DEFAULT+list(map(Path,extra))+a.extra
    found={norm(x):x for x in paths(roots)}
    info,cats=meta()
    for path in info:
        if not re.match(r'ptq\d+[apvw]$',Path(path).stem,re.I) and path not in found and re.match(r'^[a-zA-Z]:[\\/]',path) and Path(path).exists():found[path]=Path(path)
    trace=usage(a.project,a.recent)
    uses=json.loads(Path(__file__).with_name('uses.json').read_bytes())
    results=[]
    for path,x in sorted(found.items()):
        fmt='VST3' if x.suffix.lower()=='.vst3' else 'DLL'
        for name,kind,vendor,category,bits in info.get(path) or [(x.stem,'unknown','','','')]:
            tag=key(name)
            if category=='Ⱦɫ':category='染色'
            results.append(dict(name=name,**usage_hint(name,uses),format=fmt,role=kind,vendor=vendor,category=category,bits=bits,
                     folders=sorted(cats.get(tag,set())),fl_index=bool(info.get(path)),project_sets=trace['counts'].get(tag,0) if trace['sets'] else None,
                     path=str(x)))
    counts=collections.Counter(v['role'] for v in results)
    headers=dict(scanned=time.strftime('%Y-%m-%d %H:%M:%S'),roots=[str(r) for r in roots if r.is_dir()],
                 unique_vst3=sum(x.suffix.lower()=='.vst3' for x in found.values()),dll_candidates=sum(x.suffix.lower()=='.dll' for x in found.values()),
                 entries=dict(counts),usage={k:v for k,v in trace.items() if k!='counts'},index=str(CACHEFILE))
    atomic(CACHEFILE,json.dumps({**headers,'plugins':results},indent=1,ensure_ascii=False).encode())
    terms=[key(x) for x in a.match.split(',') if key(x)]
    hits=[r for r in results if a.all or any(t in key(' '.join([r['name'],r['vendor'],r['category'],r['use'],*r['folders']])) for t in terms)]
    evidence={r['name']:r['project_sets'] for r in results if r['project_sets']}
    focus='all' if a.all else a.focus
    emit({**headers,'rules':view(a.style,focus)['rules'],'focus':focus,'seen':evidence,'plugins':hits,'scope':'按任务筛选偏好，--focus all 查看全表。文件和 FL 记录供盘点，use 由名称规则推测，source 仅供查证。核对厂商、版本和类型，实际加载并试听。'})
if __name__=='__main__':
    try:main()
    except (OSError,ValueError,TypeError) as e:emit({'error':str(e)});sys.exit(1)
