"""Export portable reference records without changing checkpoint contents."""
import argparse
import json
from pathlib import Path


def json_bytes(value):
    # This is also the original checkpoint publication format. Reconstructing
    # each record with it preserves the hashes in the accepted summary.
    return (json.dumps(value, indent=2, allow_nan=False) + '\n').encode()


def compiler_identity(version):
    return ''.join(line for line in version.splitlines(keepends=True)
                   if not line.startswith(('InstalledDir:', 'Configuration file:')))


def portable_provenance(record):
    # Only the export is portable. Resume needs the exact paths in staging.
    work = record['work_directory']
    record['work_directory'] = '<capture-work>'
    build = record['build_command']
    build[0] = 'python3'
    for i, arg in enumerate(build):
        if arg.endswith('/tool/build_reference.py'):
            build[i] = 'tool/build_reference.py'
        elif arg.startswith(work + '/'):
            build[i] = '<capture-work>/' + arg.removeprefix(work + '/')
    reproduce = record['reproduction_command']
    reproduce[reproduce.index('--output') + 1] = '.work/reference-reproduction'
    record['compiler'] = compiler_identity(record['compiler'])
    if 'nix_environment' in record:
        del record['nix_environment']['gc_root']
    if 'native_environment' in record:
        record['native_tool_sha256'] = {
            Path(path).name: digest for path, digest in record.pop('native_environment').items()
            if Path(path).is_absolute()}


def concatenate(directory, output):
    records = {}
    for path in sorted(directory.rglob('*.json')):
        name = path.relative_to(directory).as_posix()
        if name == 'native-environment.json':
            continue
        data = path.read_bytes()
        value = json.loads(data)
        if json_bytes(value) != data:
            raise ValueError(f'reference record is not in the original JSON format: {path}')
        if name == 'provenance.json':
            portable_provenance(value)
        records[name] = value
    if not records:
        raise ValueError('reference directory contains no JSON records')
    data = json_bytes({'format_version': 1, 'records': records})
    # Diagnostics from failed attempts can also contain paths. Never edit evidence.
    if b'/Users/' in data or b'/home/' in data or (str(Path.home()) + '/').encode() in data:
        raise ValueError('reference export contains a home directory path')
    # Exclusive creation keeps reproduction from replacing an accepted reference.
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('xb') as stream:
        stream.write(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    concatenate(args.directory, args.output)


if __name__ == '__main__':
    main()
