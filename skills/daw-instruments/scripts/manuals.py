"""Find bundled instrument documentation or locate CC/technique text inside a chosen local manual."""
from pathlib import Path
import sys,os,re,argparse,subprocess,json,hashlib
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-arrange/scripts'))
from prefs import emit,key
sys.path.insert(0,str(Path(__file__).resolve().parent))
from bank import prefs_paths
def discover(query,extra):
    roots=prefs_paths()
    bases=[roots['kontakt'],roots['vsl'],Path('D:/VST/Pianoteq 9/Documentation'),Path('C:/Program Files/VSL'),*extra]
    hits=[]
    for base in bases:
        for d,sub,files in os.walk(base):
            sub[:]=[n for n in sub if n.casefold() not in ('samples','snapshots','userdata','.previews','resources') and not os.path.isjunction(os.path.join(d,n))]
            for n in files:
                if not n.lower().endswith(('.pdf','.htm','.html','.txt','.rtf')):continue
                path=Path(d)/n
                if all(key(t) in key(str(path)) for t in query.split()):hits.append(str(path))
    return sorted(set(hits))
def pages(p):
    if p.suffix.lower()=='.pdf':
        from pypdf import PdfReader
        for i,page in enumerate(PdfReader(p).pages,1):yield str(i),page.extract_text() or ''
    elif p.suffix.lower() in {'.htm','.html'}:
        from bs4 import BeautifulSoup
        doc=BeautifulSoup(p.read_bytes(),'html.parser');title='introduction';block=[]
        for s in doc.strings:
            if s.parent.name in ('h1','h2','h3','h4'):
                yield title,' '.join(block)
                title=str(s)[:110];block=[]
            else:block.append(str(s))
        yield title,' '.join(block)
    elif p.suffix.lower()=='.txt':yield 'text',p.read_text(encoding='utf-8-sig',errors='replace')
    else:raise ValueError('请用原阅读器打开该格式')
def find(p,pattern,limit):
    seen=[];n=0
    for loc,t in pages(p):
        t=' '.join(t.split());n+=len(t)
        for m in re.finditer(pattern,t,re.I):
            seen.append(dict(location=loc,context=t[max(0,m.start()-72):m.end()+90]))
            if len(seen)>=limit:break
        if len(seen)>=limit:break
    return dict(file=str(p),fingerprint=hashlib.sha256(p.read_bytes()).hexdigest()[:16],text_found=n>0,hits=seen,
                scope='PDF 为文件页码，HTML 为章节。片段仅供定位，需阅读完整表格、脚注、版本和当前实例。未命中不能推断不支持。')
def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='mode',required=True)
    ap=sub.add_parser('list');ap.add_argument('query');ap.add_argument('--root',type=Path,action='append',default=[])
    ap=sub.add_parser('find');ap.add_argument('file',type=Path)
    ap.add_argument('--pattern',default=r'MIDI CC Mapping|CC\s*#?\s*\d+|sustain pedal|half.pedal|key.?switch|mod wheel|velocity x.?fade')
    ap.add_argument('--limit',default=10,type=int)
    a=p.parse_args()
    if a.mode=='list':emit(discover(a.query,a.root));return
    if not a.file.is_file():raise ValueError('手册不可用，请定位正确文件或官方文档')
    if a.file.suffix.lower()=='.pdf':
        try:import pypdf
        except ImportError:
            exe=Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'
            if not exe.exists() or Path(sys.executable).resolve()==exe.resolve():raise ImportError('需要 pypdf 或使用 PDF 阅读工具')
            r=subprocess.run([str(exe),'-IB','-X','utf8',str(Path(__file__).resolve()),*sys.argv[1:]],capture_output=True,timeout=70)
            if r.returncode:raise ValueError((r.stdout+r.stderr)[-400:].decode('utf-8','replace'))
            emit(json.loads(r.stdout));return
    emit(find(a.file,a.pattern,a.limit))
if __name__=='__main__':
    try:main()
    except Exception as e:emit({'error':str(e)});sys.exit(1)
