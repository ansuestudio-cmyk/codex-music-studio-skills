"""Host one MiniMeters VST3 on a private Windows desktop, feed a clip, and save only its own window. No audio-device use."""
from pathlib import Path
import argparse,os,sys,time,threading,ctypes,uuid,subprocess,tempfile,json
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-arrange/scripts'))
from prefs import CACHE,emit
meters=['Spectrogram','Spectrum','Waveform','Stereometer','Oscilloscope','Loudness','VU','Quad','Metra']
def worker(cfg):
    import win32gui,win32ui,win32process
    from PIL import Image
    import numpy as np
    sys.path.insert(0,str(CACHE/f'deps{sys.version_info.major}{sys.version_info.minor}'))
    from pedalboard import load_plugin
    root=Path(os.environ['CommonProgramFiles'])/'VST3'
    name=cfg['meter']
    file=root/'MiniMeters'/('MiniMeters'+('' if name=='Quad' else ' - '+name)+'.vst3')
    if name=='Metra':file=root/'PSPaudioware/PSP Metra.vst3'
    data=np.load(cfg['file'],allow_pickle=False)
    v=load_plugin(str(file))
    end=threading.Event();errors=[]
    def snap():
        windows=[]
        def collect(h,_):
            if win32process.GetWindowThreadProcessId(h)[1]==os.getpid() and win32gui.IsWindowVisible(h):
                l,t,r,b=win32gui.GetWindowRect(h)
                if r-l>140 and b-t>65:windows.append(((r-l)*(b-t),h,r-l,b-t))
            return True
        win32gui.EnumWindows(collect,None)
        if not windows:raise RuntimeError('未发现本任务的仪表窗口')
        _,h,w,ht=max(windows)
        dc=win32gui.GetWindowDC(h);source=win32ui.CreateDCFromHandle(dc);dest=source.CreateCompatibleDC()
        bmp=win32ui.CreateBitmap();bmp.CreateCompatibleBitmap(source,w,ht);orig=dest.SelectObject(bmp)
        try:
            ok=ctypes.windll.user32.PrintWindow(h,dest.GetSafeHdc(),2)
            if not ok:raise RuntimeError('无法取得仪表画面')
            img=Image.frombytes('RGB',(w,ht),bmp.GetBitmapBits(True),'raw','BGRX')
            img.save(cfg['out'])
        finally:
            dest.SelectObject(orig);win32gui.DeleteObject(bmp.GetHandle());dest.DeleteDC();source.DeleteDC();win32gui.ReleaseDC(h,dc)
    def feed():
        try:
            time.sleep(1.0);t0=time.monotonic()
            for i in range(0,len(data),512):
                block=np.ascontiguousarray(data[i:i+512].T)
                v(block,cfg['sr'],buffer_size=512,reset=False)
                time.sleep(max(0,t0+(i+len(block[0]))/cfg['sr']-time.monotonic()))
            time.sleep(.04)
            snap()
        except Exception as e:errors.append(str(e))
        finally:end.set()
    t=threading.Thread(target=feed,daemon=True);t.start()
    v.show_editor(end);t.join(3)
    if errors:raise RuntimeError(str(errors))
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('audio',type=Path);p.add_argument('--meter',choices=meters,default='Spectrogram')
    p.add_argument('--start',type=float,default=0);p.add_argument('--seconds',type=float,default=3.0)
    p.add_argument('--out',type=Path,required=True)
    a=p.parse_args()
    if a.out.exists() or a.out.suffix.lower()!='.png':raise ValueError('请选择新的 PNG 输出路径')
    import win32service,win32con,numpy as np
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'daw-audition/scripts'))
    from audition import decode,stats,SR
    x=decode(a.audio,a.seconds,a.start);stats(x)
    name='FLMeter_'+uuid.uuid4().hex
    desk=win32service.CreateDesktop(name,0,0x01ff,None)
    try:
        a.out.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='flmeter-',dir=a.out.parent.resolve()) as folder:
            d=Path(folder);np.save(d/'clip.npy',x)
            cfg=dict(meter=a.meter,file=str(d/'clip.npy'),out=str(d/'meter.png'),sr=SR)
            path=d/'job.json';path.write_text(json.dumps(cfg),encoding='utf-8')
            startup=subprocess.STARTUPINFO();startup.lpDesktop=name
            startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=win32con.SW_HIDE
            res=subprocess.run([sys.executable,'-IBu',str(Path(__file__).resolve()),'--internal',str(path)],creationflags=subprocess.CREATE_NO_WINDOW,
                capture_output=True,stdin=subprocess.DEVNULL,startupinfo=startup,timeout=55+a.seconds)
            if res.returncode or not (d/'meter.png').exists():raise ValueError((res.stderr+res.stdout)[-740:].decode('utf-8','replace') or str(res.returncode))
            from PIL import Image
            with Image.open(d/'meter.png') as im:
                arr=np.asarray(im)[42:-12,10:-10,:]
                if arr.size<500 or np.std(arr)<3:raise ValueError('仪表画面空白，不可据此验收')
                with a.out.open('xb') as f:f.write((d/'meter.png').read_bytes())
            emit(dict(meter=a.meter,seconds=round(len(x)/SR,3),sample_rate=SR,start=a.start,image=str(a.out),note='先检查内容和信号是否可见。仅窗口图，不代表听感已验收。'))
    finally:desk.CloseDesktop()
if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--internal':worker(json.loads(Path(sys.argv[2]).read_bytes()))
    else:
        try:main()
        except Exception as e:emit(dict(error=str(e)));sys.exit(1)


