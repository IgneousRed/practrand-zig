"""Run a Zig build or test with a private cache, removing it even on failure."""
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile

from job_runtime import DEFAULT_INSTALL, active_environment, native_cpu
import vulkan_run

ROOT = Path(__file__).resolve().parents[1]
LLVM_VERSION = '23.1.8'


def check_native_build(arguments):
    # Keep explicit SDK selection, cross builds and retained work on tool/dev.
    if (not arguments or arguments[0] != 'build' or 'VULKAN_SDK' in os.environ
            or any(not re.fullmatch(
                r'install|check|test(?:-\w+)?|numerical-probe|-Dmetal(?:-fpf)?=(?:true|false)'
                r'|--summary|all|new|failures|none|-j[1-9][0-9]*'
                r'|-Doptimize=(?:Debug|ReleaseFast|ReleaseSafe|ReleaseSmall)', arg)
                   for arg in arguments[1:])):
        sys.exit('Use native host build/test options only; for Vulkan or cross builds use ./tool/dev')


def verification_path():
    # Zig keeps its own backend. Only standalone C/C++ checks and the
    # independent SFC generator use these Homebrew tools.
    llvm = Path('/opt/homebrew/opt/llvm/bin')
    lld = Path('/opt/homebrew/opt/lld/bin')
    for exe in (llvm / 'clang', llvm / 'clang++', lld / 'ld64.lld'):
        if not exe.is_file() or not re.search(rf'\b{re.escape(LLVM_VERSION)}\b', subprocess.check_output(
                [exe, '--version'], text=True).splitlines()[0]):
            sys.exit(f'Native verification requires Homebrew llvm and lld {LLVM_VERSION}')
    return f"{llvm}:{lld}:{os.environ['PATH']}"


def native_environment(arguments, directory):
    env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(directory / 'global-cache'),
               CLANG_MODULE_CACHE_PATH=str(directory / 'clang-modules'))
    if any(arg in ('test', 'test-unit', 'check') for arg in arguments):
        env['PATH'] = verification_path()
    if any(arg in ('-Dmetal=true', '-Dmetal-fpf=true') for arg in arguments):
        stubs = Path(env['SDKROOT']) / 'usr/lib'
        if not (stubs / 'libc++.1.tbd').is_file():
            sys.exit('Missing system libc++ link stubs in the selected Apple SDK')
        env['PRACTRAND_SYSTEM_CXX_LIB'] = str(stubs)
    return env


def main():
    arguments = sys.argv[1:]
    native = native_cpu()
    if native:
        check_native_build(arguments)
    else:
        active_environment()
        if vulkan_run.required(arguments) and not os.environ.get('VULKAN_SDK'):
            return vulkan_run.run(['python3', '-B', str(Path(__file__).resolve()), *arguments])
    expected = os.environ.get('PRACTRAND_ZIG_VERSION')
    if not expected:
        sys.exit('Locked Zig version metadata is missing')
    if subprocess.check_output(['zig', 'version'], text=True).strip() != expected:
        sys.exit('Zig does not match the locked development environment')
    (ROOT / '.work').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='zig-run-', dir=ROOT / '.work') as directory:
        # Build arguments after -- belong to the launched program, not Zig.
        boundary = arguments.index('--') if '--' in arguments else len(arguments)
        build_arguments, runtime_arguments = arguments[:boundary], arguments[boundary:]
        command = ['zig', *build_arguments, '--cache-dir', str(Path(directory) / 'zig-cache')]
        env = None
        if native:
            env = native_environment(arguments, Path(directory))
            if 'test' in build_arguments:
                run = Path(tempfile.mkdtemp(prefix='pre-commit-', dir=ROOT / '.work'))
                command.append(f'-Dtest-output={run / "parity"}')
            command.extend(['--prefix', str(ROOT / '.work/native-install')])
        elif arguments and arguments[0] == 'build' and not any(
                value in ('-p', '--prefix') or value.startswith('--prefix=') for value in build_arguments):
            command.extend(['--prefix', str(DEFAULT_INSTALL)])
        command.extend(runtime_arguments)
        return subprocess.run(command, cwd=ROOT, env=env).returncode


if __name__ == '__main__':
    sys.exit(main())
