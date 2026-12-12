"""Root the pinned, pristine PractRand source without importing project scratch."""
from pathlib import Path
import json
import os
import platform
import subprocess

from job_runtime import active_environment

ROOT = Path(__file__).resolve().parents[1]


def ensure(root=ROOT):
    active_environment()
    root = Path(root).resolve()
    machine = platform.machine().lower()
    architecture = {'arm64': 'aarch64', 'aarch64': 'aarch64',
                    'x86_64': 'x86_64'}.get(machine)
    operating_system = {'Darwin': 'darwin', 'Linux': 'linux'}.get(platform.system())
    if not architecture or not operating_system:
        raise RuntimeError('no locked PractRand source output for this host')
    attribute = f'packages.{architecture}-{operating_system}.practrand-source'

    # Resolve both paths from one staged flake, even if the checkout changes.
    expected, derivation = json.loads(subprocess.check_output([
        str(root / 'tool/dev'), '--eval', attribute, '--json',
        '--apply', 'source: [ source.outPath source.drvPath ]',
        '--option', 'allow-import-from-derivation', 'false',
    ]))
    view = root / '.local/vendor/PractRand'
    if view.is_symlink():
        if os.readlink(view) != expected:
            raise RuntimeError('unexpected .local/vendor/PractRand target; preserve it before replacing it')
    elif view.exists():
        raise RuntimeError('.local/vendor/PractRand must be an immutable Nix view, not mutable source')
    view.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        'nix', '--extra-experimental-features', 'nix-command flakes', 'build',
        '--no-update-lock-file', '--out-link', str(view), derivation + '^out',
    ], check=True)
    if not view.is_symlink() or os.readlink(view) != expected or not view.is_dir():
        raise RuntimeError('the pinned PractRand source view was not registered')
    return view


if __name__ == '__main__':
    print(ensure())
