"""Read-only, targeted NI ContentDir and library inspection. No registry or drive changes."""
from pathlib import Path
import argparse,sys,os,winreg
sys.path.insert(0,str(Path(__file__).resolve().parent))
from bank import key,prefs_paths,emit
def inspect(path):
    out=dict(path=str(path),folder=path.is_dir())
    if not out['folder']:return out
    def files(sub,pat):
        return sum(1 for p in (path/sub).rglob(pat) if p.is_file() and p.stat().st_size>0)
    out.update(metadata=[p.name for p in path.glob('*.nicnt')],nki=files('Instruments','*.nki'),
               snapshots=files('Snapshots','*.nksn'),sample_files=files('Samples','*'))
    return out
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('product')
    p.add_argument('--root',type=Path,default=prefs_paths()['kontakt'])
    a=p.parse_args();needle=key(a.product)
    if len(needle)<3:raise ValueError('请指定明确的库名')
    hits=[]
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r'SOFTWARE\Native Instruments',0,winreg.KEY_READ|winreg.KEY_WOW64_64KEY) as reg:
        for i in range(winreg.QueryInfoKey(reg)[0]):
            name=winreg.EnumKey(reg,i)
            if needle not in key(name):continue
            try:
                with winreg.OpenKey(reg,name) as child:raw=winreg.QueryValueEx(child,'ContentDir')[0]
            except OSError:continue
            if not isinstance(raw,str) or not raw:continue
            stored=Path(os.path.expandvars(raw))
            if not stored.is_absolute() or not stored.drive.endswith(':'):continue
            hit=dict(product=name,registered=inspect(stored))
            for j,s in enumerate(stored.parts):
                if s.casefold()=='kontakt' and j+1<len(stored.parts) and '..' not in stored.parts:
                    alt=a.root.joinpath(*stored.parts[j+1:])
                    if alt!=stored and alt.is_dir():hit['candidate']=inspect(alt)
                    break
            hits.append(hit)
    emit(dict(matches=hits,scope='只读登记位置及已知库的同名候选。核对产品标识、版本和实际补丁后才能重定位。文件存在不证明授权、完整性、出声或重开正常。'))
if __name__=='__main__':
    try:main()
    except (OSError,ValueError) as e:emit({'error':str(e)});sys.exit(1)
