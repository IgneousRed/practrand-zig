"""Check project pins, then look for stable releases. Never activate or update tools."""
import argparse
import ast
import base64
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from urllib.request import urlopen


LAUNCHERS = ('tool/dev', 'tool/darwin.py', 'tool/environment-exec.py', 'tool/native',
             'tool/check-publication')
NIXPKGS = 'https://channels.nixos.org/nixpkgs-unstable/git-revision'
LLVM_HOLD = 'coordinate the shared LLVM/LLD upgrade, rebuild Odin and verify instrumentation'
HOLDS = {
    'practrand': 'fixed 0.96 reference and fixtures',
    'nixpkgs': 'catalog changes require Linux toolchain validation',
    'llvm': 'selected by nixpkgs, not an independent release pin',
    'homebrew/llvm': LLVM_HOLD,
    'homebrew/lld': LLVM_HOLD,
    'moltenvk': 'must match the LunarG SDK',
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def inputs(staged):
    # Read blobs by object ID. Do not import staged code or apply checkout filters.
    def git(*args):
        return subprocess.check_output(['git', '--no-replace-objects', *args],
                                       env=dict(os.environ, GIT_NO_LAZY_FETCH='1'))

    index = {}
    if staged:
        for entry in git('ls-files', '-sz', '--', 'tool', 'nix', 'flake.*').split(b'\0'):
            if entry:
                header, path = entry.split(b'\t', 1)
                mode, oid, stage = header.split()
                require(stage == b'0', 'unmerged dependency inputs')
                index[os.fsdecode(path)] = (int(mode, 8), oid)

    def read(name):
        executable = name in LAUNCHERS and name != 'tool/darwin.py'
        if staged:
            require(name in index, f'{name}: missing from index')
            mode, oid = index[name]
        else:
            path = Path(name)
            require(not path.parent.is_symlink(), f'{name}: symlinked directory')
            mode = path.lstat().st_mode
        require(stat.S_ISREG(mode) and bool(mode & stat.S_IXUSR) == executable,
                f'{name}: expected a regular file with the declared executable bit')
        return git('cat-file', 'blob', oid) if staged else path.read_bytes()

    return read


def source_hash(value, name):
    require(isinstance(value, str) and re.fullmatch(r'sha256-[A-Za-z0-9+/]{43}=', value)
            and base64.b64encode(base64.b64decode(value[7:])).decode() == value[7:],
            f'{name}: invalid SHA-256 SRI hash')


def homebrew_pin(version, revision):
    require(isinstance(version, str) and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version),
            'invalid Homebrew stable version')
    require(type(revision) is int and revision >= 0, 'invalid Homebrew formula revision')
    return version, revision


def pins(read):
    def manifest(name, *keys):
        try:
            data = json.loads(read(name))
        except ValueError as error:
            raise ValueError(f'{name}: {error}') from error
        require(isinstance(data, dict) and data.keys() >= set(keys), f'{name}: incomplete manifest')
        return data

    lock = manifest('tool/launchers.json')
    require(set(lock) == set(LAUNCHERS), 'tool/launchers.json: unexpected launcher list')
    launchers = {}
    for name in LAUNCHERS:
        data = read(name)
        require(hashlib.sha256(data).hexdigest() == lock[name], f'{name}: launcher digest mismatch')
        launchers[name] = data.decode()

    # Only inspect literal Pin(...) declarations, never execute a provider.
    def declarations(name):
        data = launchers[name] if name in launchers else read(name)
        return {node.targets[0].id: node.value for node in ast.parse(data, name).body
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}

    def pin(node, name):
        require(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == 'Pin' and not node.keywords, f'{name}: expected a literal Pin')
        version, url, archive, root, tree = map(ast.literal_eval, node.args)
        require(re.fullmatch(r'[0-9]+(?:\.[0-9]+){1,3}', version)
                and url.startswith('https://') and version in url and root
                and re.fullmatch('[0-9a-f]{64}', archive)
                and (name == 'moltenvk' or re.fullmatch('[0-9a-f]{64}', tree)),
                f'{name}: invalid version, URL or SHA-256')
        return version, url, archive

    native = declarations('tool/native')['PINS']
    tools = {ast.literal_eval(key): value for key, value in zip(native.keys, native.values)}
    zig, zig_url, _ = pin(tools['zig'], 'zig')
    require(zig_url == f'https://ziglang.org/download/{zig}/zig-aarch64-macos-{zig}.tar.xz',
            'tool/native: unexpected Zig archive')
    reference = manifest('nix/practrand.json', 'version', 'url', 'archiveSha256', 'sourceHash')
    require(pin(tools['practrand'], 'practrand') == ('0.96', reference['url'], reference['archiveSha256'])
            and reference['version'] == '0.96', 'nix/practrand.json: native reference mismatch')
    source_hash(reference['sourceHash'], 'nix/practrand.json')

    darwin = declarations('tool/darwin.py')
    sdk, sdk_url, sdk_sha = pin(darwin['SDK'], 'vulkan-sdk')
    molten, molten_url, molten_sha = pin(darwin['MOLTEN'], 'moltenvk')
    recipe = read('nix/lunarg-sdk.nix').decode()
    require(f'version = "{sdk}";' in recipe and f'moltenVersion = "{molten}";' in recipe
            and f'url = "{sdk_url}";' in recipe.replace('${finalAttrs.version}', sdk)
            and f'url = "{molten_url}";' in recipe.replace('${moltenVersion}', molten)
            and re.findall(r'sha256\s*=\s*"([^"]*)"', recipe) == [molten_sha, sdk_sha],
            'nix/lunarg-sdk.nix: native SDK or MoltenVK mismatch')

    flake = manifest('flake.lock', 'nodes', 'root', 'version')
    nodes = flake['nodes']
    nixpkgs = nodes['nixpkgs']
    locked = nixpkgs['locked']
    rev = locked['rev']
    identity = dict(type='github', owner='NixOS', repo='nixpkgs', rev=rev)
    require(flake['version'] == 7 and nodes[flake['root']]['inputs']['nixpkgs'] == 'nixpkgs'
            and re.fullmatch('[0-9a-f]{40}', rev) and nixpkgs['original'] == identity
            and all(locked[key] == value for key, value in identity.items())
            and f'inputs.nixpkgs.url = "github:NixOS/nixpkgs/{rev}";' in read('flake.nix').decode(),
            'flake.lock: expected the exact nixpkgs revision from flake.nix')
    source_hash(locked.get('narHash'), 'flake.lock')
    env = read('nix/environment.nix').decode()
    series = zig.rsplit('.', 1)[0].replace('.', '_')
    require(f'zig.version == "{zig}"' in env and f'zig = pkgs.zig_{series};' in env,
            'nix/environment.nix: native Zig mismatch')
    selector = re.search(r'\bnative\s*=\s*pkgs\.(llvmPackages_[0-9]+);', env)
    require(selector, 'nix/environment.nix: missing versioned LLVM selector')

    python = re.search(r'sys\.version_info\[:3\] != \((\d+), (\d+), (\d+)\)', launchers['tool/native'])
    require(python, 'tool/native: missing Python version guard')
    formula = f'python@{python[1]}.{python[2]}'
    require('/' + formula + '/bin/' in launchers['tool/native'], 'tool/native: Python formula mismatch')
    llvm = ast.literal_eval(declarations('tool/zig_run.py')['LLVM_VERSION'])
    versions = {formula: '.'.join(python.groups()), 'llvm': llvm, 'lld': llvm}
    revisions = manifest('tool/homebrew-revisions.json')
    require(revisions.keys() == versions.keys(), 'tool/homebrew-revisions.json: unexpected formula list')
    return {'practrand': reference['version'], 'zig': zig, 'vulkan-sdk': sdk, 'moltenvk': 'v' + molten,
            'nixpkgs': rev, 'llvm': selector[1],
            **{'homebrew/' + name: homebrew_pin(version, revisions[name]) for name, version in versions.items()}}


def selected_llvm(environment, declared):
    # Only an explicitly active Nix environment knows the resolved patch version.
    manifest = Path(environment) / 'share/dependency-updates.json'
    metadata = json.loads(manifest.read_bytes())
    require(metadata['schema'] == 1, 'unsupported Nix dependency manifest')
    selected = {dep['name']: dep['current'] for dep in metadata['dependencies']}
    major = declared['llvm'].split('_')[-1]
    require({'zig', 'nixpkgs', 'llvm'} <= selected.keys()
            and re.fullmatch(rf'llvmorg-{major}\.[0-9]+\.[0-9]+', selected['llvm'])
            and all(name == 'llvm' or declared.get(name) == value for name, value in selected.items()),
            'Nix manifest differs from project pins; check the selected environment')
    return selected['llvm']


def version_number(tag):
    version, revision = tag if isinstance(tag, tuple) else (tag, 0)
    return tuple(map(int, re.sub(r'^(llvmorg-|v)', '', version).split('.'))), revision


def latest(name):
    def fetch(url):
        with urlopen(url, timeout=30) as response:
            return json.load(response)

    if name == 'zig':
        versions = fetch('https://ziglang.org/download/index.json')
        require(isinstance(versions, dict), 'invalid Zig index')
        return max((v for v in versions if re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', v)), key=version_number)
    if name == 'nixpkgs':
        with urlopen(NIXPKGS, timeout=30) as response:
            rev = response.read().decode('ascii').strip()
        require(re.fullmatch('[0-9a-f]{40}', rev), 'invalid channel revision')
        return rev
    if name == 'vulkan-sdk':
        value = fetch('https://vulkan.lunarg.com/sdk/latest/mac.json')['mac']
    elif name.startswith('homebrew/'):
        formula = name.split('/')[1]
        data = fetch(f'https://formulae.brew.sh/api/formula/{formula}.json')
        return homebrew_pin(data['versions']['stable'], data['revision'])
    else:
        repo = {'llvm': 'llvm/llvm-project', 'moltenvk': 'KhronosGroup/MoltenVK'}[name]
        releases = f'https://github.com/{repo}/releases/'
        with urlopen(releases + 'latest', timeout=30) as response:
            require(response.url.startswith(releases + 'tag/'), 'unexpected release redirect')
            value = response.url[len(releases + 'tag/'):]
    prefix = {'llvm': 'llvmorg-', 'moltenvk': 'v'}.get(name, '')
    require(re.fullmatch(prefix + r'[0-9]+(?:\.[0-9]+){2,3}', value), 'invalid release version')
    return value


def report(name, current, offline):
    row = dict(name=name, current=current, status='pinned')
    if name.startswith('homebrew/'):
        row['current'], row['current_revision'] = current
    if name == 'practrand':
        row.update(status='held', reason=HOLDS[name])
    elif not offline:
        try:
            value = latest(name)
            if name.startswith('homebrew/'):
                row['latest'], row['latest_revision'] = value
            else:
                row['latest'] = value
            if value == current:
                row['status'] = 'current'
            elif name == 'nixpkgs':
                row.update(status='different', reason=HOLDS[name])
            elif name == 'llvm' and current.startswith('llvmPackages_'):
                row.update(status='held', reason=HOLDS[name])
            elif version_number(value) <= version_number(current):
                row['status'] = 'different'
            elif name in HOLDS:
                row.update(status='held', reason=HOLDS[name])
            else:
                row['status'] = 'newer'
        except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
            row.update(status='error', error=str(error))
    return row


def display(row, key):
    revision = row.get(key + '_revision')
    return row[key] if revision is None else f'{row[key]} (revision {revision})'


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--json', action='store_true', help='print a JSON array')
    parser.add_argument('--offline', action='store_true', help='validate declarations only')
    parser.add_argument('--staged', action='store_true', help='read the Git index (requires --offline)')
    args = parser.parse_args()
    if args.staged and not args.offline:
        parser.error('--staged requires --offline')
    try:
        declared = pins(inputs(args.staged))
        if not args.offline and 'PROJECT_NIX_ENVIRONMENT' in os.environ:
            declared['llvm'] = selected_llvm(os.environ['PROJECT_NIX_ENVIRONMENT'], declared)
    except (OSError, ValueError, AttributeError, KeyError, TypeError, SyntaxError, subprocess.CalledProcessError) as error:
        rows = [dict(name='declarations', status='error', error=str(error))]
    else:
        rows = (report(name, current, args.offline) for name, current in declared.items())
    failed = False
    if args.json:
        rows = list(rows)
        print(json.dumps(rows, indent=2))
        failed = any(row['status'] == 'error' for row in rows)
    else:
        for row in rows:
            if 'error' in row:
                failed = True
                message = row['error']
                print(f"{row['name']}: error: {message if message.isprintable() else ascii(message)}",
                      file=sys.stderr)
                continue
            detail = f", upstream {display(row, 'latest')}" if 'latest' in row else ''
            reason = f" ({row['reason']})" if 'reason' in row else ''
            print(f"{row['name']}: {display(row, 'current')}{detail}: {row['status']}{reason}", flush=True)
    return 2 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
