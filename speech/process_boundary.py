# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fail-closed checks for the two speech processes (not an OS security sandbox)."""
import importlib.abc
import os
from pathlib import Path
import sys

PRONUNCIATION_MODULES = ('kokoro_onnx', 'phonemizer', 'espeakng_loader')
GPU_MODULES = ('onnxruntime', 'torch', 'cupy', 'tensorrt', 'pycuda', 'jax', 'tensorflow', 'kokoro_onnx')
GPU_LIBRARIES = ('libcuda.', 'libcudart', 'libcublas', 'libcufft', 'libcurand',
                 'libcusolver', 'libcusparse', 'libcudnn', 'libnvrtc', 'libnvinfer',
                 'libonnxruntime_providers_cuda', 'libonnxruntime_providers_tensorrt')


def snapshot(role):
    if role not in ('synthesis', 'phonemizer'):
        raise ValueError('Unknown speech process role')
    # A Linux process map is required: module names alone miss ctypes/dlopen.
    libraries = sorted({line.split(maxsplit=5)[5] for line in Path('/proc/self/maps').read_text().splitlines()
                        if len(line.split(maxsplit=5)) == 6 and '/' in line and any(marker in line.lower()
                           for marker in (*GPU_LIBRARIES, 'libespeak'))})
    modules = sorted({name.split('.')[0] for name in sys.modules
                      if name.split('.')[0] in (*PRONUNCIATION_MODULES, *GPU_MODULES)})
    blocked = PRONUNCIATION_MODULES if role == 'synthesis' else GPU_MODULES
    forbidden_libraries = [path for path in libraries if (
        'libespeak' in path.lower() if role == 'synthesis' else
        any(marker in path.lower() for marker in GPU_LIBRARIES))]
    return {'role': role, 'pid': os.getpid(), 'modules': modules, 'libraries': libraries,
            'forbidden_modules': sorted(set(modules).intersection(blocked)),
            'forbidden_libraries': forbidden_libraries}


def assert_clean(role):
    report = snapshot(role)
    if report['forbidden_modules'] or report['forbidden_libraries']:
        raise RuntimeError(f'Speech process separation failed: {role}; '
                           f'modules={report["forbidden_modules"]}; '
                           f'libraries={report["forbidden_libraries"]}')
    return report


class _ImportBoundary(importlib.abc.MetaPathFinder):
    def __init__(self, role):
        self.role = role
        self.blocked = PRONUNCIATION_MODULES if role == 'synthesis' else GPU_MODULES

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in self.blocked:
            raise ImportError(f'{fullname} is forbidden in the {self.role} speech process')
        return None


def install_boundary(role):
    assert_clean(role)
    if not any(isinstance(finder, _ImportBoundary) and finder.role == role for finder in sys.meta_path):
        sys.meta_path.insert(0, _ImportBoundary(role))
