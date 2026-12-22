"""Apple Silicon developer tools and optional Vulkan SDK, independent of Nix."""
import os
from pathlib import Path
from runpy import run_path
import shutil
import signal
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
native = run_path(str(ROOT / 'tool/native'))
Pin = native['Pin']
SDK = Pin('1.4.370.0', 'https://sdk.lunarg.com/sdk/download/1.4.370.0/mac/vulkan_sdk.zip',
          '9129b49478ec1712354b67b48bc862875cde6616eb8477a994c41b3d8aac8348',
          'vulkansdk-macOS-1.4.370.0',
          '39ffeecf1936a4530b1e461c4b8540af92114a45cc2819f52187bd73b4ba11e5')
MOLTEN = Pin('1.4.2', 'https://github.com/KhronosGroup/MoltenVK/releases/download/v1.4.2/MoltenVK-macos.tar',
             'f95765a6229cb7b915990a2890ce12ebe36a730b021545d3d52ae69ce4c4024e',
             'MoltenVK/MoltenVK/dynamic/dylib/macOS', '')


def select_sdk(core, driver, out):
    """Keep the compiler, validator, C headers, loader, layers and both drivers."""
    if 'db66022459ffb663aa2b50f6b018bc2e124f5edf' not in (core / 'VERSIONS.txt').read_text():
        raise ValueError('unexpected MoltenVK revision in LunarG SDK')
    for name in ('Licenses/LICENSE.txt', 'VERSIONS.txt', 'macOS/bin/glslc', 'macOS/bin/spirv-val',
                 'macOS/lib/libvulkan.1.dylib', 'macOS/lib/libvulkan_kosmickrisp.dylib',
                 'macOS/lib/libVkLayer_khronos_validation.dylib',
                 'macOS/share/vulkan/explicit_layer.d/VkLayer_khronos_validation.json',
                 'macOS/share/vulkan/icd.d/libkosmickrisp_icd.json'):
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(core / name, target)
    for folder in ('vulkan', 'vk_video'):
        rel = 'macOS/include/' + folder
        shutil.copytree(core / rel, out / rel)
    sdk = out / 'macOS'
    os.link(sdk / 'lib/libvulkan.1.dylib', sdk / 'lib/libvulkan.dylib')
    shutil.copyfile(driver / 'MoltenVK/LICENSE', out / 'Licenses/MoltenVK.txt')
    shutil.copyfile(driver / MOLTEN.root / 'libMoltenVK.dylib', sdk / 'lib/libMoltenVK.dylib')
    icd = (driver / MOLTEN.root / 'MoltenVK_icd.json').read_text()
    if icd.count('"./libMoltenVK.dylib"') != 1:
        raise ValueError('unexpected MoltenVK manifest')
    (sdk / 'share/vulkan/icd.d/MoltenVK_icd.json').write_text(
        icd.replace('"./libMoltenVK.dylib"', '"../../../lib/libMoltenVK.dylib"'))
    for path in out.rglob('*'):
        if path.is_file():
            path.chmod(0o555 if path.parent.name in ('bin', 'lib') else 0o444)


def vulkan(setup=False, offline=True):
    base = Path.home()
    for part in ('.local', 'share', 'dev-pool', 'vulkan'):
        base = native['directory'](base, part, setup)
    name = SDK.version + '-' + SDK.tree
    if setup:
        archive, driver = [native['archive_path'](base, pin, True, offline) for pin in (SDK, MOLTEN)]
        if not os.path.lexists(base / name):
            with tempfile.TemporaryDirectory(dir=base) as temp:
                work = Path(temp)
                subprocess.run(['/usr/bin/unzip', '-q', archive], cwd=work, check=True)
                installer = work / (SDK.root + '.app') / 'Contents/MacOS' / SDK.root
                # Copy-only mode never writes to system SDK directories.
                subprocess.run([installer, '--root', work / 'core', '--no-default-installations',
                                '--accept-licenses', '--default-answer', '--confirm-command',
                                'install', 'com.lunarg.vulkan.core', 'copy_only=1'],
                               env=dict(os.environ, HOME=temp, CFFIXED_USER_HOME=temp, TMPDIR=temp),
                               cwd=work, check=True)
                subprocess.run(['/usr/bin/tar', '-xf', driver, 'MoltenVK/LICENSE',
                                MOLTEN.root + '/libMoltenVK.dylib', MOLTEN.root + '/MoltenVK_icd.json'],
                               cwd=work, check=True)
                select_sdk(work / 'core', work, work / 'view')
                native['verify_tree'](work / 'view', SDK)
                (work / 'view').rename(base / name)
    sdk = native['directory'](base, name)
    native['verify_tree'](sdk, SDK)
    return sdk / 'macOS'


def main(profile, *command):
    if profile == 'vulkan' and command in (('--setup',), ('--setup', '--offline')):
        print(vulkan(setup=True, offline='--offline' in command))
        return
    if profile not in ('dev', 'vulkan'):
        sys.exit('Expected dev or vulkan profile')
    from zig_run import verification_path
    env = dict(os.environ, PROJECT_NATIVE_PROFILE='practrand-dev', PATH=verification_path(),
               PRACTRAND_SYSTEM_CXX_LIB=str(Path(os.environ['SDKROOT']) / 'usr/lib'))
    if profile == 'vulkan':
        sdk = vulkan()
        manifests = sdk / 'share/vulkan'
        drivers = [manifests / 'icd.d' / name for name in ('libkosmickrisp_icd.json', 'MoltenVK_icd.json')]
        env.update(VULKAN_SDK=str(sdk), VK_LAYER_PATH=str(manifests / 'explicit_layer.d'),
                   VK_DRIVER_FILES=os.pathsep.join(map(str, drivers)), DYLD_LIBRARY_PATH=str(sdk / 'lib'))
    command = command or ('/bin/bash', '--noprofile', '--norc')
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    os.execvpe(command[0], command, env)


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f'dev: {error}. Check native setup; for Vulkan run ./tool/vulkan --setup.')
