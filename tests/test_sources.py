"""Synthetic metadata only. Never scan a user's plug-ins, profiles or sessions."""
import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SKILLS = Path(__file__).resolve().parents[1] / 'skills'
with patch.object(sys, 'path', [str(SKILLS / s / 'scripts') for s in ('daw-plugins', 'daw-instruments')] + sys.path):
    import bank
    import inventory
    import prefs


class SourceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        roots = {h: self.home / h for h in ['kontakt', 'serum', 'nexus']}
        for root in roots.values():
            root.mkdir()
        self.enterContext(patch.multiple(bank, HOME=self.home, ROOTS=roots, INDEX=self.home / 'idx.json',
                                         HOSTS={}, PTQ=self.home / 'no-ptq'))
        self.enterContext(patch.object(prefs, 'DATA', self.home / 'preferences.json'))

    def find(self, **options):
        args = dict(family='any', limit=10, strict_style=False, preview=False,
                    style=None, role=None, text=None, host=None, format=None)
        return bank.find(argparse.Namespace(**{**args, **options}))

    def fixture(self, path, text=''):
        file = self.home / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(text, encoding='utf-8')
        return file

    def test_instrument_role_does_not_imply_solo(self):
        for name, tags in [('Violins 1', {'violin', 'strings', 'ensemble'}),
                           ('Celli', {'cello', 'strings', 'ensemble'}),
                           ('Violin', {'violin', 'strings'}),
                           ('Solo Viola', {'solo', 'viola', 'strings'}),
                           ('Double Bass', {'bass', 'strings'}),
                           ('Bass Clarinet', set()), ('Bass Drum', {'drum'})]:
            with self.subTest(name=name):
                self.assertEqual(set(bank.classify('kontakt', 'Orchestra', name)), tags)
        self.assertEqual(bank.classify('pianoteq', 'Pianoteq 9', 'Guitar'), ['guitar'])
        self.assertIn('drum', bank.classify('nexus', 'Dance', 'DK Warm'))
        self.assertEqual(set(bank.classify('serum', '.', 'Bass Drum')), {'drum', 'synth'})
        self.assertNotIn('bass', bank.classify('nexus', 'Dance', 'Bass Clarinet'))

    def test_invalid_root_config_does_not_trigger_a_broad_scan(self):
        self.fixture('roots.json', '{"kontakt": ""}')
        with self.assertRaises(ValueError):
            bank.prefs_paths()
        self.fixture('vst-roots.json', '"C:/VST"')
        with patch.object(inventory, 'HOME', self.home), patch.object(inventory, 'paths', side_effect=AssertionError) as walk, \
                patch.object(sys, 'argv', ['inventory.py']), self.assertRaises(ValueError):
            inventory.main()
        walk.assert_not_called()

    def test_style_buckets_are_consistent_and_rules_scoped(self):
        for item in ['nexus/K-Pop/PL One.fxp', 'nexus/K-Pop/PL Two.fxp', 'nexus/Jazz/PL A.fxp',
                     'serum/Leads/PL Outside.fxp']:
            self.fixture(item)
        rules = [dict(id=str(i), style=s, text='test') for i, s in enumerate(('*','K-Pop','Jazz'))]
        self.fixture('preferences.json', json.dumps(dict(version=1, rules=rules)))
        result = self.find(style='kpop', role='拨弦')
        self.assertEqual(result['rules'], rules[:2])
        self.assertEqual([r['style_match'] for r in result['hits']], [True, True, False, False])
        self.assertEqual([r['name'] for r in self.find(style='kpop', limit=2, host='nexus')['hits']],
                         ['PL One', 'PL Two'])
        self.assertEqual(len(self.find(style='K-Pop', strict_style=True)['hits']), 2)
        with self.assertRaises(ValueError):
            self.find(strict_style=True)
        with self.assertRaises(ValueError):
            self.find(limit=0)

    def test_no_preset_bonus_or_accidental_cross_field_match(self):
        self.fixture('kontakt/Piano/A Piano.nksn')
        self.fixture('kontakt/Piano/Claire.nki')
        self.fixture('kontakt/Piano/Claire Bright.nki')
        self.assertEqual(self.find(family='piano', limit=1)['hits'][0]['name'], 'A Piano')
        self.assertTrue(self.find(text='Claire')['hits'][0]['exact_name'])
        self.assertEqual(self.find(text='PianoClaire')['hits'], [])

    def test_focus_preserves_user_rules_without_pushing_rearrangement_on_transcription(self):
        keys=['fl_pattern_layout','chorus','synth','mix','strings','pedal','my-own']
        rules=[dict(id=k,style='*',text=k) for k in keys]
        path=self.fixture('preferences.json',json.dumps(dict(version=1,rules=rules)))
        raw=path.read_bytes()
        self.assertEqual([r['id'] for r in prefs.view(focus='transcribe')['rules']],
                         ['fl_pattern_layout','my-own'])
        self.fixture('kontakt/Strings/Viola.nki')
        self.assertEqual([r['id'] for r in self.find(family='strings')['rules']],['strings','my-own'])
        self.assertEqual(prefs.view(focus='all')['rules'],rules)
        self.assertEqual(path.read_bytes(),raw)

    def test_legacy_index_is_retagged_without_modifying_it(self):
        self.fixture('kontakt/Strings/Violin.nki')
        self.assertEqual(len(self.find()['hits']), 1)
        meta, rows = json.loads(bank.INDEX.read_bytes())
        del meta['tag_version']
        rows[0][5].append('solo')
        raw = json.dumps([meta, rows]).encode()
        bank.INDEX.write_bytes(raw)
        self.fixture('roots.json', json.dumps({'kontakt': str(self.home / 'moved')}))
        result = self.find(role='solo')
        self.assertEqual(result['hits'], [])
        self.assertTrue(result['retagged_in_memory'] and result['roots_changed'])
        self.assertEqual(bank.INDEX.read_bytes(), raw)

    def test_inventory_empty_evidence_and_name_rules(self):
        for plugin in ['Serum2FX','Serum 2','Prismatic','Pro-Q 40','Kontakt 8']:
            self.fixture('dummy/' + plugin + '.vst3')
        with patch.multiple(inventory, HOME=self.home, DB=self.home / 'db', DEFAULT=[self.home / 'dummy'],
                            CACHEFILE=self.home / 'vst.json'), patch.object(inventory,'emit') as emit, \
                patch.object(sys,'argv',['inventory.py','--all']):
            inventory.main()
        plugins = {r['name']: r for r in emit.call_args.args[0]['plugins']}
        self.assertTrue(all(r['project_sets'] is None for r in plugins.values()))
        self.assertIn('效果', plugins['Serum2FX']['use'])
        self.assertIn('合成', plugins['Serum 2']['use'])
        self.assertEqual(plugins['Prismatic']['use_basis'], 'unmatched')
        self.assertEqual(plugins['Pro-Q 40']['use_basis'], 'unmatched')
        self.assertEqual(plugins['Kontakt 8']['use_basis'], 'name_rule')
        self.assertNotIn('claire', plugins['Kontakt 8']['source'])

    def test_usage_distinguishes_skips_from_observed_sets(self):
        items = [self.fixture('Cue.rpp', '<VST "VST3i: Synth 1 (Vendor)"'),
                 self.fixture('Cue (autosaved 1).rpp', '<VST "VSTi: SYNTH1 (Vendor)"'),
                 self.fixture('Blank.rpp'), self.home / 'Missing.rpp']
        result = inventory.usage(items, 0)
        self.assertEqual(result['counts'], {'synth1': 1})
        self.assertEqual([result[k] for k in ('sets','skipped','collapsed','no_identified_names')], [1,1,1,1])
