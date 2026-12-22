"""One trusted local VST instrument, one finite render. Invoked by audition.py only."""
from pathlib import Path
import os,sys,struct,time,json,hashlib
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-instruments/scripts'))
from bank import CACHE,HOSTS
sys.path.insert(0,str(CACHE/f'deps{sys.version_info.major}{sys.version_info.minor}'))
import numpy as np
from pedalboard import load_plugin
def unpack(x):
    n=struct.unpack_from('<Q',x,9)[0]
    if x[:9]!=b'XferJson\0' or n>65536:raise ValueError('unsupported state')
    import cbor2,zstandard as z
    return json.loads(x[17:17+n]),cbor2.loads(z.ZstdDecompressor().decompress(x[25+n:],max_output_size=64000000))
def pack(h,y):
    import cbor2,zstandard as z
    b=cbor2.dumps(y);a=z.ZstdCompressor(level=3).compress(b)
    j=json.dumps(dict(h,hash=hashlib.md5(a).hexdigest()),separators=(',',':'),ensure_ascii=False).encode()
    return b'XferJson\0'+struct.pack('<Q',len(j))+j+struct.pack('<II',len(b),2)+a
def parts(x):
    offset=struct.unpack_from('<Q',x,40)[0]
    return {k:x[i:i+n] for k,i,n in struct.iter_unpack('<4sQQ',x[offset+8:])}
def serum(x,empty):
    # Adapt native Serum 2 preset data to the processor and controller of this installed build, in memory only.
    h,y=unpack(x)
    if h.get('product')!='Serum2' or h.get('fileType')!='SerumPreset':raise ValueError('expected Serum 2')
    control,ctrl=unpack(parts(empty)[b'Cont'])
    for k in ('presetName','presetAuthor','presetDescription'):
        control[k]=ctrl[k]=h.get(k,'')
    for k in tuple(ctrl):
        if k in y and k.startswith(('ArpClip','Clip','Macro')):ctrl[k]=y[k]
    for k in ('fileType','presetName','presetAuthor','presetDescription','hash'):
        h.pop(k,None);y.pop(k,None)
    h['component']=y['component']='processor'
    comp=pack(h,y);cont=pack(control,ctrl)
    return empty[:40]+struct.pack('<Q',48+len(comp)+len(cont))+comp+cont+b'List'+struct.pack('<I4sQQ4sQQ',2,b'Comp',48,len(comp),b'Cont',48+len(comp),len(cont))
def run(path):
    cfg=json.loads(Path(path).read_bytes())
    host=cfg['host']
    v=load_plugin(str(HOSTS[host]),**({'plugin_name':'Serum 2'} if host=='serum' else {}))
    raw=Path(cfg['preset']).read_bytes()
    previous=v.preset_data
    if cfg['kind']=='serumpreset':raw=serum(raw,previous)
    if raw[:4]!=b'VST3' or raw[8:40]!=previous[8:40]:raise ValueError('plugin and preset IDs do not match')
    v.preset_data=raw
    ev=[(bytes(msg),at) for msg,at in cfg['events']]
    time.sleep(.3 if host=='serum' else 2)
    y=None
    for attempt in range(3):
        y=v(ev,duration=cfg['duration'],sample_rate=44100,reset=False,buffer_size=512)
        if np.max(abs(y))>1e-5:break
        time.sleep(2)
    if not np.isfinite(y).all() or np.max(abs(y))<=1e-5:raise ValueError('silent or invalid samples')
    if host=='serum' and parts(previous)[b'Comp']==parts(v.preset_data)[b'Comp']:raise ValueError('Serum state did not change')
    np.save(cfg['out'],y.T)
if __name__=='__main__':run(sys.argv[1])
