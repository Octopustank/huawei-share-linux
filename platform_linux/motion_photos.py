# SPDX-License-Identifier: GPL-3.0-only
"""Minimal live-photo adapter for the Linux implementation.

anDrop's Huawei runtime awaits both functions. Huawei Share file transfer does
not need Apple Live Photo conversion, so ordinary files pass through unchanged.
"""
from pathlib import Path


async def prepare_send(paths, folder, target='huawei'):
    return [Path(path) for path in paths]


async def materialize_received(files, report=None):
    result = []
    for item in files:
        if isinstance(item, dict):
            result.append(item)
        else:
            result.append({'path': str(item)})
    return result
