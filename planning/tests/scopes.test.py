#!/usr/bin/env python3
"""Offline executable contract fixtures. No model, credentials or live home access."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / 'bin/fm-extension'


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mode & 0o777)
            for p in root.rglob('*') if p.is_file()}


class Scopes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='planning-fixture-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / 'home one'
        (self.home / 'config').mkdir(parents=True)
        self.other_home = self.base / 'home two'
        (self.other_home / 'config').mkdir(parents=True)
        self.project = self.base / 'project with spaces'
        self.project.mkdir()
        self.env = dict(os.environ, HOME=str(self.base / 'user'), FM_HOME=str(self.home),
                        XDG_CONFIG_HOME=str(self.base / 'xdg'), PYTHONDONTWRITEBYTECODE='1')
        self.cli = CLI

    def run_cli(self, *args, ok=True):
        p = subprocess.run([str(self.cli), *map(str, args)], env=self.env, capture_output=True, text=True, timeout=20)
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
            return json.loads(p.stdout)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        return p.stderr + p.stdout

    def resolve(self, *args, **kw):
        return self.run_cli('planning', 'resolve', '--project', self.project, *args, **kw)

    def set_mode(self, scope, mode, *args):
        return self.run_cli('planning', 'set', '--scope', scope, '--mode', mode, *args)

    def preview(self, **kw):
        return self.run_cli('speckit', 'prepare', '--project', self.project, '--dry-run', **kw)

    def prepare(self, preview=None, *args, **kw):
        p = preview or self.preview()
        return self.run_cli('speckit', 'prepare', '--project', self.project,
                            '--preview-digest', p['preview_digest'], '--delivery-mode', 'local-only', *args, **kw)

    def test_precedence_clear_and_freeze(self):
        self.assertEqual(self.resolve()['origin'], 'built-in')
        self.set_mode('installation', 'speckit')
        self.assertEqual(self.resolve()['origin'], 'installation')
        self.assertIsNone(self.resolve()['effective'])
        self.set_mode('home', 'native')
        self.assertEqual(self.resolve()['mode'], 'native')
        self.set_mode('project', 'speckit', '--project', self.project)
        frozen = self.resolve()
        self.assertEqual(frozen['origin'], 'project:home')
        brief = self.base / 'brief'
        brief.write_text(frozen['brief_lines'] + '\n')
        self.assertEqual(self.resolve('--task-mode', 'native')['origin'], 'task')
        self.run_cli('planning', 'clear', '--scope', 'project', '--project', self.project)
        self.assertEqual(self.resolve()['mode'], 'native')
        self.assertEqual(self.resolve('--brief', brief)['mode'], 'speckit')
        self.assertIn('conflicts', self.resolve('--brief', brief, '--task-mode', 'native', ok=False))
        self.run_cli('planning', 'clear', '--scope', 'home')
        self.assertEqual(self.resolve()['mode'], 'speckit')
        self.run_cli('planning', 'clear', '--scope', 'installation')
        self.assertEqual(self.resolve()['mode'], 'native')

    def test_conflicting_options_and_missing_project(self):
        self.run_cli('planning', 'set', '--scope', 'home', '--scope', 'installation', '--mode', 'native', ok=False)
        self.run_cli('planning', 'set', '--scope', 'home', '--mode', 'speckit', '--project', self.project, ok=False)
        self.run_cli('planning', 'set', '--scope', 'project', '--mode', 'speckit', ok=False)
        self.run_cli('planning', 'resolve', '--project', self.base / 'absent', ok=False)
        self.run_cli('planning', 'resolve', ok=False)

    def test_invalid_config_never_downgrades(self):
        self.set_mode('home', 'speckit')
        path = self.home / 'config/planning/config.json'
        path.write_text('{broken')
        self.assertIn('repair', self.resolve('--task-mode', 'native', ok=False))
        self.assertIn('repair', self.run_cli('planning', 'status', ok=False))
        path.write_text(json.dumps({'schema': 1, 'default': 'wrong'}))
        self.assertIn('Invalid planning config', self.resolve(ok=False))

    def test_legacy_read_and_migration(self):
        old = self.home / 'config/planning-mode'
        old.write_text('speckit\n')
        self.assertEqual(self.resolve()['origin'], 'home:legacy')
        self.run_cli('planning', 'clear', '--scope', 'home')
        self.assertEqual(self.resolve()['mode'], 'native')
        self.assertEqual(old.read_text(), 'speckit\n')

    def test_status_all_exceptions_and_scope_clear(self):
        self.set_mode('project', 'speckit', '--project', self.project)
        self.set_mode('project', 'native', '--project', self.project, '--home', self.other_home)
        status = self.run_cli('planning', 'status')
        self.assertEqual(len(status['project_exceptions']), 2)
        self.assertEqual({x['origin'] for x in status['project_exceptions']}, {'project:home'})
        self.assertIn('pending', {x['state'] for x in status['project_exceptions']})
        before = snapshot(self.base / 'xdg')
        planned = self.set_mode('installation', 'native', '--clear-project-overrides', '--dry-run')
        self.assertEqual(len(planned['cleared_project_overrides']), 2)
        self.assertEqual(before, snapshot(self.base / 'xdg'))
        result = self.set_mode('installation', 'native', '--clear-project-overrides')
        self.assertEqual(result['status']['project_exceptions'], [])

    def test_private_stable_ids_and_relocation(self):
        self.set_mode('project', 'speckit', '--project', self.project)
        key = self.resolve()['project_id']
        clone = self.base / 'clone' / self.project.name
        clone.mkdir(parents=True)
        self.assertIsNone(self.run_cli('planning', 'resolve', '--project', clone)['project_id'])
        moved = self.base / 'renamed'
        self.project.rename(moved)
        self.run_cli('planning', 'status', ok=False)
        self.run_cli('planning', 'relocate', '--id', key, '--project', moved)
        self.project = moved
        self.assertEqual(self.resolve()['project_id'], key)
        self.assertEqual(self.resolve()['mode'], 'speckit')
        self.run_cli('planning', 'relocate', '--id', key, '--project', clone, ok=False)

    def test_dry_run_is_read_only_and_bound(self):
        before = snapshot(self.base)
        p = self.preview()
        self.assertFalse(p['network_required'])
        self.assertEqual(before, snapshot(self.base))
        self.assertIn('Preview changed', self.run_cli('speckit', 'prepare', '--project', self.project,
                      '--preview-digest', 'stale', '--delivery-mode', 'local-only', ok=False))
        self.assertEqual(snapshot(self.project), {})
        self.assertIn('delivery-mode', self.run_cli('speckit', 'prepare', '--project', self.project,
                      '--preview-digest', self.preview()['preview_digest'], ok=False))

    def test_prepare_verify_idempotency_disable_rollback(self):
        self.set_mode('project', 'speckit', '--project', self.project)
        self.assertIn('pending', self.resolve('--require-core', ok=False))
        self.assertEqual(self.prepare()['state'], 'verified')
        before = snapshot(self.project)
        self.assertEqual(self.prepare()['state'], 'verified')
        self.assertEqual(before, snapshot(self.project))
        self.assertEqual(self.resolve('--require-core')['effective'], 'speckit')
        verify = self.run_cli('speckit', 'verify', '--project', self.project)
        self.assertEqual(verify['native_discovery'], 'unverified')
        authored = self.project / 'specs/user/spec.md'
        authored.parent.mkdir(parents=True)
        authored.write_text('authored')
        self.set_mode('project', 'native', '--project', self.project)
        self.assertEqual(self.resolve()['mode'], 'native')
        self.assertTrue((self.project / '.specify/core/LICENSE').is_file())
        self.run_cli('speckit', 'rollback', '--project', self.project)
        self.assertEqual(snapshot(self.project), {'specs/user/spec.md': (b'authored', 0o644)})

    def test_rollback_preserves_modified_managed_file(self):
        self.prepare()
        path = self.project / '.specify/templates/spec-template.md'
        path.write_text('user changed template')
        self.run_cli('speckit', 'verify', '--project', self.project, ok=False)
        self.run_cli('speckit', 'rollback', '--project', self.project, ok=False)
        self.assertEqual(path.read_text(), 'user changed template')

    def test_unknown_core_and_symlinks_fail(self):
        path = self.project / '.specify/templates/spec-template.md'
        path.parent.mkdir(parents=True)
        path.write_text('unmanaged')
        self.assertIn('Unmanaged', self.preview(ok=False))
        path.unlink()
        target = self.base / 'elsewhere'
        target.write_text('private')
        path.symlink_to(target)
        self.assertIn('Symlink', self.preview(ok=False))
        self.assertEqual(target.read_text(), 'private')

    def test_shared_skills_with_versioned_link_round_trip(self):
        for source, peer in (('.claude', '.agents'), ('.agents', '.claude')):
            with self.subTest(source=source):
                self.project = self.base / source
                shared = self.project / peer / 'skills'
                shared.mkdir(parents=True)
                alias = self.project / source / 'skills'
                alias.parent.mkdir()
                alias.symlink_to(f'../{peer}/skills')
                authored = self.project / '.claude/mods/firstmate-calm/SKILL.md'
                authored.parent.mkdir(parents=True)
                authored.write_text('authored')
                skill_link = shared / 'firstmate-calm'
                skill_link.symlink_to('../../.claude/mods/firstmate-calm')
                before = snapshot(self.project)

                preview = self.preview()
                self.assertEqual(snapshot(self.project), before)
                skill_paths = [change['path'] for change in preview['changes'] if '/skills/' in change['path']]
                self.assertIn(f'{peer}/skills/speckit-plan/SKILL.md', skill_paths)
                self.assertTrue(all(name.startswith(f'{peer}/skills/') for name in skill_paths))
                self.assertEqual(len(skill_paths), len(set(skill_paths)))
                self.assertEqual(self.prepare(preview)['state'], 'verified')
                self.assertEqual(self.run_cli('speckit', 'verify', '--project', self.project)['state'], 'verified')
                self.assertEqual(self.prepare()['state'], 'verified')
                for filename in skill_paths:
                    canonical = self.project / filename
                    self.assertTrue(canonical.samefile(alias / canonical.relative_to(shared)))
                self.assertEqual(self.run_cli('speckit', 'rollback', '--project', self.project)['state'], 'rolled-back')
                self.assertEqual(snapshot(self.project), before)
                self.assertEqual(os.readlink(alias), f'../{peer}/skills')
                self.assertEqual(os.readlink(skill_link), '../../.claude/mods/firstmate-calm')

    def test_skill_alias_must_point_to_existing_real_peer(self):
        alias = self.project / '.claude/skills'
        alias.parent.mkdir()
        peer = self.project / '.agents/skills'
        peer.parent.mkdir()
        exterior = self.base / 'outside'
        exterior.mkdir()
        for target in (exterior, '../.agents/absent', '../.agents/skills', 'skills'):
            with self.subTest(target=target):
                alias.symlink_to(target)
                self.assertIn('Symlink', self.preview(ok=False))
                alias.unlink()
        alias.symlink_to('../.agents/skills')
        peer.symlink_to('../.claude/skills')
        self.assertIn('Symlink', self.preview(ok=False))
        self.assertEqual(list(exterior.iterdir()), [])
        self.assertFalse((self.project / '.specify').exists())

    def test_shared_skill_collisions_and_changed_layout(self):
        shared = self.project / '.agents/skills'
        shared.mkdir(parents=True)
        alias = self.project / '.claude/skills'
        alias.parent.mkdir()
        alias.symlink_to('../.agents/skills')
        managed = shared / 'speckit-plan'
        managed.mkdir()
        document = managed / 'SKILL.md'
        document.write_text('authored skill')
        self.assertIn('Unmanaged', self.preview(ok=False))
        self.assertEqual(document.read_text(), 'authored skill')
        document.unlink()
        managed.rmdir()
        managed.symlink_to(self.base)
        self.assertIn('Symlink', self.preview(ok=False))
        managed.unlink()
        self.assertFalse((self.project / '.specify').exists())

        preview = self.preview()
        alias.unlink()
        alias.mkdir()
        self.assertIn('Preview changed', self.prepare(preview, ok=False))
        alias.rmdir()
        alias.symlink_to('../.agents/skills')
        self.prepare()
        self.assertTrue(document.is_file())
        alias.unlink()
        alias.mkdir()
        self.assertIn('layout changed', self.run_cli('speckit', 'verify', '--project', self.project, ok=False))
        self.assertIn('layout changed', self.run_cli('speckit', 'rollback', '--project', self.project, ok=False))
        self.assertTrue(document.is_file())
        alias.rmdir()
        alias.symlink_to('../.agents/skills')
        self.assertEqual(self.run_cli('speckit', 'rollback', '--project', self.project)['state'], 'rolled-back')
        self.assertFalse(document.exists())

    def test_legacy_preparation_accepts_unrelated_versioned_skill(self):
        self.prepare()
        codex = self.project / '.agents/skills'
        claude = self.project / '.claude/skills'
        filename = 'speckit-plan/SKILL.md'
        self.assertFalse((codex / filename).samefile(claude / filename))
        authored = self.project / '.claude/mods/firstmate-calm/SKILL.md'
        authored.parent.mkdir(parents=True)
        authored.write_text('authored')
        link = codex / 'firstmate-calm'
        link.symlink_to('../../.claude/mods/firstmate-calm')
        self.assertEqual(self.run_cli('speckit', 'verify', '--project', self.project)['state'], 'verified')
        self.assertTrue(all(change['action'] == 'keep' for change in self.preview()['changes']))
        self.run_cli('speckit', 'rollback', '--project', self.project)
        self.assertFalse((codex / filename).exists())
        self.assertFalse((claude / filename).exists())
        self.assertEqual(os.readlink(link), '../../.claude/mods/firstmate-calm')
        self.assertEqual(authored.read_text(), 'authored')

    def test_preparation_preserves_file_created_after_journal(self):
        sys.path.insert(0, str(ROOT / 'planning/lib'))
        self.addCleanup(sys.path.pop, 0)
        import materialize

        root = self.project.resolve()
        shared = root / '.agents/skills'
        shared.mkdir(parents=True)
        alias = root / '.claude/skills'
        alias.parent.mkdir()
        alias.symlink_to('../.agents/skills')
        path = '.agents/skills/speckit-plan/SKILL.md'
        added = root / path
        preview, assets = materialize.preview(root, None)
        atomic = materialize.atomic

        def write_and_add_file(state, value):
            atomic(state, value)
            if state.name == 'journal.json':
                added.parent.mkdir()
                added.write_bytes(assets[path][0])
                added.chmod(assets[path][1])

        with patch.dict(os.environ, self.env), patch.object(materialize, 'atomic', write_and_add_file):
            with self.assertRaises(FileExistsError):
                materialize.prepare(root, 'fixture', preview['preview_digest'], 'local-only', None)
        self.assertEqual(added.read_bytes(), assets[path][0])
        self.assertEqual(snapshot(root), {path: assets[path]})
        self.assertEqual(os.readlink(alias), '../.agents/skills')

    def test_project_policy_is_a_restriction(self):
        agents = self.project / 'AGENTS.md'
        self.set_mode('project', 'speckit', '--project', self.project)
        agents.write_text('planning_policy: native\n')
        self.assertIn('Project policy requires native', self.resolve(ok=False))
        self.assertIn('Project policy requires native', self.preview(ok=False))
        agents.write_text('Never use Spec Kit in this repository.\n')
        self.preview(ok=False)
        agents.write_text('Use local delivery. Never publish.\n')
        preview = self.preview()
        self.assertIn('policy review required', self.prepare(preview, ok=False))
        preview = self.preview()
        self.prepare(preview, '--policy-review', preview['policy']['digest'])
        self.assertEqual(agents.read_text(), 'Use local delivery. Never publish.\n')

    def test_changed_policy_invalidates_preview(self):
        p = self.preview()
        (self.project / 'AGENTS.md').write_text('Review all project writes.\n')
        self.assertIn('Preview changed', self.prepare(p, ok=False))

    def test_changed_vendor_fails_offline(self):
        self.copy_distribution()
        p = self.cli.parent.parent / 'vendor/spec-kit/1.2.4/templates/spec-template.md'
        p.write_text('corrupted')
        self.assertIn('digest mismatch', self.preview(ok=False))
        self.assertEqual(snapshot(self.project), {})

    def copy_distribution(self):
        dest = self.base / 'arbitrary renamed distribution'
        for part in ('bin', 'planning/lib', 'planning/core', 'vendor'):
            shutil.copytree(ROOT / part, dest / part)
        shutil.copyfile(ROOT / 'planning/pin.json', dest / 'planning/pin.json')
        self.cli = dest / 'bin/fm-extension'

    def test_failed_probe_restores_exact_project(self):
        self.copy_distribution()
        root = self.cli.parent.parent
        helper = root / 'planning/core/core.py'
        helper.write_text('raise SystemExit(7)\n')
        pin_path = root / 'planning/pin.json'
        pin = json.loads(pin_path.read_text())
        sha = lambda b: hashlib.sha256(b).hexdigest()
        pin['helpers']['core.py'] = sha(helper.read_bytes())
        pin.pop('digest')
        pin['digest'] = sha(json.dumps(pin, sort_keys=True).encode())
        pin_path.write_text(json.dumps(pin))
        (self.project / 'owned.txt').write_text('keep')
        before = snapshot(self.project)
        self.set_mode('project', 'speckit', '--project', self.project)
        self.assertIn('probe failed', self.prepare(ok=False))
        self.assertEqual(snapshot(self.project), before)
        status = self.run_cli('planning', 'status')
        self.assertEqual(status['project_exceptions'][0]['state'], 'failed')

    def test_project_lock_rejects_concurrent_preparation(self):
        self.set_mode('project', 'speckit', '--project', self.project)
        key = self.resolve()['project_id']
        p = self.preview()
        state = self.base / 'xdg/fm-planning/projects' / key
        state.mkdir(parents=True)
        with (state / 'state.lock').open('w') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            self.assertIn('busy', self.prepare(p, ok=False))
        self.assertEqual(snapshot(self.project), {})

    def test_language_and_no_network_environment(self):
        self.set_mode('home', 'native', '--language', 'es')
        self.assertEqual(self.resolve()['language'], 'es')
        self.assertIn('completada', self.run_cli('planning', 'status')['message'])
        self.env.update(HTTPS_PROXY='http://proxy.invalid', HTTP_PROXY='http://proxy.invalid')
        self.prepare()

    def test_two_project_roots_and_homes_are_independent(self):
        other = self.base / 'worktree'
        other.mkdir()
        self.set_mode('project', 'speckit', '--project', self.project)
        self.set_mode('project', 'native', '--project', other)
        self.assertNotEqual(self.resolve()['project_id'], self.run_cli('planning', 'resolve', '--project', other)['project_id'])
        self.assertEqual(self.run_cli('planning', 'resolve', '--project', self.project, '--home', self.other_home)['mode'], 'native')
        self.prepare()
        self.assertEqual(snapshot(other), {})

    def test_interrupted_journal_rollback(self):
        self.prepare()
        key = self.resolve()['project_id']
        state = self.base / 'xdg/fm-planning/projects' / key
        shutil.copyfile(state / 'backup.json', state / 'journal.json')
        self.assertIn('journal', self.run_cli('speckit', 'verify', '--project', self.project, ok=False))
        self.run_cli('speckit', 'rollback', '--project', self.project)
        self.assertEqual(snapshot(self.project), {})

    def test_invalid_journal_does_not_remove_owned_files(self):
        self.prepare()
        key = self.resolve()['project_id']
        state = self.base / 'xdg/fm-planning/projects' / key
        data = json.loads((state / 'backup.json').read_text())
        data['created_dirs'].append('../outside')
        (state / 'backup.json').write_text(json.dumps(data))
        before = snapshot(self.project)
        self.assertIn('Invalid rollback', self.run_cli('speckit', 'rollback', '--project', self.project, ok=False))
        self.assertEqual(snapshot(self.project), before)

    def test_frozen_provenance_language_and_bad_duplicate(self):
        self.set_mode('home', 'speckit', '--language', 'es')
        initial = self.resolve()
        brief = self.base / 'durable brief'
        brief.write_text(initial['brief_lines'] + '\n')
        self.set_mode('home', 'native', '--language', 'en')
        resumed = self.resolve('--brief', brief)
        self.assertEqual(resumed['origin'], initial['origin'])
        self.assertEqual(resumed['language'], 'es')
        self.assertEqual(resumed['core'], initial['core'])
        brief.write_text('planning_mode: native\nplanning_mode: invalid extra words\n')
        self.assertIn('exactly one', self.resolve('--brief', brief, ok=False))

    def test_preparation_never_changes_git_or_project_instructions(self):
        git = self.project / '.git'
        git.mkdir()
        head = git / 'HEAD'
        head.write_text('ref: refs/heads/fixture\n')
        agents = self.project / 'AGENTS.md'
        agents.write_text('Keep current Git state.\n')
        p = self.preview()
        self.prepare(p, '--policy-review', p['policy']['digest'])
        self.assertEqual(head.read_text(), 'ref: refs/heads/fixture\n')
        self.assertEqual(agents.read_text(), 'Keep current Git state.\n')
        self.assertFalse((self.project / '.specify/feature.json').exists())

    def test_feature_helper_rejects_escape_and_missing_selection(self):
        self.prepare()
        helper = self.project / '.specify/scripts/python/core.py'
        for selection, persist in ((str(self.base / 'outside-feature'), '1'), ('specs/example', '0')):
            env = dict(self.env, SPECIFY_FEATURE_DIRECTORY=selection, SPECIFY_FEATURE_NO_PERSIST=persist)
            p = subprocess.run(['python3', str(helper), 'specify', '--json'], env=env,
                               text=True, capture_output=True, timeout=10)
            self.assertNotEqual(p.returncode, 0)
        self.assertFalse((self.base / 'outside-feature').exists())
        self.assertFalse((self.project / 'specs/example').exists())


if __name__ == '__main__':
    unittest.main()
