#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Install separate GPU/robot and CPU-pronunciation environments on Jetson."""
import argparse
import email.parser
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[2]
ASSISTANT_REVISION = '1afddebb493c9fe935a7ddf0dc77633cdfd93217'
SDK_CONSTRAINTS = {
    '1.3.1': 'constraints.txt',
    '1.9.0': 'constraints-wireless-1.9.txt',
    '1.11.0': 'constraints-wireless.txt',
}

GPU_AUDIT = r'''
import importlib.metadata as metadata
import importlib.util
from pathlib import Path
import re
import subprocess
import sys

def installed(name):
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None

for name in ('kokoro-onnx', 'phonemizer', 'phonemizer-fork', 'espeakng-loader', 'onnxruntime'):
    if installed(name):
        raise SystemExit('GPU environment must not contain ' + name)
for name in ('kokoro_onnx', 'phonemizer', 'espeakng_loader'):
    if importlib.util.find_spec(name) is not None:
        raise SystemExit('GPU environment can import forbidden pronunciation module: ' + name)
assert metadata.version('reachy-mini') == sys.argv[1], 'Wrong Reachy SDK version'
assert metadata.version('numpy') == '2.5.2', 'Wrong NumPy version'
assert metadata.version('onnxruntime-gpu') == sys.argv[2], 'Wrong Jetson GPU wheel version'
import onnxruntime as ort
if sys.argv[1] == '1.3.1':
    from reachy_mini import ReachyMini
else:
    from reachy_mini.io.ws_client import WSClient
from reachy_mini.motion.recorded_move import RecordedMoves
assert 'CUDAExecutionProvider' in ort.get_available_providers(), 'CUDA provider is missing'
if any(name.split('.')[0] in {'kokoro_onnx', 'phonemizer', 'espeakng_loader'} for name in sys.modules):
    raise SystemExit('GPU/SDK imports loaded pronunciation code')
if any('espeak' in line.casefold() for line in Path('/proc/self/maps').read_text().splitlines()):
    raise SystemExit('GPU/SDK imports loaded an eSpeak library')
result = subprocess.run([sys.executable, '-I', '-m', 'pip', '--isolated', 'check'], text=True, capture_output=True)
# Wireless SDK metadata names the CPU distribution, while the selected GPU
# distribution supplies the same import. Accept only that exact exception.
expected = re.compile(r'^reachy-mini ' + re.escape(sys.argv[1]) + r' requires onnxruntime, which is not installed\.$')
lines = (result.stdout + result.stderr).strip().splitlines()
unexpected = [line for line in lines if line != 'No broken requirements found.' and not expected.fullmatch(line)]
if unexpected or result.returncode not in (0, 1) or (result.returncode == 1 and not lines):
    raise SystemExit('Resolve GPU dependency errors:\n' + '\n'.join(unexpected))
print('GPU SDK imports and CUDA provider passed; no robot connection or synthesis was requested.')
'''

CPU_AUDIT = r'''
import importlib.metadata as metadata
import importlib.util
from pathlib import Path
import ctypes

for name in ('onnxruntime', 'onnxruntime-gpu', 'kokoro-onnx', 'torch', 'ctranslate2', 'reachy-mini'):
    try:
        metadata.version(name)
    except metadata.PackageNotFoundError:
        continue
    raise SystemExit('CPU pronunciation environment must not contain ' + name)
for name in ('onnxruntime', 'kokoro_onnx', 'torch', 'ctranslate2', 'reachy_mini'):
    if importlib.util.find_spec(name) is not None:
        raise SystemExit('CPU pronunciation environment can import GPU/robot module: ' + name)
assert metadata.version('phonemizer-fork') == '3.3.2', 'Wrong phonemizer version'
assert metadata.version('espeakng-loader') == '0.2.4', 'Wrong eSpeak loader version'
import espeakng_loader
from phonemizer.backend.espeak.wrapper import EspeakWrapper
EspeakWrapper.set_library(espeakng_loader.get_library_path())
EspeakWrapper.set_data_path(espeakng_loader.get_data_path())
ctypes.CDLL(espeakng_loader.get_library_path())
if any(marker in line.casefold() for line in Path('/proc/self/maps').read_text().splitlines()
       for marker in ('libcuda', 'libcudnn', 'libcublas', 'onnxruntime_providers_cuda')):
    raise SystemExit('CPU pronunciation process loaded a CUDA library')
print('CPU pronunciation imports passed without GPU runtimes.')
'''


def run(arguments, *, capture=False):
    return subprocess.run([str(part) for part in arguments], check=True,
                          text=True, capture_output=capture)


def clean_path(value):
    # Inspect the operator's path before resolving it, including dangling links.
    path = Path(value).expanduser()
    if path.is_symlink():
        raise ValueError('Target environment already exists as a symlink: ' + str(path))
    return path.resolve()


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path,
                        help='Clean pinned Reachy Mini Jetson Assistant checkout (platform manifest only)')
    parser.add_argument('--venv', type=Path, default=ROOT / '.venv-speech', help='New GPU/robot environment')
    parser.add_argument('--phonemizer-venv', type=Path, help='New CPU environment; defaults to GPU path plus -phonemizer')
    parser.add_argument('--mode', choices=('usb', 'wireless'), default='usb')
    parser.add_argument('--sdk-version', choices=tuple(SDK_CONSTRAINTS))
    parser.add_argument('--python', default=sys.executable, help='Python interpreter matching the selected platform')
    parser.add_argument('--wheel-dir', type=Path, help='Directory containing the pinned ONNX Runtime GPU wheel')
    parser.add_argument('--check-only', action='store_true', help='Check source/platform only; no downloads or installs')
    parser.add_argument('--skip-system-packages', action='store_true')
    args = parser.parse_args(argv)
    args.sdk_version = args.sdk_version or ('1.3.1' if args.mode == 'usb' else '1.11.0')
    if (args.sdk_version == '1.3.1') != (args.mode == 'usb'):
        parser.error('USB uses SDK 1.3.1; Wireless uses SDK 1.9.0 or 1.11.0')
    return args


def check_source_and_paths(args):
    source = args.source.expanduser().resolve()
    if not source.is_dir():
        raise ValueError('Assistant checkout does not exist')
    gpu = clean_path(args.venv)
    cpu = clean_path(args.phonemizer_venv or gpu.with_name(gpu.name + '-phonemizer'))
    if gpu == cpu or gpu in cpu.parents or cpu in gpu.parents:
        raise ValueError('GPU and CPU environments must be separate, non-nested directories')
    if source / '.venv' in (gpu, cpu):
        raise ValueError('Choose separate speech environments, not the assistant USB .venv')
    for path in (gpu, cpu):
        if path.exists() and not args.check_only:
            raise ValueError('Target environment already exists; choose a new directory: ' + str(path))
    revision = run(['git', '-C', source, 'rev-parse', 'HEAD'], capture=True).stdout.strip()
    if revision != ASSISTANT_REVISION:
        raise ValueError('Use assistant revision ' + ASSISTANT_REVISION + ' in a separate checkout')
    if run(['git', '-C', source, 'status', '--porcelain', '--untracked-files=no'], capture=True).stdout.strip():
        raise ValueError('Assistant checkout has tracked changes; use a clean separate checkout')
    if not (source / 'scripts/setup_jetson.sh').is_file():
        raise ValueError('Pinned assistant platform checker is missing')
    # This is the only upstream setup invocation: no assistant packages install.
    checked = run([source / 'scripts/setup_jetson.sh', '--check-only', '--python', args.python], capture=True)
    print(checked.stdout, end='')
    platforms = re.findall(r'^Selected: (\S+)$', checked.stdout, re.MULTILINE)
    if len(platforms) != 1:
        raise ValueError('Upstream did not select one platform')
    platform_id = platforms[0]
    if Path(platform_id).name != platform_id or platform_id in ('.', '..'):
        raise ValueError('Invalid platform identifier')
    platform = json.loads((source / 'packaging/jetson-wheels.json').read_text())['platforms'][platform_id]
    return source, gpu, cpu, platform_id, platform


def verify_wheel(path, platform):
    wheel = platform['wheels']['onnxruntime_gpu']
    if path.is_symlink() or not path.is_file():
        raise ValueError('GPU wheel is missing or is a symlink: ' + str(path))
    if path.stat().st_size != wheel['size']:
        raise ValueError('GPU wheel size does not match the pinned manifest')
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if digest != wheel['sha256']:
        raise ValueError('GPU wheel SHA-256 does not match the pinned manifest')
    normalize = lambda value: re.sub(r'[-_.]+', '-', value).casefold()
    with zipfile.ZipFile(path) as archive:
        metadata_files = [name for name in archive.namelist() if name.endswith('.dist-info/METADATA')]
        wheel_files = [name for name in archive.namelist() if name.endswith('.dist-info/WHEEL')]
        if len(metadata_files) != 1 or len(wheel_files) != 1:
            raise ValueError('Invalid GPU wheel metadata layout')
        metadata = email.parser.BytesParser().parsebytes(archive.read(metadata_files[0]))
        if (normalize(metadata['Name']) != normalize(wheel['distribution']) or
                metadata['Version'] != wheel['version'] or
                'Tag: ' + platform['wheel_tag'] not in archive.read(wheel_files[0]).decode().splitlines()):
            raise ValueError('GPU wheel distribution/version/platform tag mismatch')
        for member, checksum in wheel.get('required_member_sha256', {}).items():
            if hashlib.sha256(archive.read(member)).hexdigest() != checksum:
                raise ValueError('GPU wheel required notice does not match: ' + member)


def obtain_wheel(source, platform_id, platform, wheel_dir=None):
    wheel = platform['wheels']['onnxruntime_gpu']
    filename = wheel['filename']
    if Path(filename).name != filename or not filename.endswith('.whl'):
        raise ValueError('Invalid GPU wheel filename')
    folder = wheel_dir.expanduser().resolve() if wheel_dir else source / '.cache/jetson-wheels' / platform_id
    target = folder / filename
    if target.exists() or target.is_symlink() or wheel_dir is not None:
        verify_wheel(target, platform)
        return target
    release = platform['release']
    base_url = release['base_url'].rstrip('/')
    parsed = urlsplit(base_url)
    if release.get('published') is not True or parsed.scheme != 'https' or not parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError('GPU wheel release is not a published HTTPS source')
    folder.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix='.speech-wheel-', suffix='.whl', delete=False) as stream:
            temporary = Path(stream.name)
            with urlopen(base_url + '/' + filename, timeout=30) as response:
                if urlsplit(response.geturl()).scheme != 'https':
                    raise ValueError('GPU wheel download redirected outside HTTPS')
                received = 0
                while chunk := response.read(1024 * 1024):
                    received += len(chunk)
                    if received > wheel['size']:
                        raise ValueError('GPU wheel download exceeds pinned size')
                    stream.write(chunk)
        verify_wheel(temporary, platform)
        temporary.replace(target)
        return target
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def system_packages(args, platform):
    packages = ['ca-certificates', 'build-essential', 'pkg-config',
                'python' + platform['python'] + '-venv', 'python3-dev',
                'portaudio19-dev', 'libasound2-dev', 'pulseaudio-utils', 'alsa-utils', 'acl']
    if args.mode == 'wireless':
        packages += ['libcairo2-dev', 'libgirepository1.0-dev', 'libssl-dev']
    missing = []
    for package in packages:
        result = subprocess.run(['dpkg-query', '-W', '-f=${Status}', package], text=True, capture_output=True)
        if result.returncode or result.stdout.strip() != 'install ok installed':
            missing.append(package)
    if missing:
        run(['sudo', 'apt-get', 'update'])
        run(['sudo', 'apt-get', 'install', '-y', *missing])


def pip(python, *arguments):
    # Ignore user pip configuration/PIP_REQUIREMENT so the two dependency sets
    # cannot be silently combined by inherited installer options.
    run([python, '-I', '-m', 'pip', '--isolated', *arguments])


def install(args, source, gpu, cpu, platform_id, platform):
    wheel = obtain_wheel(source, platform_id, platform, args.wheel_dir)
    if not args.skip_system_packages:
        system_packages(args, platform)
    # Repeat before creating either target: never upgrade an existing install.
    if any(path.exists() or path.is_symlink() for path in (gpu, cpu)):
        raise ValueError('Target environment already exists; nothing was upgraded')
    run([args.python, '-I', '-m', 'venv', gpu])
    run([args.python, '-I', '-m', 'venv', cpu])
    gpu_python, cpu_python = gpu / 'bin/python', cpu / 'bin/python'
    constraints = ROOT / 'speech' / SDK_CONSTRAINTS[args.sdk_version]
    pip(gpu_python, 'install', '-c', constraints, '-r', ROOT / 'speech/requirements-gpu.txt',
        'reachy-mini==' + args.sdk_version)
    # Wireless SDK declares the CPU distribution. Remove it before installing
    # the manifest-selected GPU wheel that supplies the same Python module.
    pip(gpu_python, 'uninstall', '-y', 'onnxruntime', 'onnxruntime-gpu')
    pip(gpu_python, 'install', '-c', constraints, wheel)
    pip(cpu_python, 'install', '-r', ROOT / 'speech/requirements-phonemizer.txt')
    run([gpu_python, '-I', '-c', GPU_AUDIT, args.sdk_version, platform['wheels']['onnxruntime_gpu']['version']])
    pip(cpu_python, 'check')
    run([cpu_python, '-I', '-c', CPU_AUDIT])
    print('\nDND_SPEECH_PYTHON=' + str(gpu_python))
    print('DND_PHONEMIZER_PYTHON=' + str(cpu_python))
    print('Separate environments are ready. Voice assets, .env, services, and the robot were not changed.')


def main(argv=None):
    args = parse_arguments(argv)
    try:
        source, gpu, cpu, platform_id, platform = check_source_and_paths(args)
        if args.check_only:
            print('Speech source/platform check passed. No environments were created and no packages downloaded.')
            return 0
        install(args, source, gpu, cpu, platform_id, platform)
        return 0
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        print('error: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
