"""An original rhythmic sketch. No assets, DAW or existing song required."""
import argparse
import json
from pathlib import Path
import numpy as np
from scipy.io import wavfile


def sketch(out):
    out.mkdir(parents=True,exist_ok=False)
    sr=44100
    beat=.48
    rng=np.random.default_rng(240)
    data={name:np.zeros(round(sr*4.4)) for name in ['snare','hat','kick','bass']}
    t=np.arange(round(sr*beat))/sr
    for i in range(16):
        n=round(sr*i*beat/2)
        chunk=slice(n,n+len(t))
        data['hat'][chunk]+=np.diff(rng.normal(size=len(t)+1))*.038*np.exp(-t/.023)*(.58 if i%2 else 1.)
        if i%4==2:
            data['snare'][chunk]+=rng.normal(size=len(t))*.11*np.exp(-t/.055)
        if i%4==0:
            data['kick'][chunk]+=.24*np.sin(2*np.pi*(49*t-2.8*np.exp(-t/.035)))*np.exp(-t/.092)
        if not i%2:
            hz=[55,82.41,65.41,49,55,73.42,82.41,55][i//2]
            data['bass'][chunk]+=.17*np.sin(2*np.pi*hz*t)*np.minimum(1,t/.012)*np.exp(-np.maximum(0,t-.28)/.04)
    for role,x in data.items():
        wavfile.write(out/(role+'.wav'),sr,x.astype('float32'))
    plan=dict(tempo=[dict(time=0,bpm=60/beat,numerator=4,denominator=4,bar=1,beat=1)],
              sections=[dict(name='主句',start=0,end=beat*4),dict(name='答句',start=beat*4,end=beat*8)])
    for label,shift in [('first',0),('second',round(.027*sr))]:
        stems={k:k+'.wav' for k in data}
        snare=np.roll(data['snare'],shift)
        if shift:
            stems['snare']='alternate.wav'
            wavfile.write(out/stems['snare'],sr,snare.astype('float32'))
        mix=snare+data['kick']+data['hat']+data['bass']
        wavfile.write(out/(label+'.wav'),sr,mix.astype('float32'))
        plan['a' if not shift else 'b']=dict(mix=label+'.wav',stems=stems)
    (out/'plan.json').write_text(json.dumps(plan,indent=2,ensure_ascii=False),encoding='utf8')


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',type=Path,required=True)
    sketch(ap.parse_args().out)
