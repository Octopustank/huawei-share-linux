# SPDX-License-Identifier: GPL-3.0-only
"""Patch macOS-only assumptions in anDrop's Huawei sender on Linux."""
import platform
import subprocess

from .nc import NcSocket

_applied = False


def install():
    global _applied
    if _applied:
        return
    _applied = True

    # auth.capabilities() reports this string to the phone. The working
    # Apple-compatible path expects a Mac; Linux x86_64 is not what the phone
    # was tested against.
    platform.mac_ver = lambda *args: ('15.0', ('', '', ''), 'arm64')

    original_popen = subprocess.Popen

    class Popen(original_popen):
        def __new__(cls, args, *rest, **kwargs):
            if isinstance(args, (list, tuple)) and args and str(args[0]) == '/usr/bin/nc':
                return NcSocket(args[-2], args[-1])
            return super().__new__(cls)

        def __init__(self, args, *rest, **kwargs):
            if isinstance(args, (list, tuple)) and '--huawei-send' in [str(value) for value in args]:
                if kwargs.get('stdout') is subprocess.DEVNULL:
                    kwargs['stdout'] = None
                if kwargs.get('stderr') is subprocess.DEVNULL:
                    kwargs['stderr'] = None
            super().__init__(args, *rest, **kwargs)

    subprocess.Popen = Popen
    original_run = subprocess.run

    def run(args, *rest, **kwargs):
        if isinstance(args, (list, tuple)) and args and str(args[0]) == '/sbin/route':
            return subprocess.CompletedProcess(args, 0, stdout='   interface: en0\n', stderr='')
        return original_run(args, *rest, **kwargs)

    subprocess.run = run
