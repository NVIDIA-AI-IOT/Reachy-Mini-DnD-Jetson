#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Install the pinned CPU YuNet weights; no camera, robot, or model is started."""
import argparse
import hashlib
import os
from pathlib import Path
import tempfile
import urllib.request

MODEL_URL = ('https://huggingface.co/opencv/face_detection_yunet/resolve/'
             '3cc26e7f1014a5ee5d74a42acee58bafc9d0a310/face_detection_yunet_2023mar.onnx')
MODEL_SHA256 = '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'
MODEL_SIZE = 232589


def verify(path):
    return (path.is_file() and path.stat().st_size == MODEL_SIZE
            and hashlib.sha256(path.read_bytes()).hexdigest() == MODEL_SHA256)


def install(path):
    path = Path(path).expanduser()
    if not path.is_absolute():
        raise ValueError('Use an absolute model path.')
    if path.exists():
        if not verify(path):
            raise ValueError('Existing model does not match the pinned YuNet checksum; choose a new path.')
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with urllib.request.urlopen(MODEL_URL, timeout=30) as response:
            data = response.read(MODEL_SIZE + 1)
        if len(data) != MODEL_SIZE or hashlib.sha256(data).hexdigest() != MODEL_SHA256:
            raise ValueError('Downloaded model failed its size/checksum verification.')
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.yunet-', delete=False) as output:
            temporary = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        # Refuse to replace another file created while the download was running.
        os.link(temporary, path)
        return path
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True, help='Absolute destination for YuNet ONNX weights.')
    args = parser.parse_args()
    path = install(args.model)
    print(f'Verified YuNet model: {path}')
    print(f'SHA256: {MODEL_SHA256}')


if __name__ == '__main__':
    main()
