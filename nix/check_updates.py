"""Read-only update checks for the project environment. Never rewrite pins."""
import argparse
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import urlopen


def fetch(url):
    with urlopen(url, timeout=30) as response:
        return json.load(response)


def latest(dep):
    kind = dep['kind']
    if kind == 'zig':
        versions = fetch('https://ziglang.org/download/index.json')
        return max((v for v in versions if re.fullmatch(r'\d+\.\d+\.\d+', v)),
                   key=lambda v: tuple(map(int, v.split('.'))))
    if kind == 'json-version':
        version = fetch(dep['url'])
        for key in dep['path']:
            version = version[key]
    elif kind == 'revision':
        with urlopen(dep['url'], timeout=30) as response:
            sha = response.read().decode('ascii').strip()
        if not re.fullmatch('[0-9a-f]{40}', sha):
            raise ValueError('invalid upstream revision')
        return sha
    elif kind == 'github-release':
        with urlopen(dep['url'], timeout=30) as response:
            version = response.url.rsplit('/', 1)[-1]
    else:
        raise ValueError('unknown update source')
    if not re.fullmatch(r'(llvmorg-|v)?\d+(\.\d+){2,3}', version):
        raise ValueError('invalid release version')
    return version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    if os.environ.get('PROJECT_NATIVE_PROFILE') == 'tools':
        dependencies = json.loads(subprocess.check_output([
            './tool/dev', '--eval', 'dependencyChecks.aarch64-darwin', '--json',
            '--option', 'allow-import-from-derivation', 'false',
        ]))
        for name, version in [('python@3.15', '3.15.3'), ('llvm', '23.1.7'), ('lld', '23.1.7')]:
            dependencies.append(dict(name=f'homebrew/{name}', current=version, kind='json-version',
                                     url=f'https://formulae.brew.sh/api/formula/{name}.json',
                                     path=['versions', 'stable']))
    else:
        manifest = Path(os.environ['PROJECT_NIX_ENVIRONMENT']) / 'share/dependency-updates.json'
        metadata = json.loads(manifest.read_text())
        if metadata['schema'] != 1 or not metadata['dependencies']:
            parser.error('unsupported or empty dependency manifest')
        dependencies = metadata['dependencies']
    results = []
    for dep in dependencies:
        row = {'name': dep['name'], 'current': dep['current']}
        try:
            row['latest'] = latest(dep)
            row['status'] = 'current' if row['current'] == row['latest'] else 'review'
        except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
            row.update(status='error', error=str(error))
        results.append(row)
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for row in results:
            print(f"{row['name']}: pinned {row['current']}, {row['status']}: "
                  f"{row.get('latest', row.get('error'))}")
    return 2 if any(row['status'] == 'error' for row in results) else 0


if __name__ == '__main__':
    sys.exit(main())
