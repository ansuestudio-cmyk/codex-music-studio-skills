"""Constructed FL event fragments and generated signals. No personal project, VST or host access."""
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import mido
import numpy as np
from scipy.io import wavfile

HERE = Path(__file__).resolve().parents[1] / 'skills' / 'daw-instruments' / 'scripts'
with patch.object(sys, 'path', [str(HERE)] + sys.path):
    import selection


def event(tag, data):
    if tag < 192:
        return bytes([tag]) + int(data).to_bytes(1 << (tag // 64), 'little')
    if isinstance(data, str):
        data = data.encode('utf-16le') + bytes(2)
    assert len(data) < 128
    return bytes([tag,len(data)]) + data


def write_fl(path, channels):
    body = event(199, b'26.0')
    for i, (kind, label, plugin, sample) in enumerate(channels):
        body += event(64, i) + event(21, kind) + event(203, label) + event(104, i+1)
        if plugin:
            if plugin == 'FL Keys':
                body += event(201, plugin)
            else:
                state = bytes(4) + struct.pack('<IQ',54,len(plugin)) + plugin.encode()
                body += event(201, 'Fruity Wrapper') + event(213, state)
        if sample:
            body += event(196, sample)
    # This exercises presence detection only, not a native host or a playable FLP.
    body += event(65,1) + event(224,bytes([1])*24)
    path.write_bytes(b'FLhd' + struct.pack('<IHHH',6,0,len(channels),480) +
                     b'FLdt' + struct.pack('<I',len(body)) + body)


def write_midi(path, key, velocity=80):
    midi = mido.MidiFile(ticks_per_beat=480)
    t = midi.add_track()
    t.append(mido.MetaMessage('set_tempo', tempo=500000))
    t.append(mido.Message('control_change', control=64, value=0))
    t.append(mido.Message('note_on', note=key, time=480, velocity=velocity))
    t.append(mido.Message('note_off', note=key, time=480))
    midi.save(path)


def tone(path, hz, gain=.1, earlier=False):
    t = np.arange(16000) / 16000
    x = np.where(t < .5, .03*np.sin(2*np.pi*(70 if earlier else 80)*t),
                 gain*np.sin(2*np.pi*hz*t))
    wavfile.write(path, 16000, x.astype('float32'))


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    return path


def screenshot():
    return [(2,'Piano','FL Keys',''), (0,'Bass','','Bass.wav'),
            (0,'Low strings','','Low strings.wav'), (0,'High strings','','High strings.wav')] + [
                (4,'PRINT '+name,'',name+'.wav') for name in ('Piano','Low strings','High strings','Room')]


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.root = root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = root/'actual.flp'
        self.channels = [(2,'Piano','Pianoteq 9',''), (4,'PRINT Piano','','Piano.wav')]
        write_fl(self.project, self.channels)
        write_midi(root/'before.mid',69)
        write_midi(root/'edit.mid',72)
        for name, hz in (('release',440),('repeat',440),('edit',523.25),('winner',440),('other',438)):
            tone(root/(name+'.wav'), hz)
        state = selection.inspect(self.project)['channels'][0]['state_hash']
        chosen = dict(plugin='Pianoteq 9', preset='Grand', reason='主线清楚',
                      controls='CC64', routing='Keys to Main', state_hash=state)
        self.row = dict(name='Piano', family='piano', purpose='主钢琴', articulation='legato', phrase='第 1 小节',
                        channel_id=0, insert=1, chosen=chosen, trials=[
                            dict(plugin='Pianoteq 9', preset='Grand', heard='连奏有层次', in_mix='起音清楚',
                                 audio='winner.wav'),
                            dict(plugin='Kontakt 8', preset='Claire', heard='较软', in_mix='稍远', audio='other.wav')])
        self.plan = dict(style='test', tracks=[self.row], project='actual.flp', preview='release.wav',
                         prints_off=True, aux=[dict(channel_id=1, kind='freeze', original='Piano', purpose='辅助')])
        self.readback = dict(name='Piano', channel_id=0, insert=1, plugin='Pianoteq 9', preset='Grand',
                             controls='CC64', routing='Keys to Main', editable=True, heard='第二拍提高三半音',
                             midi='before.mid', edited_midi='edit.mid', edited_audio='edit.wav', start=0, end=1)
        self.receipt = dict(host='synthetic', project='actual.flp', project_sha256=selection.sha(self.project),
                            reopen_evidence='synthetic test', reopened='repeat.wav', prints_off=True, muted=[1],
                            tracks=[self.readback])
        self.plan_path = write(root/'plan.json', self.plan)
        self.seal = selection.snapshot(self.plan_path)

    def check(self):
        return selection.verify(self.plan_path, self.seal, write(self.root/'reopen.json', self.receipt))

    def test_full_record_keeps_editable_source_and_ignores_muted_freeze(self):
        result = self.check()
        self.assertEqual(result['result'], 'evidence_consistent')
        self.assertEqual(result['repeat']['relative_error_db'], -180)
        self.assertEqual(result['tracks']['Piano']['old'], 69)
        self.assertEqual(result['tracks']['Piano']['new'], 72)
        self.assertEqual(selection.sha(self.project), self.seal['project_sha256'])
        self.assertIn('签名', result['scope'])

    def test_actual_channel_beats_label_and_print_track(self):
        write_fl(self.project, screenshot())
        inspection = selection.inspect(self.project)
        self.assertEqual(inspection['channels'][0]['instrument'], 'FL Keys')
        self.assertEqual(inspection['channels'][5]['instrument'], 'Audio Clip')
        self.assertEqual(inspection['channels'][5]['sample'], 'Low strings.wav')
        self.assertEqual(len(inspection['flags']), 8)
        with self.assertRaisesRegex(ValueError, 'FL Keys.*PRINT'):
            selection.snapshot(self.plan_path)
        self.row['channel_id'] = 5
        with self.assertRaisesRegex(ValueError, 'Audio Clip'):
            selection.snapshot(write(self.plan_path, self.plan))

    def test_no_alias_for_sampler_print_or_placeholder(self):
        for plugin in ['FL Keys', 'Sampler', 'Audio Clip', 'placeholder']:
            with self.subTest(plugin=plugin), self.assertRaises(ValueError):
                selection._trial(self.row | dict(chosen=self.row['chosen'] | dict(plugin=plugin)), self.root)
        self.plan['aux'][0]['original'] = 'absent'
        with self.assertRaisesRegex(ValueError, '原始声部'):
            selection.snapshot(write(self.plan_path, self.plan))

    def test_explicit_creative_fl_keys_still_requires_readback(self):
        write_fl(self.project, [(2,'Piano','FL Keys',''),self.channels[1]])
        request = dict(plugin='FL Keys', preset='Piano (FL)')
        self.row['chosen'].update(request)
        self.row['trials'][0].update(request)
        with self.assertRaisesRegex(ValueError,'用户明确指定'):
            selection.snapshot(write(self.plan_path, self.plan))
        self.row['required'] = dict(**request, instruction='用户明确要这个 FL Keys 补丁的复古感')
        self.seal = selection.snapshot(write(self.plan_path, self.plan))
        self.receipt['project_sha256'] = self.seal['project_sha256']
        self.assertIn('Piano', self.check()['errors'])
        self.readback.update(request)
        self.assertEqual(self.check()['result'], 'evidence_consistent')
        self.row['required']['preset'] = 'Other'
        with self.assertRaisesRegex(ValueError,'指定补丁'):
            selection.snapshot(write(self.plan_path, self.plan))

    def test_actual_kontakt_library_not_generic_sampler(self):
        write_fl(self.project, [(2,'Piano','Kontakt 8',''),self.channels[1]])
        state = selection.inspect(self.project)['channels'][0]['state_hash']
        self.row['chosen'].update(plugin='Kontakt 8',preset='Claire',state_hash=state)
        self.assertTrue(selection.snapshot(write(self.plan_path, self.plan)))
        self.row['chosen']['state_hash'] = 'not the actual state'
        with self.assertRaisesRegex(ValueError, '选定状态'):
            selection.snapshot(write(self.plan_path, self.plan))

    def test_missing_or_reused_trial(self):
        self.row['trials'][1]['audio'] = 'winner.wav'
        with self.assertRaisesRegex(ValueError, '重复'):
            selection.snapshot(write(self.plan_path, self.plan))
        self.row['trials'].pop()
        with self.assertRaisesRegex(ValueError, 'kontakt'):
            selection.snapshot(write(self.plan_path, self.plan))

    def test_synchronized_wet_return_explains_rerender_but_cannot_hide_dry_changes(self):
        rng = np.random.default_rng(199)
        mixes = []
        for name in ('release','repeat','edit'):
            path = self.root/(name+'.wav')
            sr,dry=wavfile.read(path)
            wet=rng.normal(0,.004,size=dry.shape).astype('float32')
            wavfile.write(self.root/(name+'-wet.wav'),sr,wet)
            wavfile.write(path,sr,dry+wet)
            mixes.append(dry+wet)
        self.seal = selection.snapshot(self.plan_path)
        with self.assertRaisesRegex(ValueError,'重导差异'):
            self.check()
        self.receipt['linear_returns']=dict(parallel_pre_master=True,original='release-wet.wav',
            reopened='repeat-wet.wav',heard='全湿返回变化，主线未变')
        self.assertEqual(self.check()['result'],'needs_review')
        self.readback['edited_return']='edit-wet.wav'
        result=self.check()
        self.assertEqual(result['result'],'evidence_consistent')
        self.assertLess(result['repeat']['relative_error_db'],-100)
        self.assertGreater(result['repeat']['mix_error_db'],-40)
        wavfile.write(self.root/'edit.wav',sr,mixes[1])
        self.assertEqual(self.check()['result'],'needs_review')
        wavfile.write(self.root/'repeat.wav',sr,mixes[1]*.9)
        with self.assertRaisesRegex(ValueError,'重导差异'):
            self.check()
        self.receipt['linear_returns']['parallel_pre_master']=False
        with self.assertRaisesRegex(ValueError,'线性相加'):
            self.check()

    def test_changed_send_level_cannot_explain_a_large_recall_difference(self):
        dry=self.root/'release.wav'
        other=self.root/'repeat.wav'
        sr,samples=wavfile.read(dry)
        w=.04*samples
        wavfile.write(other,sr,samples+w)
        with self.assertRaisesRegex(ValueError,'返回的局部'):
            selection._repeat(dry,other,[w[:,None],2*w[:,None]])

    def test_trial_cannot_be_the_same_render_with_gain_or_polarity(self):
        rate, data = wavfile.read(self.root/'winner.wav')
        wavfile.write(self.root/'other.wav',rate,-.67 * data)
        with self.assertRaisesRegex(ValueError, '重复'):
            selection.snapshot(self.plan_path)

    def test_tampered_preview_and_source_reject(self):
        tone(self.root/'release.wav', 330)
        with self.assertRaisesRegex(ValueError,'不一致'):
            self.check()
        tone(self.root/'release.wav', 440)
        write_fl(self.project, [(2,'Renamed','Pianoteq 9',''),self.channels[1]])
        with self.assertRaisesRegex(ValueError,'不一致'):
            self.check()

    def test_reopen_muting_and_incorrect_patch(self):
        self.receipt['muted'] = []
        with self.assertRaisesRegex(ValueError, '静音'):
            self.check()
        self.receipt['muted'] = [1]
        for values in [dict(editable=False), dict(editable=1), dict(controls='none'), dict(routing='bypass'),
                       dict(plugin='Kontakt'), dict(preset='wrong'), dict(insert=2), dict(channel_id=1)]:
            with self.subTest(values=values):
                self.receipt['tracks'] = [self.readback | values]
                self.assertEqual(self.check()['result'],'needs_review')

    def test_edits_cannot_be_a_level_change_or_unrelated_early_sound(self):
        for hz,gain,early in [(440,.1,False),(440,.2,False),(523,.1,True)]:
            tone(self.root/'edit.wav', hz, gain, early)
            with self.subTest(hz=hz,gain=gain,early=early):
                self.assertEqual(self.check()['result'],'needs_review')

    def test_wrong_export_and_midi_changes(self):
        tone(self.root/'repeat.wav', 550)
        with self.assertRaisesRegex(ValueError, '重导差异'):
            self.check()
        tone(self.root/'repeat.wav', 440)
        for key, velocity in [(69,80),(72,81)]:
            write_midi(self.root/'edit.mid',key,velocity)
            self.assertEqual(self.check()['result'],'needs_review')

    def test_cli_seal_exclusive_and_reopen(self):
        script = [sys.executable,'-IB',str(HERE/'selection.py')]
        target = self.root/'seal.json'
        command = script + ['seal',self.plan_path,'--out',target]
        self.assertEqual(json.loads(subprocess.check_output(command)), self.seal)
        self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
        receipt = write(self.root/'record.json', self.receipt)
        data = json.loads(subprocess.check_output(script + ['verify', self.plan_path,target,receipt]))
        self.assertEqual(data['result'],'evidence_consistent')

    def test_shortlist_per_role_no_silent_fallback(self):
        bank = selection.bank
        rows = []
        for host, label in [('pianoteq','Grand'), ('kontakt','Claire'), ('serum','PN Grand'),
                            ('vsl','Solo Cello Legato'), ('kontakt','Solo Cello'), ('kontakt','Violin')]:
            path = self.root/(host+label)
            path.touch()
            uid = hashlib.sha256(str(path).encode()).hexdigest()[:12]
            rows.append([uid,host,'.',label,'vstpreset',bank.classify(host,'.',label),str(path),'',''])
        index = self.root/'mock.json'
        index.write_text(json.dumps([dict(scanned='mock',tag_version=bank.TAG_VERSION,roots={}),rows]))
        self.enterContext(patch.multiple(bank, INDEX=index, HOSTS={k:self.root/'none' for k in bank.HOSTS},
                                         HOME=self.root, ROOTS={}, view=lambda style:dict(rules=[])))
        strings = dict(name='cello',family='strings',role='cello',purpose='低音应答',articulation='legato')
        self.plan['tracks'].append(strings)
        result = selection.recommend(self.plan)['tracks']
        self.assertEqual(list(result['Piano']['candidates']),['pianoteq','kontakt'])
        self.assertEqual(list(result['cello']['candidates']),['vsl','kontakt'])
        self.assertEqual(result['cello']['candidates']['kontakt'][0]['name'],'Solo Cello')
        self.row['required'] = dict(plugin='Kontakt 8',preset='Absent',instruction='仅用指定补丁')
        self.assertEqual(selection.recommend(self.plan)['tracks']['Piano']['missing'], ['kontakt'])
