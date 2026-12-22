"""Verify installed skill entrypoints, relative links and preference routing."""
from pathlib import Path
import json
import re
import sys
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
with patch.object(sys,'path',[str(ROOT/'skills/daw-arrange/scripts')]+sys.path):
    import prefs


class PackageTests(unittest.TestCase):
    def test_internal_skill_references(self):
        package=json.loads((ROOT/'.codex-plugin/plugin.json').read_bytes())
        skills=ROOT/package['skills']
        docs=list(skills.glob('*/SKILL.md'))
        self.assertEqual(len(docs),6)
        for doc in docs:
            md=doc.read_text(encoding='utf-8-sig')
            self.assertIn('name: '+doc.parent.name+'\n',md)
            self.assertTrue(md.startswith('---\n'))
            self.assertIn('\ndescription: ',md)
        for doc in skills.rglob('*.md'):
            for ref in re.findall(r'\]\(([^)\n]+)\)',doc.read_text(encoding='utf-8-sig')):
                dest=ref.split('#')[0]
                if dest and not re.match(r'[\w-]+:',dest):
                    path=(doc.parent/dest).resolve()
                    self.assertTrue(path.is_relative_to(skills) and path.is_file(),(doc,dest))

    def test_every_known_topic_is_reachable_and_custom_rules_survive(self):
        topics={'quality','piano','guitar','strings','synth','mix','faders','duck','reverb',
                'analysis','discovery','source','transport','genre','orchestration','electronic',
                'chorus','groove','review','infer','delivery','folder','pedal','expression',
                'articulation','cc_manual','repair','symphonic_template','template_review',
                'musical_judgment','fl_pattern_layout','personal-new'}
        rules=[dict(id=k,text='x') for k in sorted(topics)]
        seen=set()
        for focus in prefs.FOCUS:
            keys={r['id'] for r in prefs.focused(rules,focus)}
            self.assertTrue({'folder','personal-new'}<=keys)
            self.assertLess(len(keys),len(topics))
            if focus in ('mix','deliver','transcribe','write','arrange'):
                self.assertIn('fl_pattern_layout',keys)
            seen.update(keys)
        self.assertEqual(seen,topics)
