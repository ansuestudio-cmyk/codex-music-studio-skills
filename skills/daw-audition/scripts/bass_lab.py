"""One-factor bass listening exercise, with saved MIDI and aligned audio."""
import argparse
import json
from pathlib import Path
import sys

import mido
import numpy as np
from scipy.io import wavfile
from scipy.ndimage import maximum_filter1d

sys.path.insert(0,str(Path(__file__).resolve().parent))
import audition


def experiment(out):
    out.mkdir(parents=True,exist_ok=False)
    sr=audition.SR
    t=np.arange(round(2.45*sr))/sr
    kick=np.zeros_like(t)
    for at in (0.,.25,1.,1.25,1.75):
        dt=t-at
        z=np.maximum(dt,0.)
        kick+=.24*np.sin(2*np.pi*(45*z+1.4*(1-np.exp(-z/.018))))*np.exp(-z/.072)
    follower=maximum_filter1d(abs(kick),size=441,origin=220,mode='constant')
    duck=np.maximum(.18,1-4.5*follower)
    def stereo(x):
        return np.repeat(x[:,None],2,axis=1).astype('float32')
    wavfile.write(out/'kick.wav',sr,stereo(kick))
    clips,records,issues=[],[],[]
    for name,gate,release,side in [('base',340,.082,False),('gate',210,.082,False),
                                 ('release',340,.018,False),('duck',340,.082,True)]:
        midi=mido.MidiFile(ticks_per_beat=500)
        track=midi.add_track()
        track.append(mido.MetaMessage('set_tempo',tempo=500000))
        track.append(mido.MetaMessage('time_signature',numerator=4,denominator=4))
        for i,note in enumerate([33,40,36,31]):
            track.append(mido.Message('note_on',note=note,time=500-gate if i else 0,velocity=83))
            track.append(mido.Message('note_off',note=note,time=gate))
        midi.save(out/(name+'.mid'))
        bass=np.zeros_like(t)
        seconds=0.
        for msg in mido.MidiFile(out/(name+'.mid')):
            seconds+=msg.time
            if msg.type=='note_on':
                on=seconds
                hz=440*2**((msg.note-69)/12)
            elif msg.type=='note_off':
                phase=2*np.pi*hz*(t-on)
                env=np.clip((t-on)/.009,0,1)*np.exp(-np.maximum(0,t-seconds)/release)
                bass+=(.18*np.sin(phase)+.052*np.sin(2*phase))*env
        if side:
            bass*=duck
        mix=stereo(kick+bass)
        wavfile.write(out/(name+'-bass.wav'),sr,stereo(bass))
        wavfile.write(out/(name+'.wav'),sr,mix)
        records.append(dict(name=name,midi_gate_ms=gate,release_tau_s=release,kick_triggered=side))
        clips.append(mix)
    def join(items):
        gap=np.zeros((round(.35*sr),2))
        return np.concatenate([s for x in items for s in (x,gap)][:-1])
    audition.write(out/'original.wav',join(clips))
    match=audition.balance(clips,records,issues,fade_tail=False)
    audition.write(out/'matched.wav',join(clips))
    def spec(name):
        return dict(mix=name+'.wav',midi=name+'.mid',stems=dict(kick='kick.wav',bass=name+'-bass.wav'))
    for r in records[1:]:
        (out/(r['name']+'.json')).write_text(json.dumps(dict(a=spec('base'),b=spec(r['name']))),encoding='utf8')
    (out/'protocol.json').write_text(json.dumps(dict(conditions=records,matching=match,issues=issues,
        scope='Fixed 120 BPM. MIDI gate, exponential release and kick-envelope gain are isolated interventions.'),
        ensure_ascii=False,indent=2),encoding='utf8')


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',type=Path,required=True)
    experiment(ap.parse_args().out)
