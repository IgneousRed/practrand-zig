"""Verify the native CPU source or root the locked Nix reference."""
from pathlib import Path
import json
import os
import platform
import subprocess

from job_runtime import active_environment, native_cpu, native_dev

ROOT = Path(__file__).resolve().parents[1]


def native_source():
    # Reuse the provider's exact expanded-tree check, including modes and
    # unexpected files. Never accept a path on the strength of a marker alone.
    from runpy import run_path
    provider = run_path(str(ROOT / 'tool/native'))
    pin = provider['PINS']['practrand']
    expected = json.loads((ROOT / 'nix/practrand.json').read_text())
    if (pin.version, pin.url, pin.archive) != (expected['version'], expected['url'], expected['archiveSha256']):
        raise SystemExit('Native PractRand pin differs from the project reference')
    source = provider['provider'](Path.home(), 'practrand', 'run', offline=True)
    if str(source) != os.environ['PRACTRAND_SOURCE']:
        raise SystemExit('Unexpected native PractRand source path')
    return source


def ensure(root=ROOT):
    """Obtain the exact source from the current developer environment."""
    active_environment()
    if native_dev():
        return native_source()
    root = Path(root).resolve()
    machine = platform.machine().lower()
    architecture = {'arm64': 'aarch64', 'aarch64': 'aarch64',
                    'x86_64': 'x86_64'}.get(machine)
    operating_system = {'Darwin': 'darwin', 'Linux': 'linux'}.get(platform.system())
    if not architecture or not operating_system:
        raise RuntimeError('no locked PractRand source output for this host')
    attribute = f'packages.{architecture}-{operating_system}.practrand-source'

    # Resolve both paths from one staged flake, even if the checkout changes.
    source, archive = json.loads(subprocess.check_output([
        str(root / 'tool/dev'), '--eval', attribute, '--json',
        '--apply', 'source: map (p: [ p.outPath p.drvPath ]) [ source source.archive ]',
        '--option', 'allow-import-from-derivation', 'false',
    ]))
    view = root / '.local/vendor/PractRand'
    pins = [(view, source), (view.with_suffix('.zip'), archive)]
    for link, (expected, _) in pins:
        if link.is_symlink():
            if os.readlink(link) != expected:
                raise RuntimeError(f'unexpected {link.name} target; preserve it before replacing it')
        elif link.exists():
            raise RuntimeError(f'{link.name} must be an immutable Nix view, not mutable source')
    view.parent.mkdir(parents=True, exist_ok=True)
    for link, (expected, derivation) in pins:
        subprocess.run([
            'nix', '--extra-experimental-features', 'nix-command flakes', 'build',
            '--no-update-lock-file', '--out-link', str(link), derivation + '^out',
        ], check=True)
        if not link.is_symlink() or os.readlink(link) != expected:
            raise RuntimeError(f'failed to register {link.name}')
    if not view.is_dir() or not view.with_suffix('.zip').is_file():
        raise RuntimeError('the pinned PractRand source or archive is unavailable')
    return view


def build_source():
    """The basic native build does not need a retained environment."""
    return native_source() if native_cpu() else ensure()


if __name__ == '__main__':
    print(build_source())
