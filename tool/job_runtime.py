"""Freeze batch inputs and retain the immutable environment used by new jobs."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INSTALL = ROOT / '.work/install'
DEFAULT_TESTER = DEFAULT_INSTALL / 'bin/RNG_test'


def native_cpu():
    """Identify the verified, non-retained Apple Silicon build profile."""
    env = os.environ
    if 'PROJECT_NATIVE_ENVIRONMENT' not in env and 'PROJECT_NATIVE_PROFILE' not in env:
        return False
    compiler = Path(env.get('PROJECT_NATIVE_ENVIRONMENT', ''))
    if ('PROJECT_NIX_ENVIRONMENT' in env or env.get('PROJECT_NATIVE_PROFILE') != 'practrand-zig'
            or env.get('PROJECT_ROOT') != str(ROOT) or not compiler.is_absolute()
            or shutil.which('zig') != str(compiler / 'zig')
            or not Path(env.get('PRACTRAND_SOURCE', '')).is_absolute()):
        raise SystemExit('Invalid or mixed environment; use ./tool/native run practrand-zig')
    return True


def active_environment():
    if native_cpu():
        raise SystemExit('This operation requires the locked Nix environment; use ./tool/dev')
    environment = os.environ.get('PROJECT_NIX_ENVIRONMENT')
    if not environment or not Path(environment).is_absolute():
        raise SystemExit('Run this tool through ./tool/dev with the locked Nix environment')
    return environment


def retain_environment(directory):
    """Root the immutable environment for a new retained job, never rebind it."""
    environment = active_environment()
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    root = directory / 'nix-environment'
    if root.is_symlink():
        if root.resolve() != Path(environment).resolve():
            raise ValueError('Retained job uses a different Nix environment; choose a fresh destination')
        return {'store_path': environment, 'gc_root': str(root)}
    elif root.exists():
        raise ValueError('Nix environment root would replace an existing file')
    helper = Path(__file__).resolve().parents[1] / 'tool/retain-nix-environment'
    subprocess.run([str(helper), str(root)],
                   check=True, stdout=subprocess.DEVNULL)
    return {'store_path': environment, 'gc_root': str(root)}


def snapshot(executables, directory):
    paths, manifest = {}, {}
    for role, executable in executables.items():
        source = Path(executable).resolve()
        target = Path(directory) / role / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        paths[role] = target
        manifest[role] = {'source': str(source),
                          'sha256': hashlib.sha256(target.read_bytes()).hexdigest()}
    return paths, manifest
