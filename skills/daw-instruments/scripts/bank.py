"""Search local music folders. Every hit is a file candidate, never proof of load or quality."""
from __future__ import annotations
import sys,os,re,json,argparse,hashlib,collections,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-arrange/scripts'))
from prefs import CACHE, HOME, atomic, key, view, emit, focused
DOC=Path.home()/'Documents'
INDEX=CACHE/'instruments-v1.json'
TAG_VERSION=2
VST=Path(os.getenv('CommonProgramFiles','C:/Program Files/Common Files'))/'VST3'
PTQ=Path('D:/VST/Pianoteq 9/Pianoteq 9.exe')
HOSTS={'pianoteq':VST/'Pianoteq 9/Pianoteq 9.vst3','kontakt':VST/'Native Instruments/Kontakt 8.vst3',
       'vsl':VST/'VSL/Vienna Synchron Player.vst3','nexus':VST/'Nexus.vst3',
       'serum':VST/'Serum2.vst3/Contents/x86_64-win/Serum2.vst3'}
ROOTS={'nexus':Path('G:/Nexus Content/Presets'),'serum':DOC/'Xfer/Serum 2 Presets/Presets',
       'kontakt':Path('E:/Studio/Kontakt'),'vsl':Path('E:/Studio/VSL/VSL'),
       'pianoteq':VST.parent/'Modartt/Pianoteq 9/nks','state':HOME/'Presets',
       'fl':DOC/'Image-Line/FL Studio/Presets/Plugin database/Installed/Generators/VST3'}
EXT={'nexus':{'.fxp'},'serum':{'.serumpreset','.fxp'},'pianoteq':{'.nksf'},
     'kontakt':{'.nki','.nksn'},'vsl':{'.syvolume'},'fl':{'.fst'},'state':{'.vstpreset'}}
ROLE={'ba':'bass','bs':'bass','ld':'lead','pl':'pluck','pd':'pad','ar':'arp','sq':'seq','sy':'synth',
      'dr':'drum','dk':'drumkit','fx':'fx','tg':'gate','st':'strings','vo':'vocal','pn':'piano','gt':'guitar',
      'br':'brass','bl':'bell','ch':'chord','dl':'drumloop','ww':'woodwind','ky':'keys','bass':'bass','vox':'vocal',
      'sfx':'fx','string':'strings','主音':'lead','主奏':'lead','铺底':'pad','琶音':'arp','拨弦':'pluck',
      '低音':'bass','贝斯':'bass','钢琴':'piano','电吉他':'electric','木吉他':'acoustic','弦乐':'strings',
      '小提琴':'violin','中提琴':'viola','大提琴':'cello','合奏':'ensemble','独奏':'solo','人声':'vocal',
      'leads':'lead','pads':'pad','plucks':'pluck','basses':'bass','drums':'drum','鼓':'drum'}
ROLE_NAMES=set(ROLE.values())
NON_BASS=r'\b(?:(?:contra|double) ?)?bass\s+(drum|clarinet|flute|trombone|sax|trumpet)'
def prefs_paths():
    p=HOME/'roots.json'
    overrides=json.loads(p.read_text(encoding='utf-8-sig')) if p.exists() else {}
    if not isinstance(overrides,dict) or not all(isinstance(v,str) and v.strip() for v in overrides.values()):
        raise ValueError('roots.json 需要音源名称与非空目录的映射')
    if set(overrides)-set(ROOTS): raise ValueError('roots.json contains unknown roots')
    return {**ROOTS,**{k:Path(v) for k,v in overrides.items()}}
def serum_tags(p):
    try:
        with p.open('rb') as f:
            if f.read(9)!=b'XferJson\0':return ''
            n=int.from_bytes(f.read(8),'little')
            if n>65536:return ''
            h=json.loads(f.read(n))
            return ' '.join(str(t) for t in h.get('tags',[]))[:160]
    except (ValueError,OSError,AttributeError,TypeError):return ''
def classify(host,bank,name):
    tags=set()
    s=re.sub(r'[_./-]+',' ',(bank+' '+name).casefold())
    if host in ('serum','nexus'):
        tags.add('synth')
        labels=[re.split(r'[ _-]',name.casefold())[0]]
        if host=='serum':labels.append(bank.split('/')[-1].casefold())
        tags.update(ROLE.get(label,label) for label in labels if label in ROLE or label in ROLE_NAMES)
        if other:=re.search(NON_BASS,s):
            tags.discard('bass')
            if other[1]=='drum':tags.add('drum')
        if tags.intersection({'drumkit','drumloop'}):tags.add('drum')
    elif host=='pianoteq':
        if re.search(r'steinway|blüthner|boesendorfer|bösendorfer|bechstein|petrof|k2 |grotrian|shigeru|steingraeber|grand|u4 |upright|\bpianos?\b|antares|yamaha',s):tags.add('piano')
        if 'guitar' in s:tags.add('guitar')
    else:
        if re.search(r'claire|\bpianos?\b|avant modern keys|pianoteq',s): tags.add('piano')
        if re.search('picked acoustic|electric mint|guitar|shreddage',s) and not re.search('shreddage 3 (precision|abyss)',s):
            tags.add('guitar')
            if re.search('picked acoustic|acoustic guitar',s):tags.add('acoustic')
            if re.search('electric mint|shreddage|electric guitar',s):tags.add('electric')
        bass_context=re.sub(NON_BASS,r'\1',s)
        lower_strings=re.search(r'\b(?:double ?bass|contra ?bass)(?:es)?\b',bass_context)
        if lower_strings or re.search(r'\b(?:violins?|violas?|(?:violon)?cell(?:os?|i)|strings|css)\b|tina guo|guarneri|amati|stradivari|duality|appassionata|string (?:ensemble|quartet|section)',s):
            tags.add('strings')
            # An instrument name by itself says nothing about player count.
            if re.search(r'\bsolo\b',s):tags.add('solo')
            elif re.search(r'duality|cinematic studio strings|appassionata|\b(?:ensemble|quartet|section|violins|violas|cellos|celli|basses)\b',s):tags.add('ensemble')
            if re.search('cello|celli|tina guo',s): tags.add('cello')
            if re.search('violin|guarneri',s) and 'violoncello' not in s:tags.add('violin')
            if re.search('viola|amati',s):tags.add('viola')
            if lower_strings or 'basses' in s:tags.add('bass')
        if re.search(r'\bbass(?:es)?\b|shreddage 3 (precision|abyss)',bass_context):tags.add('bass')
        if re.search(r'drummer|\bdrums?\b|cineperc',s):tags.add('drum')
    return sorted(tags)
def scan():
    rows=[]
    errors=[]
    roots=prefs_paths()
    for source,base in roots.items():
        if not base.is_dir():
            if source!='state':errors.append(str(base))
            continue
        for d,folders,files in os.walk(base,onerror=lambda err:errors.append(str(err))):
            folders[:]=sorted(f for f in folders if not f.startswith('.') and f.casefold() not in {'samples','resources','documentation','userdata','kontakt 8'} and not (hasattr(os.path,'isjunction') and os.path.isjunction(os.path.join(d,f))))
            for fn in sorted(files):
                stem,ext=os.path.splitext(fn)
                ext=ext.casefold()
                if ext not in EXT[source]: continue
                if source=='vsl' and not stem.lower().endswith('_patches'):continue
                p=Path(d)/fn
                rel=p.relative_to(base)
                host=source
                bank=rel.parent.as_posix()
                if source=='vsl':bank=rel.parts[0]
                if source=='state':
                    host=rel.parts[0].lower()
                    if host not in HOSTS:continue
                    bank='/'.join(rel.parts[1:-1])
                if host=='kontakt' and stem.casefold()=='kontakt_def': continue
                preview=''
                if host=='nexus' and source!='state':preview=str(base.parent/'NKS'/rel.parent/'.previews'/(stem+'.nksf.ogg'))
                if source in ('kontakt','pianoteq'):preview=str(p.parent/'.previews'/(fn+'.ogg'))
                tags=classify(host,bank,stem)
                desc=serum_tags(p) if ext=='.serumpreset' else ''
                id_=hashlib.sha256(str(p).casefold().encode()).hexdigest()[:12]
                rows.append([id_,host,bank,stem,ext[1:],tags,str(p),preview,desc])
    if not rows:raise ValueError('未找到音源，保留旧索引，请检查 roots.json')
    meta=dict(scanned=time.strftime('%Y-%m-%d %H:%M:%S'),tag_version=TAG_VERSION,roots={k:str(v) for k,v in roots.items()},unreadable=errors[:12],
              counts=dict(collections.Counter(f'{r[1]} / {r[4]}' for r in rows)),nexus_banks=len({r[2] for r in rows if r[1]=='nexus'}))
    atomic(INDEX,json.dumps([meta,rows],ensure_ascii=False,separators=(',',':')).encode())
    return meta
def load():
    if not INDEX.exists():scan()
    meta,rows=json.loads(INDEX.read_bytes())
    if meta.get('tag_version')!=TAG_VERSION:
        for row in rows:row[5]=classify(*row[1:4])
        meta['retagged_in_memory']=True
    meta['roots_changed']=meta['roots']!={k:str(v) for k,v in prefs_paths().items()}
    return meta,rows
def detail(row):
    i,h,b,n,k,t,p,pre,desc=row
    r=dict(id=i,host=h,bank=b,name=n,format=k,tags=t,path=p,present=Path(p).is_file())
    if pre and Path(pre).is_file():r['preview']=pre
    if desc:r['timbre']=desc
    if h in HOSTS:r['plugin_present']=HOSTS[h].exists()
    if k=='vstpreset' or k=='serumpreset':r['test']='vst'
    if h=='pianoteq' and k=='nksf' and PTQ.exists():r['test']='pianoteq-cli'
    return r
def lookup(ids):
    ids=[i.lower() for i in ids]
    hit={r[0]:r for r in load()[1] if r[0] in ids}
    if set(ids)-hit.keys():raise ValueError('未知 ID，请重新检索 '+str(set(ids)-hit.keys()))
    return [detail(hit[i]) for i in ids]
def find(a):
    style=key(a.style or '')
    role=ROLE.get(key(a.role or ''),key(a.role or ''))
    terms=[key(s) for s in (a.text or '').split() if key(s)]
    if a.limit<1:raise ValueError('--limit 至少为 1')
    if a.strict_style and not style:raise ValueError('--strict-style 需要明确的 --style')
    if a.text is not None and not terms:raise ValueError('--text 需要可检索的文字')
    meta,rows=load()
    group=collections.defaultdict(list)
    for row in rows:
        i,h,b,n,k,t,p,pre,desc=row
        if a.host and h!=a.host or a.family!='any' and a.family not in t:continue
        if role and role not in t:continue
        if a.format and k!=a.format.lower():continue
        if a.preview and not pre:continue
        if h=='fl' and not a.host and a.family!='any':continue
        bank_key,name_key=key(b),key(n)
        if terms:
            fields=(bank_key,name_key,key(desc))
            if not all(any(x in field for field in fields) for x in terms):continue
        match=bool(style and (style in bank_key or style in name_key))
        if a.strict_style and not match:continue
        exact=bool(terms and ''.join(terms)==name_key)
        # A lexical match is evidence. The product, price and file format are not.
        group[h].append((not match,not exact,n.casefold(),i,row))
    hits=[]
    for host in ['pianoteq','nexus','vsl','kontakt','serum','fl']:
        count=0
        # Bank diversity only breaks ties within a style tier.
        choices=sorted(group[host])
        if not terms:
            unique=set();ranked=[]
            for item in choices:
                row=item[4];tag=row[2]
                if row[4]=='vstpreset':tag=row[3].split('_')[0]
                if host=='pianoteq':tag=' '.join(row[3].replace('Boesendorfer','Bösendorfer').split()[:2])
                identity=(item[0],tag.casefold())
                ranked.append((item[0],identity in unique,item))
                unique.add(identity)
            choices=[item for _,_,item in sorted(ranked)]
        for outside,partial,_,_,row in choices:
            r=detail(row)
            if not r['present'] or a.preview and not r.get('preview'):continue
            if style:r['style_match']=not outside
            if terms:r['exact_name']=not partial
            hits.append(r);count+=1
            if count>=a.limit:break
    focus = 'all' if getattr(a,'all_rules',False) else ('tone' if a.family=='any' else a.family)
    return dict(scanned=meta['scanned'],rules=focused(view(a.style)['rules'],focus),unreadable=meta.get('unreadable',[]),
                roots_changed=meta['roots_changed'],retagged_in_memory=meta.get('retagged_in_memory',False),
                notice='逐音源列出文件候选。按风格字样、完整名称匹配排序，无文本时同档先列不同音色库。标签来自名称推断，不评价音质。',hits=hits)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='cmd',required=True)
    sub.add_parser('scan');sub.add_parser('status')
    s=sub.add_parser('get');s.add_argument('ids',nargs='+')
    f=sub.add_parser('find')
    f.add_argument('--all-rules',action='store_true',help='显示全部匹配风格的长期规则')
    f.add_argument('family',choices=['any','piano','guitar','strings','synth','bass','drum'])
    for arg in ('role','style','text','format'):f.add_argument('--'+arg)
    f.add_argument('--host',choices=list(HOSTS)+['fl'])
    f.add_argument('--preview',action='store_true')
    f.add_argument('--strict-style',action='store_true')
    f.add_argument('--limit',type=int,default=4,help='max per host')
    a=p.parse_args()
    if a.cmd=='scan':emit(scan())
    if a.cmd=='get':emit(lookup(a.ids))
    if a.cmd=='find':emit(find(a))
    if a.cmd=='status':emit({**load()[0],'hosts':{k:str(v) if v.exists() else None for k,v in HOSTS.items()},'ptq_cli':PTQ.exists()})
if __name__=='__main__':
    try:main()
    except (OSError,ValueError,KeyError) as ex:emit({'error':str(ex)});sys.exit(1)

