"""Dependency checks must work before setup and distinguish releases from revisions."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'nix'))
import check_updates as deps


class DependencyChecks(unittest.TestCase):
    def check(self, *args):
        output = io.StringIO()
        with patch.object(sys, 'argv', ['check-deps', '--json', *args]), redirect_stdout(output):
            status = deps.main()
        return status, {row['name']: row for row in json.loads(output.getvalue())}

    def test_offline_uses_only_source_declarations(self):
        with patch.dict(os.environ, PROJECT_NIX_ENVIRONMENT='/missing'), \
                patch.object(deps, 'urlopen', side_effect=AssertionError), \
                patch.object(deps.subprocess, 'Popen', side_effect=AssertionError):
            status, rows = self.check('--offline')
        self.assertEqual(status, 0, rows)
        self.assertEqual(rows['practrand']['status'], 'held')
        self.assertIn('nixpkgs', rows)
        self.assertFalse(any('latest' in row for row in rows.values()))

    def test_invalid_lock_stops_before_discovery(self):
        read = deps.inputs(False)
        lock = json.loads(read('flake.lock'))
        lock['nodes']['nixpkgs']['locked']['rev'] = '0' * 40
        with patch.object(deps, 'inputs', return_value=lambda name:
                          json.dumps(lock) if name == 'flake.lock' else read(name)), \
                patch.object(deps, 'urlopen', side_effect=AssertionError):
            status, rows = self.check()
        self.assertEqual(status, 2)
        self.assertIn('flake.lock', rows['declarations']['error'])

    def test_active_nix_cannot_substitute_another_catalog(self):
        pins = deps.pins(deps.inputs(False))
        llvm = 'llvmorg-' + pins['llvm'].split('_')[-1] + '.1.0'
        selected = [{'name': name, 'current': pins[name]} for name in ('nixpkgs', 'zig')]
        selected.append({'name': 'llvm', 'current': llvm})
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / 'share/dependency-updates.json'
            manifest.parent.mkdir()
            manifest.write_text(json.dumps({'schema': 1, 'dependencies': selected}))
            self.assertEqual(deps.selected_llvm(directory, pins), llvm)
            pins['nixpkgs'] = '0' * 40
            with self.assertRaisesRegex(ValueError, 'Nix manifest'):
                deps.selected_llvm(directory, pins)

    def test_formula_rebuilds_are_independent_and_ordered_numerically(self):
        pins = {'homebrew/llvm': ('23.1.8', 0), 'homebrew/lld': ('23.1.8', 0),
                'homebrew/python@3.15': ('3.15.3', 9)}
        revisions = {'llvm': 0, 'lld': 1, 'python@3.15': 10}

        def source(url, timeout):
            formula = url.removeprefix('https://formulae.brew.sh/api/formula/').removesuffix('.json')
            version, _ = pins['homebrew/' + formula]
            data = {'versions': {'stable': version}, 'revision': revisions[formula]}
            return io.BytesIO(json.dumps(data).encode())

        with patch.dict(os.environ, {}, clear=True), patch.object(deps, 'pins', return_value=pins), \
                patch.object(deps, 'urlopen', source):
            status, rows = self.check()
            self.assertEqual(status, 0, rows)
            self.assertEqual(rows['homebrew/llvm']['status'], 'current')
            lld = rows['homebrew/lld']
            self.assertEqual((lld['status'], lld['current_revision'], lld['latest_revision']), ('held', 0, 1))
            self.assertIn('Odin', lld['reason'])
            self.assertEqual(rows['homebrew/python@3.15']['status'], 'newer')
            revisions.update(llvm=True, lld=0)
            status, rows = self.check()
            self.assertEqual(status, 2)
            self.assertEqual(rows['homebrew/llvm']['status'], 'error')
            self.assertEqual(rows['homebrew/lld']['status'], 'current')

    def test_stable_releases_and_independent_lookup_failures(self):
        def source(url, timeout):
            if 'ziglang.org' in url:
                return io.BytesIO(b'{"0.9.0": {}, "0.10.0": {}, "0.11.0-dev": {}, "master": {}}')
            if url == deps.NIXPKGS:
                return io.BytesIO(b'f' * 40)
            raise OSError('unavailable')

        with patch.dict(os.environ, {}, clear=True), patch.object(deps, 'urlopen', source):
            status, rows = self.check()
            self.assertEqual(deps.report('zig', '0.9.0', False)['status'], 'newer')
            self.assertEqual(deps.report('zig', '0.11.0', False)['status'], 'different')
        self.assertEqual(status, 2)
        self.assertEqual(rows['zig']['latest'], '0.10.0')
        self.assertEqual(rows['nixpkgs']['status'], 'different')
        self.assertEqual(rows['homebrew/lld']['status'], 'error')
