#!/usr/bin/env python3
"""Offline launcher provenance and PractRand-specific bootstrap contracts."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LOCK = 'nix-project-dev.lock.json'
LAUNCHERS = ('scripts/dev', 'scripts/environment-exec.py')


class VendoredLauncher(unittest.TestCase):
    def test_locked_bytes_and_modes(self):
        lock = json.loads((ROOT / LOCK).read_text())
        self.assertEqual(set(lock), {'source', 'version', 'revision', 'sha256'})
        self.assertEqual(lock['source'], 'nix-project-dev')
        self.assertRegex(lock['version'], r'^\d+\.\d+\.\d+$')
        self.assertRegex(lock['revision'], r'^[0-9a-f]{40}$')
        self.assertEqual(set(lock['sha256']), set(LAUNCHERS))
        self.assertFalse((ROOT / 'scripts').is_symlink())
        for name in LAUNCHERS:
            with self.subTest(name=name):
                path = ROOT / name
                self.assertFalse(path.is_symlink())
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o755)
                self.assertRegex(lock['sha256'][name], r'^[0-9a-f]{64}$')
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), lock['sha256'][name])

    def test_lock_is_classified_for_public_source_exports(self):
        self.assertIn(LOCK, (ROOT / '.publication-files').read_text().splitlines())


class ProjectBootstrap(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='practrand-bootstrap-')
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.project = self.directory / 'source archive # with spaces'
        (self.project / 'scripts').mkdir(parents=True)
        for name in (*LAUNCHERS, 'scripts/retain-nix-environment', 'scripts/test-dev.py', LOCK):
            shutil.copy2(ROOT / name, self.project / name)
        (self.project / 'nix').mkdir()
        (self.project / 'nix/source-files').write_text('code\n')
        (self.project / 'flake.nix').write_text('{ /* synthetic */ }\n')
        (self.project / 'flake.lock').write_text('{"synthetic":true}\n')
        (self.project / 'code').mkdir()
        (self.project / 'code/input.txt').write_text('synthetic public source\n')
        self.environment = self.directory / 'immutable environment'
        (self.environment / 'share').mkdir(parents=True)
        (self.environment / 'bin').mkdir()
        (self.environment / 'bin/python3').symlink_to(sys.executable)
        shell = self.environment / 'bin/locked-shell'
        shell.write_text('#!/bin/sh\nset -eu\nIFS= read -r line\n'
                         'printf "%s\\n" "$PROJECT_ROOT" "$PROJECT_NIX_ENVIRONMENT" "$line"\n')
        shell.chmod(0o755)
        (self.environment / 'share/project-environment.json').write_text(json.dumps(
            {'schema': 1, 'variables': {'SHELL': str(shell)}, 'unset': []}))
        self.snapshot = self.directory / 'snapshot'
        self.arguments = self.directory / 'retention arguments'
        tools = self.directory / 'fake Nix'
        tools.mkdir()
        nix = tools / 'nix'
        nix.write_text('''#!/bin/sh
set -eu
if [ "${3:-}" = eval ]; then
    cp -R . "$TEST_SNAPSHOT"
    printf '%s\\n' 'synthetic evaluation'
    exit 0
fi
link=
for argument in "$@"; do
    if [ "${previous:-}" = --out-link ]; then link=$argument; fi
    previous=$argument
    last=$argument
done
case "$last" in
    path:.#vulkan-environment) cp -R . "$TEST_SNAPSHOT"; target=$TEST_ENVIRONMENT ;;
    /*) target=$last ;;
    *) exit 1 ;;
esac
ln -sfn "$target" "$link"
''')
        nix.chmod(0o755)
        store = tools / 'nix-store'
        store.write_text('#!/bin/sh\nset -eu\nprintf "%s\\n" "$@" > "$TEST_ARGUMENTS"\n'
                         '[ "$1" = --add-root ]\nln -s "$5" "$2"\n')
        store.chmod(0o755)
        self.exported = os.environ | {
            'PATH': str(tools) + ':/usr/bin:/bin:/usr/sbin:/sbin',
            'TEST_SNAPSHOT': str(self.snapshot), 'TEST_ARGUMENTS': str(self.arguments),
            'TEST_ENVIRONMENT': str(self.environment),
            'PROJECT_NIX_ENVIRONMENT': str(self.environment),
        }

    def launch(self, *arguments, **kw):
        return subprocess.run([str(self.project / 'scripts/dev'), *arguments],
                              env=self.exported, text=True, capture_output=True, timeout=10, **kw)

    def test_offline_contract_rejects_byte_and_mode_drift_without_git(self):
        def check():
            return subprocess.run([sys.executable, '-B', str(self.project / 'scripts/test-dev.py'),
                                   'VendoredLauncher.test_locked_bytes_and_modes'],
                                  text=True, capture_output=True, timeout=10)
        self.assertEqual(check().returncode, 0)
        launcher = self.project / 'scripts/dev'
        original = launcher.read_bytes()
        launcher.write_bytes(original + b'\n# synthetic drift\n')
        self.assertNotEqual(check().returncode, 0)
        launcher.write_bytes(original)
        launcher.chmod(0o644)
        self.assertNotEqual(check().returncode, 0)

    def test_active_private_instructions_and_lock_are_not_evaluation_inputs(self):
        (self.project / 'AGENTS.md').write_text('synthetic private instructions\n')
        for name in ('.private', '.local', '.vendor', '.work'):
            (self.project / name).mkdir()
            (self.project / name / 'private.txt').write_text('synthetic private data\n')
        # The provenance lock is tested offline, never required for activation.
        (self.project / LOCK).unlink()
        result = self.launch('--eval', 'packages.fixture.version', '--raw')
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ('AGENTS.md', '.private', '.local', '.vendor', '.work', LOCK):
            self.assertFalse((self.snapshot / name).exists(), name)
        self.assertEqual((self.snapshot / 'code/input.txt').read_text(), 'synthetic public source\n')

    def test_nested_private_directories_and_instructions_refuse_staging(self):
        for name in ('AGENTS.md', '.private', '.local', '.vendor'):
            with self.subTest(name=name):
                path = self.project / 'code' / name
                if name == 'AGENTS.md':
                    path.write_text('synthetic private instructions\n')
                else:
                    path.mkdir()
                    (path / 'private.txt').write_text('synthetic private data\n')
                result = self.launch('--eval', 'packages.fixture.version', '--raw')
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(self.snapshot.exists())
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()

    def test_optional_profile_shell_keeps_stdin_and_project_markers(self):
        result = self.launch('--profile', 'vulkan', input='kept stdin\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [str(self.project), str(self.environment), 'kept stdin'])
        self.assertEqual((self.project / '.work/nix/vulkan-environment').resolve(), self.environment)
        self.assertFalse((self.project / '.work/nix/environment').exists())

    def test_new_capture_retains_environment_without_replacing_existing_paths(self):
        link = self.directory / 'capture root'
        command = [str(self.project / 'scripts/retain-nix-environment'), str(link)]
        def retain():
            return subprocess.run(command, env=self.exported, text=True, capture_output=True, timeout=10)
        result = retain()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(link.resolve(), self.environment)
        self.assertEqual(self.arguments.read_text().splitlines(),
                         ['--add-root', str(link), '--indirect', '--realise', str(self.environment)])
        result = retain()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(link.resolve(), self.environment)
        link.unlink()
        for existing in ('dangling link', 'file', 'directory'):
            with self.subTest(existing=existing):
                if existing == 'dangling link':
                    link.symlink_to(self.directory / 'missing')
                elif existing == 'file':
                    link.write_text('preserved file\n')
                else:
                    link.mkdir()
                result = retain()
                self.assertEqual(result.returncode, 2)
                if existing == 'dangling link':
                    self.assertTrue(link.is_symlink())
                    self.assertEqual(os.readlink(link), str(self.directory / 'missing'))
                    link.unlink()
                elif existing == 'file':
                    self.assertEqual(link.read_text(), 'preserved file\n')
                    link.unlink()
                else:
                    self.assertTrue(link.is_dir())
                    link.rmdir()



if __name__ == '__main__':
    unittest.main()
