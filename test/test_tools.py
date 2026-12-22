"""Check captured job inputs and failure isolation without running a battery."""
import hashlib
from contextlib import redirect_stderr
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tool'))
from job_runtime import retain_environment, snapshot
from upstream_data import integer
import benchmark_optimizations as benchmark
import vulkan_run
import zig_run
from acquire_reference import build_source, ensure


class Tools(unittest.TestCase):
    def test_native_cpu_cannot_select_another_profile_or_retain_work(self):
        with patch.dict(os.environ, {
            'PROJECT_ROOT': str(zig_run.ROOT),
            'PROJECT_NATIVE_PROFILE': 'practrand-zig',
            'PROJECT_NATIVE_ENVIRONMENT': '/compiler',
            'PRACTRAND_SOURCE': '/source',
        }, clear=True), patch('job_runtime.shutil.which', return_value='/compiler/zig'):
            self.assertTrue(zig_run.native_cpu())
            zig_run.check_native_build(['build', 'test-zig', 'test-fpf64', '-j2'])
            zig_run.check_native_build(['build', 'test', '-Dmetal=true', '-Doptimize=ReleaseFast'])
            for arg in ('-Dvulkan=true', '-Dvulkan-sdk=/elsewhere', '-Dtarget=x86_64-linux',
                        '--prefix=/other', '--'):
                with self.subTest(arg=arg), self.assertRaises(SystemExit):
                    zig_run.check_native_build(['build', arg])
            with self.assertRaises(SystemExit):
                ensure()
            with self.assertRaises(SystemExit):
                zig_run.active_environment()
            for key, value in [('PROJECT_NATIVE_PROFILE', 'tools'), ('PROJECT_ROOT', '/elsewhere'),
                               ('PROJECT_NIX_ENVIRONMENT', '/nix'), ('PRACTRAND_SOURCE', 'relative')]:
                with self.subTest(key=key), patch.dict(os.environ, {key: value}), self.assertRaises(SystemExit):
                    zig_run.native_cpu()

    def test_zig_runner_keeps_build_options_before_runtime_separator(self):
        for prefix in ([], ['--prefix', '/chosen/install']):
            with self.subTest(prefix=prefix), \
                    patch.dict(os.environ, {'PROJECT_NIX_ENVIRONMENT': '/recorded/environment',
                                            'PRACTRAND_ZIG_VERSION': 'locked'}, clear=True), \
                    patch.object(sys, 'argv', ['zig_run.py', 'build', 'run', *prefix,
                                              '--', '--prefix', 'program-value']), \
                    patch('zig_run.subprocess.check_output', return_value='locked\n'), \
                    patch('zig_run.subprocess.run') as run:
                run.return_value.returncode = 7
                self.assertEqual(zig_run.main(), 7)
                command = run.call_args.args[0]
                boundary = command.index('--')
                self.assertEqual(command[boundary + 1:], ['--prefix', 'program-value'])
                cache = Path(command[command.index('--cache-dir') + 1])
                self.assertLess(command.index('--cache-dir'), boundary)
                self.assertEqual(command[command.index('--prefix') + 1],
                                 '/chosen/install' if prefix else str(zig_run.ROOT / '.work/install'))
                self.assertFalse(cache.parent.exists())

    def test_reference_view_is_pinned_rooted_and_reuses_the_declared_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'immutable-source'
            source.mkdir()
            archive = root / 'immutable-archive'
            archive.touch()
            def register(command, **options):
                self.assertIn('--no-update-lock-file', command)
                targets = {'source.drv^out': source, 'archive.drv^out': archive}
                Path(command[command.index('--out-link') + 1]).symlink_to(targets[command[-1]])
            with patch.dict(os.environ, {}, clear=True), patch('acquire_reference.active_environment'), \
                    patch('acquire_reference.platform.machine', return_value='arm64'), \
                    patch('acquire_reference.platform.system', return_value='Darwin'), \
                    patch('acquire_reference.subprocess.check_output',
                          return_value=json.dumps([[str(source), 'source.drv'], [str(archive), 'archive.drv']])) as evaluate, \
                    patch('acquire_reference.subprocess.run', side_effect=register):
                view = ensure(root)
                self.assertEqual(view.resolve(), source.resolve())
                self.assertEqual(view.with_suffix('.zip').resolve(), archive.resolve())
                evaluate.assert_called_once()
                self.assertIn('packages.aarch64-darwin.practrand-source', evaluate.call_args.args[0])

    def test_reference_acquisition_preserves_foreign_or_mutable_source_views(self):
        for symlink in (False, True):
            with self.subTest(symlink=symlink), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                view = root / '.local/vendor/PractRand'
                view.parent.mkdir(parents=True)
                foreign = root / 'foreign-source'
                foreign.mkdir()
                (foreign / 'precious.cpp').write_text('retained source')
                if symlink:
                    view.symlink_to(foreign)
                else:
                    view.mkdir()
                    (view / 'precious.cpp').write_text('retained source')
                with patch.dict(os.environ, {}, clear=True), patch('acquire_reference.active_environment'), \
                        patch('acquire_reference.platform.machine', return_value='arm64'), \
                        patch('acquire_reference.platform.system', return_value='Darwin'), \
                        patch('acquire_reference.subprocess.check_output',
                              return_value='[["/expected", "source.drv"], ["/archive", "archive.drv"]]'), \
                        patch('acquire_reference.subprocess.run') as build:
                    with self.assertRaises(RuntimeError):
                        ensure(root)
                    self.assertEqual((view / 'precious.cpp').read_text(), 'retained source')
                    build.assert_not_called()

    def test_vulkan_environment_is_selected_only_for_enabled_build_options(self):
        for arguments, selected in (
                (['build', 'test'], False),
                (['build', '-Dmetal=true'], False),
                (['build', '-Dvulkan=false'], False),
                (['build', '-Dvulkan=true'], True),
                (['build', '-Dvulkan'], True),
                (['build', '-Dvulkan=true', '-Dvulkan=false'], False),
                (['build', '-Dvulkan=false', '-Dvulkan=true'], True),
                (['build', 'run', '--', '-Dvulkan=true'], False),
                (['build', '-Dvulkan=true', '--', '-Dvulkan=false'], True),
                (['build', '-Dvulkan=true', '-Dvulkan-sdk=/recorded/sdk'], False)):
            with self.subTest(arguments=arguments):
                self.assertEqual(vulkan_run.required(arguments), selected)

    def test_existing_vulkan_environment_is_not_reselected(self):
        with patch.dict(os.environ, {'PROJECT_NIX_ENVIRONMENT': '/recorded/environment',
                                     'VULKAN_SDK': '/recorded/sdk'}, clear=True), \
                patch('vulkan_run.subprocess.run') as run:
            run.return_value.returncode = 7
            self.assertEqual(vulkan_run.run(['recorded-program', 'argument']), 7)
            run.assert_called_once_with(['recorded-program', 'argument'], cwd=vulkan_run.ROOT)

    def test_optional_vulkan_run_uses_canonical_profile_and_command_status(self):
        with patch.dict(os.environ, {'PROJECT_NIX_ENVIRONMENT': '/recorded/cpu',
                                     'VULKAN_SDK': ''}, clear=True), \
                patch('vulkan_run.subprocess.run') as run:
            run.return_value.returncode = 7
            self.assertEqual(vulkan_run.run(['tester', 'argument']), 7)
            run.assert_called_once_with([
                str(vulkan_run.ROOT / 'tool/dev'), '--profile', 'vulkan',
                'tester', 'argument',
            ], cwd=vulkan_run.ROOT)

    def test_retained_job_registers_its_environment_without_replacing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            environment, job = root / 'environment', root / 'job'
            environment.mkdir()
            job.mkdir()
            (job / 'capture.txt').write_text('retained result')
            def register(command, **options):
                link = Path(command[1])
                if not link.is_symlink():
                    link.symlink_to(environment)
            with patch.dict(os.environ, {'PROJECT_NIX_ENVIRONMENT': str(environment)}, clear=True), \
                    patch('job_runtime.subprocess.run', side_effect=register) as run:
                record = retain_environment(job)
                self.assertEqual(retain_environment(job), record)
                self.assertEqual(run.call_count, 1)
            self.assertEqual((job / 'nix-environment').resolve(), environment)
            self.assertEqual((job / 'capture.txt').read_text(), 'retained result')

    def test_retained_job_rejects_environment_rebinding_and_file_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            old, new = root / 'old', root / 'new'
            old.mkdir()
            new.mkdir()
            link = root / 'nix-environment'
            link.symlink_to(old)
            with patch.dict(os.environ, {'PROJECT_NIX_ENVIRONMENT': str(new)}, clear=True), \
                    patch('job_runtime.subprocess.run') as run:
                with self.assertRaisesRegex(ValueError, 'different Nix environment'):
                    retain_environment(root)
                self.assertEqual(link.resolve(), old)
                link.unlink()
                link.write_text('original file')
                with self.assertRaisesRegex(ValueError, 'replace an existing file'):
                    retain_environment(root)
                self.assertEqual(link.read_text(), 'original file')
                run.assert_not_called()

    def test_native_job_rejects_changed_tools_and_foreign_roots(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {'PROJECT_NATIVE_PROFILE': 'practrand-dev'}, clear=True), \
                patch('job_runtime.active_environment', return_value='{"tool": "first"}') as provider:
            job = Path(tmp)
            link = job / 'nix-environment'
            link.symlink_to(job / 'missing')
            with self.assertRaises(ValueError):
                retain_environment(job)
            manifest = job / 'native-environment.json'
            self.assertFalse(manifest.exists())
            link.unlink()
            self.assertEqual(retain_environment(job), {'tool': 'first'})
            self.assertEqual(retain_environment(job), {'tool': 'first'})
            provider.return_value = '{"tool": "changed"}'
            with self.assertRaises(ValueError):
                retain_environment(job)
            self.assertEqual(json.loads(manifest.read_text()), {'tool': 'first'})

    def test_private_instrumentation_accepts_maintained_entry_point(self):
        self.assertIn('@timing', benchmark.instrument(Path('src/main.zig').read_text()))

    def test_benchmark_requires_a_fresh_name_before_building_or_replacing_results(self):
        for previous in ('trial-runtime.json', 'trial-sfc16.txt', 'trial-nix', 'trial-native'):
            with self.subTest(previous=previous), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                existing = root / previous
                if previous in ('trial-nix', 'trial-native'):
                    existing.mkdir()
                else:
                    existing.write_text('previous run')
                with patch.object(sys, 'argv', ['benchmark', '--name', 'trial', '--output', directory]), \
                        patch.object(benchmark, 'retain_environment') as retain, \
                        patch.object(benchmark, 'build') as build, redirect_stderr(io.StringIO()) as error:
                    with self.assertRaises(SystemExit) as exit_status:
                        benchmark.main()
                self.assertEqual(exit_status.exception.code, 2)
                self.assertIn('fresh --name', error.getvalue())
                retain.assert_not_called()
                build.assert_not_called()
                self.assertEqual(list(root.iterdir()), [existing])
                if existing.is_file():
                    self.assertEqual(existing.read_text(), 'previous run')

    def test_private_build_rejects_stale_modules_without_changing_previous_sources(self):
        Path('.work').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='.work') as directory:
            root = Path(directory)
            source, private = root / 'source', root / 'private'
            source.mkdir()
            main = source / 'main.zig'
            main.write_text('const removed = @import("removed.zig");')
            module = source / 'removed.zig'
            module.write_text('pub const value = 1;')
            with patch.object(benchmark, 'instrument', side_effect=lambda text: text), \
                    patch.object(benchmark.subprocess, 'run') as compile:
                benchmark.build(source, private)
                # Healthy reuse accepts the helper's own generated source.
                benchmark.build(source, private)
                self.assertEqual(compile.call_count, 2)
                previous = {path.name: path.read_bytes() for path in private.glob('*.zig')}
                module.unlink()
                main.write_text('const removed = @import("removed.zig"); // changed source')
                with self.assertRaisesRegex(ValueError, 'fresh private build directory.*removed.zig'):
                    benchmark.build(source, private)
                self.assertEqual(compile.call_count, 2)
                self.assertEqual({path.name: path.read_bytes() for path in private.glob('*.zig')}, previous)

    def test_snapshot_survives_replacement_of_original(self):
        Path('.work').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='.work') as directory:
            root = Path(directory)
            source = root / 'tester'
            source.write_bytes(b'first build')
            source.chmod(0o755)
            paths, manifest = snapshot({'tester': source}, root / 'runtime')
            replacement = root / 'replacement'
            replacement.write_bytes(b'new build')
            replacement.replace(source)
            self.assertEqual(paths['tester'].read_bytes(), b'first build')
            self.assertTrue(paths['tester'].stat().st_mode & 0o111)
            self.assertEqual(manifest['tester']['sha256'], hashlib.sha256(b'first build').hexdigest())

    def test_rejected_permutation_data_preserves_both_generated_files(self):
        Path('.work').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='.work') as directory:
            root = Path(directory)
            (root / 'tests_core.cpp').write_bytes((build_source() / 'src/tests_core.cpp').read_bytes())
            (root / 'tests_other.cpp').write_text('static const double _lperm16_ratio[] = {0.5};')
            calibration, permutation = root / 'calibration.zig', root / 'permutation.zig'
            calibration.write_text('old calibration')
            permutation.write_text('old permutation')
            result = subprocess.run([sys.executable, '-B', 'tool/import_calibration.py',
                                     str(root / 'tests_core.cpp'), '--output', str(calibration),
                                     '--permutation-output', str(permutation)], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(calibration.read_text(), 'old calibration')
            self.assertEqual(permutation.read_text(), 'old permutation')

    def test_upstream_integer_syntax_is_shared_and_restricted(self):
        self.assertEqual(integer('(1ULL << 20) + 3 * 4'), (1 << 20) + 12)
        with self.assertRaises(ValueError):
            integer('function_call()')

    def test_optimized_python_cannot_disable_numerical_comparison(self):
        Path('.work').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='.work') as directory:
            reference, rewrite = (Path(directory) / name for name in ('reference.tsv', 'rewrite.tsv'))
            reference.write_text('1\tBirthday\t2\t3\t0.5\n')
            for text, options, passed in (
                    ('1\tBirthday\t2\t3\t0.5\n', [], True),
                    ('1\tBirthday\t20\t3\t0.5\n', [], False),
                    ('2\tBirthday\t2\t3\t0.5\n', [], False),
                    ('1\tBirthday\tnan\t3\t0.5\n', ['--nonfinite'], False),
                    ('malformed\n', [], False),
                    ('', [], False)):
                with self.subTest(text=text):
                    rewrite.write_text(text)
                    result = subprocess.run([sys.executable, '-O', '-B', 'test/compare_values.py',
                                             *options, str(reference), str(rewrite)], capture_output=True)
                    self.assertEqual(result.returncode == 0, passed, result.stderr.decode())
                    if not passed:
                        self.assertNotIn(b'full-precision rows matched', result.stdout)

    def test_optimized_python_rejects_invalid_benchmark_timings(self):
        Path('.work').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='.work') as directory:
            root = Path(directory)
            tester = root / 'tester'
            code = ("import sys; from pathlib import Path; sys.path.insert(0, 'tool'); "
                    "from benchmark_optimizations import measure; "
                    "measure(Path(sys.argv[1]), [sys.executable, '-c', 'pass'], "
                    "8, 1, Path(sys.argv[2]))")
            valid = ['2.0', '0.5', '0.5', '0.5']
            cases = [(1, valid, True), (2, valid, False)]
            for column in range(4):
                for value in ('nan', 'inf', '-inf', '-1'):
                    timings = valid.copy()
                    timings[column] = value
                    cases.append((1, timings, False))
            cases.append((1, ['0', '0', '0', '0'], False))
            for case, (blocks, timings, passed) in enumerate(cases):
                with self.subTest(blocks=blocks, timings=timings):
                    tester.write_text('#!/usr/bin/env python3\n'
                                      "print('length= 1 kilobyte (2^10 bytes), time= 2 seconds')\n"
                                      f"print('@timing\\t{blocks}\\t{' '.join(timings)}')\n")
                    tester.chmod(0o755)
                    destination = root / f'trial-{case}'
                    result = subprocess.run([sys.executable, '-O', '-B', '-c', code,
                                             str(tester), str(destination)], capture_output=True)
                    self.assertEqual(result.returncode == 0, passed, result.stderr.decode())
                    self.assertEqual(destination.with_suffix('.json').exists(), passed)

    def test_numerical_comparison_requires_explicit_matching_nonfinite_values(self):
        Path('.work').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir='.work') as directory:
            reference, rewrite = (Path(directory) / name for name in ('reference.tsv', 'rewrite.tsv'))
            for value, other, allowed in (('inf', 'inf', True), ('-inf', '-inf', True),
                                          ('nan', 'nan', True), ('inf', '-inf', False),
                                          ('nan', 'inf', False), ('inf', '2', False)):
                reference.write_text(f'1\tBirthday\t{value}\t3\t0.5\n')
                rewrite.write_text(f'1\tBirthday\t{other}\t3\t0.5\n')
                for options in ([], ['--nonfinite']):
                    with self.subTest(value=value, other=other, options=options):
                        result = subprocess.run([sys.executable, '-O', '-B', 'test/compare_values.py',
                                                 *options, str(reference), str(rewrite)], capture_output=True)
                        self.assertEqual(result.returncode == 0, bool(options) and allowed,
                                         result.stderr.decode())


if __name__ == '__main__':
    unittest.main()
