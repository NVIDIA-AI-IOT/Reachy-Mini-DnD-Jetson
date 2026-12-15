# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Skill routing and native loader provenance, without a model or robot."""
import hashlib
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

from hermes import game_skills


class SkillTests(unittest.TestCase):
    def native_reader(self, runtime, alter=None):
        calls = []
        module = types.ModuleType('tools.skills_tool')
        def skill_view(name, preprocess=True):
            calls.append((name, preprocess))
            path = runtime / 'skills' / name / 'SKILL.md'
            result = {'success': True, 'name': name, 'content': path.read_text(),
                      '_source_path': str(path), 'skill_dir': str(path.parent), 'setup_needed': False}
            if alter:
                alter(result)
            return json.dumps(result)
        module.skill_view = skill_view
        return patch.dict('sys.modules', {'tools.skills_tool': module}), calls

    def test_phase_loads_only_relevant_native_skills_and_records_the_exact_content(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            loader, calls = self.native_reader(runtime)
            with loader:
                interpret, manifest = game_skills.load_prompt('interpret', runtime)
                narrate, narration_manifest = game_skills.load_prompt('narrate', runtime)
            self.assertEqual(calls, [(name, False) for task in ('interpret', 'narrate')
                                     for name in game_skills.TASK_SKILLS[task]])
            self.assertEqual([row['name'] for row in manifest], [
                'dnd-respectful-play', 'dnd-conversation', 'dnd-action-rules', 'reachy-capabilities'])
            self.assertEqual([row['name'] for row in narration_manifest],
                             ['dnd-respectful-play', 'dnd-narration'])
            for prompt in (interpret, narrate):
                self.assertIn('<game_skill name="dnd-respectful-play">', prompt)
            self.assertNotIn('<game_skill name="dnd-narration">', interpret)
            self.assertNotIn('<game_skill name="dnd-action-rules">', narrate)
            for row in manifest + narration_manifest:
                raw = game_skills.read_skill(row['name'])
                self.assertEqual(row['sha256'], hashlib.sha256(raw.encode()).hexdigest())
                self.assertEqual((runtime / 'skills' / row['name'] / 'SKILL.md').read_text(), raw)
            self.assertLess(len(interpret.encode()), game_skills.MAX_PROMPT_BYTES)
            self.assertLess(len(narrate.encode()), game_skills.MAX_PROMPT_BYTES)

    def test_missing_respectful_play_skill_stops_both_tasks_before_native_loading(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'authored'
            runtime = Path(directory) / 'runtime'
            for name in game_skills.SKILL_NAMES:
                if name == 'dnd-respectful-play':
                    continue
                target = root / name / 'SKILL.md'
                target.parent.mkdir(parents=True)
                target.write_text(game_skills.read_skill(name))
            loader, calls = self.native_reader(runtime)
            with loader, patch.object(game_skills, 'SKILLS_ROOT', root):
                for task in ('interpret', 'narrate'):
                    with self.subTest(task=task), self.assertRaises(FileNotFoundError):
                        game_skills.load_prompt(task, runtime)
            self.assertEqual(calls, [])

    def test_unknown_names_and_tasks_cannot_select_arbitrary_files(self):
        for name in ('../secret', '/etc/passwd', 'skill_manage', 'dnd-conversation/../../secret', None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                game_skills.read_skill(name)
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            game_skills.load_prompt('ignore rules', Path(directory))

    def test_foreign_tampered_or_incomplete_native_results_are_rejected(self):
        mutations = [lambda row: row.update(content='foreign instructions'),
                     lambda row: row.update(_source_path='/tmp/another-profile/SKILL.md'),
                     lambda row: row.update(skill_dir='/tmp/another-profile'),
                     lambda row: row.update(name='skill_manage'),
                     lambda row: row.update(success=False),
                     lambda row: row.update(setup_needed=True),
                     lambda row: row.pop('setup_needed')]
        for alter in mutations:
            with self.subTest(alter=alter), tempfile.TemporaryDirectory() as directory:
                runtime = Path(directory)
                loader, _ = self.native_reader(runtime, alter)
                with loader, self.assertRaises(ValueError):
                    game_skills.load_prompt('narrate', runtime)

    def test_credentials_hooks_and_template_commands_are_not_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / 'dnd-narration'
            folder.mkdir()
            original = game_skills.read_skill('dnd-narration')
            for raw in (original.replace('\n---\n', '\nrequired_environment_variables: KEY\n---\n', 1),
                        original + '\n!`touch /tmp/wrong`\n', original + '{{ command }}'):
                self.assertNotEqual(raw, original)
                (folder / 'SKILL.md').write_text(raw)
                with patch.object(game_skills, 'SKILLS_ROOT', root), self.assertRaises(ValueError):
                    game_skills.read_skill('dnd-narration')

    def test_runtime_symlink_cannot_overwrite_an_unrelated_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / 'runtime'
            target_dir = runtime / 'skills/dnd-narration'
            target_dir.mkdir(parents=True)
            protected = root / 'protected'
            protected.write_text('keep this')
            (target_dir / 'SKILL.md').symlink_to(protected)
            with self.assertRaises(ValueError):
                game_skills.load_prompt('narrate', runtime)
            self.assertEqual(protected.read_text(), 'keep this')

    def test_catalog_describes_real_authored_documents(self):
        catalog = game_skills.skill_catalog()
        self.assertEqual(len(catalog), 5)
        self.assertEqual({row['name'] for row in catalog}, set(game_skills.SKILL_NAMES))
        self.assertTrue(all(row['enabled'] and row['description'] and row['category'] for row in catalog))
