"""Write two tiny synthetic performances in a new directory chosen by the caller."""
import argparse
from pathlib import Path

import mido


def example(reference, pickup=0, lag=None, swing=True):
    ppq = 480 if reference else 384
    lag = (12 if reference else 0) if lag is None else lag
    midi = mido.MidiFile(type=1, ticks_per_beat=ppq)
    grid = midi.add_track('Grid')
    grid.append(mido.MetaMessage('time_signature', numerator=4, denominator=4))
    grid.append(mido.MetaMessage('set_tempo', tempo=500000))
    grid.append(mido.MetaMessage('set_tempo', tempo=625000, time=pickup+4*ppq))
    grid.append(mido.MetaMessage('end_of_track', time=4*ppq))
    for key in (42, 36):
        tr = midi.add_track('Hat' if key == 42 else 'Kick')
        last = 0
        for i in range(16):
            if key == 42:
                offset = lag + (80 if reference and swing and i%2 else 0)
                v = (68 if i%2 else 92) if reference else 80
            elif i%2:
                continue
            else:
                offset = 0
                v = (84 if i%4 else 104) if reference else 88
            start = pickup + i*ppq//2 + offset
            length = 60 if reference else 64
            tr.append(mido.Message('note_on', channel=9, note=key, velocity=v, time=start-last))
            tr.append(mido.Message('note_off', channel=9, note=key, velocity=45, time=length))
            last = start+length
        tr.append(mido.MetaMessage('end_of_track', time=pickup+8*ppq-last))
    return midi


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('directory', type=Path)
    folder = p.parse_args().directory
    folder.mkdir(parents=True, exist_ok=False)
    for ref, name in ((True, 'reference.mid'), (False, 'straight.mid')):
        with (folder/name).open('xb') as f:
            example(ref).save(file=f)
