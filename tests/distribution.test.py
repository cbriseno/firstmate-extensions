"""Installation portability and ownership protection, using temporary private homes."""
import json
import contextlib
import importlib.util
import io
from types import SimpleNamespace
from unittest import mock
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DistributionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='extension-distribution-')
        self.root = Path(self.tmp.name).resolve()
        self.clone = self.root / 'arbitrary clone with spaces'
        shutil.copytree(ROOT, self.clone, ignore=shutil.ignore_patterns('.git', '__pycache__'))
        self.home = self.root / 'user'
        self.home.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('FM_', 'CODEX_', 'CLAUDE_', 'XDG_'))}
        self.env.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / '.config'),
                        XDG_DATA_HOME=str(self.home / '.local/share'), PYTHONDONTWRITEBYTECODE='1')
        self.installed = self.home / '.local/share/firstmate-extensions/runtime'

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, source=None, code=0, platform=None):
        command = [sys.executable]
        if platform:
            command += ['-c', 'import runpy, sys; sys.platform = sys.argv.pop(1); '
                        'sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name="__main__")', platform]
        result = subprocess.run(command + [str((source or self.clone) / 'bin/fm-extension'), *args],
                                env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def test_renamed_source_installed_entry_and_restore(self):
        original = self.home / '.codex/skills/firstmate-planning/SKILL.md'
        original.parent.mkdir(parents=True)
        original.write_text('Original user skill\n')
        self.run_cli('install', '--language', 'es')
        self.run_cli('install', '--language', 'es')
        renamed = self.root / 'another checkout name'
        self.clone.rename(renamed)
        self.clone = renamed
        self.assertTrue(original.is_file())
        result = self.run_cli('planning', 'status', source=self.installed)
        self.assertEqual(json.loads(result.stdout)['language'], 'es')
        skill_cli = original.parent / 'scripts/fm-extension'
        result = subprocess.run([sys.executable, str(skill_cli), 'planning', 'status'], env=self.env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.run_cli('doctor', source=self.installed)
        self.run_cli('uninstall', source=self.installed)
        self.assertEqual(original.read_text(), 'Original user skill\n')
        self.assertFalse(self.installed.exists())
        self.run_cli('install')
        self.run_cli('uninstall')

    def test_install_upgrades_a_known_runtime_in_place(self):
        self.run_cli('install', '--language', 'es')
        notice = self.clone / 'NOTICE'
        notice.write_text(notice.read_text() + 'Newer release\n')
        # A file copied by hand from the newer source is still a known version.
        relay = 'context-relay-lite/supervisor.md'
        (self.clone / relay).write_text((self.clone / relay).read_text() + 'Newer relay\n')
        shutil.copyfile(self.clone / relay, self.installed / relay)
        result = self.run_cli('install')
        self.assertIn('Upgraded the installed runtime', result.stdout)
        self.assertEqual((self.installed / 'NOTICE').read_text(), notice.read_text())
        record = json.loads((self.installed / 'installation.json').read_text())
        self.assertEqual(record['source_root'], str(self.clone))
        self.run_cli('doctor')
        status = self.run_cli('planning', 'status', source=self.installed)
        self.assertEqual(json.loads(status.stdout)['language'], 'es', 'an upgrade reset the planning language')
        self.assertNotIn('Upgraded', self.run_cli('install').stdout)
        (self.installed / 'NOTICE').write_text('Local edit\n')
        notice.write_text(notice.read_text() + 'Another release\n')
        result = self.run_cli('install', code=2)
        self.assertIn('unmanaged or changed', result.stderr)
        self.assertEqual((self.installed / 'NOTICE').read_text(), 'Local edit\n')

    def test_modified_runtime_refuses_removal(self):
        self.run_cli('install')
        (self.installed / 'NOTICE').write_text('Modified by user\n')
        result = self.run_cli('doctor', code=2)
        self.assertIn('Installed runtime changed', result.stderr)
        result = self.run_cli('uninstall', code=2)
        self.assertIn('changed', result.stderr)
        self.assertTrue(self.installed.exists())

    def test_doctor_reports_drift_from_checkout_for_legacy_record(self):
        self.env.pop('XDG_DATA_HOME')
        self.run_cli('install')
        record = self.installed / 'installation.json'
        legacy = json.loads(record.read_text())
        legacy.pop('source_root', None)
        record.write_text(json.dumps(legacy))
        relay_check = self.clone / 'context-relay-lite/relay-check'
        relay_check.write_text('Updated checker in the checkout\n')

        result = json.loads(self.run_cli('doctor').stdout)
        self.assertTrue(result['installed'])
        self.assertTrue(result['ok'])
        self.assertIn('Installed runtime differs from the source checkout', result['warnings'])
        comparison = result['runtime_comparison']
        self.assertEqual(comparison['status'], 'drifted')
        self.assertEqual(comparison['code'], 'installed_runtime_drift')
        self.assertEqual(comparison['source'], str(self.clone.resolve()))
        self.assertEqual(list(comparison['changes']), ['context-relay-lite/relay-check'])
        self.assertNotEqual(comparison['changes']['context-relay-lite/relay-check']['installed'],
                            comparison['changes']['context-relay-lite/relay-check']['source'])
        installed = json.loads(self.run_cli('doctor', source=self.installed).stdout)
        self.assertTrue(installed['installed'])
        self.assertEqual(installed['runtime_comparison'], {'status': 'source_unavailable'})
        other_runtime = self.root / 'other installed runtime'
        shutil.copytree(self.installed, other_runtime)
        other = json.loads(self.run_cli('doctor', source=other_runtime).stdout)
        self.assertEqual(other['runtime_comparison'], {'status': 'source_unavailable'})
        self.assertEqual(record.read_text(), json.dumps(legacy))

    def test_installed_doctor_tracks_source_and_distribution_inventory(self):
        before_install = json.loads(self.run_cli('doctor').stdout)
        self.assertFalse(before_install['installed'])
        self.assertEqual(before_install['runtime_comparison'], {'status': 'not_installed'})
        self.run_cli('install')

        def compare():
            result = json.loads(self.run_cli('doctor', source=self.installed).stdout)
            self.assertTrue(result['installed'])
            return result['runtime_comparison']

        self.assertEqual(compare()['status'], 'current')
        (self.clone / 'README.md').write_text('Not part of the distribution\n')
        (self.clone / 'planning/tests/undistributed.py').touch()
        cache = self.clone / 'planning/__pycache__'
        cache.mkdir()
        (cache / 'undistributed.pyc').touch()
        self.assertEqual(compare()['status'], 'current')
        self.run_cli('install')

        (self.clone / 'NOTICE').unlink()
        added = self.clone / 'planning/added-file'
        added.write_text('New distributed file\n')
        comparison = compare()
        self.assertEqual(comparison['status'], 'drifted')
        self.assertEqual(list(comparison['changes']), ['NOTICE', 'planning/added-file'])
        self.assertIsNone(comparison['changes']['NOTICE']['source'])
        self.assertIsNone(comparison['changes']['planning/added-file']['installed'])
        self.assertEqual(compare()['fingerprint'], comparison['fingerprint'])
        added.write_text('New contents on the same path\n')
        self.assertNotEqual(compare()['fingerprint'], comparison['fingerprint'])
        self.run_cli('install', code=2)

        renamed = self.root / 'renamed checkout'
        self.clone.rename(renamed)
        self.assertEqual(compare(), {'status': 'source_unavailable'})
        self.clone.mkdir()
        self.assertEqual(compare(), {'status': 'source_unavailable'})
        result = json.loads(self.run_cli('doctor', source=renamed).stdout)
        self.assertEqual(result['runtime_comparison'], {'status': 'source_unavailable'})

    def test_macos_doctor_reports_comparison_alongside_platform_warnings(self):
        data = self.root / 'custom data path'
        self.env['XDG_DATA_HOME'] = str(data)
        self.installed = data / 'firstmate-extensions/runtime'
        self.run_cli('install')
        for status in ('current', 'drifted', 'source_unavailable'):
            with self.subTest(status=status):
                result = json.loads(self.run_cli('doctor', source=self.installed, platform='darwin').stdout)
                self.assertTrue(result['installed'])
                self.assertEqual(result['runtime_comparison']['status'], status)
                self.assertIn('macOS acceptance has not been recorded', result['warnings'])
                if status == 'current':
                    (self.clone / 'NOTICE').write_text('Changed checkout content\n')
                elif status == 'drifted':
                    self.clone.rename(self.root / 'moved checkout')

    def test_missing_firstmate_refuses_before_writes(self):
        invalid = self.root / 'missing home'
        result = self.run_cli('install', '--home', str(invalid), code=2)
        self.assertIn('Firstmate', result.stderr)
        self.assertFalse(self.installed.exists())


class DoctorPlatformTest(unittest.TestCase):
    def test_platform_diagnostics_and_explicit_relay_requirement(self):
        spec = importlib.util.spec_from_file_location('distribution_test_subject', ROOT / 'bin/distribution.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        args = SimpleNamespace(home=None, require_relay=False, language='en')
        for platform, expected, warning in [('linux', 'accepted baseline', False),
                                             ('darwin', 'supported by design; macOS acceptance unverified', True),
                                             ('freebsd', 'unverified', True)]:
            with self.subTest(platform=platform), mock.patch.object(module.sys, 'platform', platform), \
                 mock.patch.object(module, 'home_problems', return_value=[]), \
                 mock.patch.object(module.shutil, 'which', return_value='/available'), \
                 mock.patch.object(module, 'runtime', return_value=Path('/nonexistent-runtime')), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(module.doctor(args), 0)
                result = json.loads(output.getvalue())
                self.assertEqual(result['platform'], expected)
                self.assertEqual(bool(result['warnings']), warning)
                self.assertEqual(result['relay'], 'unavailable' if platform == 'freebsd' else 'prerequisites present')
                if platform == 'freebsd':
                    self.assertEqual(result['relay_diagnostic']['code'], 'unsupported_platform')
                    args.require_relay = True
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(module.doctor(args), 2)
                    args.require_relay = False
                else:
                    self.assertIsNone(result['relay_diagnostic'])
                    args.require_relay = True
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(module.doctor(args), 0)
                    args.require_relay = False
                for name in ('python', 'bash', 'git', 'ps', 'firstmate', 'herdr', 'codex', 'claude'):
                    self.assertIn('version', result['tools'][name])
                    self.assertIn('category', result['tools'][name])


if __name__ == '__main__':
    unittest.main()
