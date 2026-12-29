# SPDX-License-Identifier: GPL-3.0-only
"""Minimal engine module for anDrop's Huawei-only code paths.

anDrop's full engine.py is the macOS application's JSON-lines host. The
Huawei runtime only needs t(), TransferError, transfer_error_detail() and the
--huawei-send entry point, so this file supplies those without pulling the
MTA/QuickShare engine or its macOS GUI dependencies.
"""
import os
import sys


def t(en, zh):
    return zh if os.environ.get('LANG', '').lower().startswith('zh') else en


class TransferError(ValueError):
    pass


def transfer_error_detail(error, receiving=True):
    text = str(error)
    if 'deadline' in text or 'closed' in text or 'incomplete' in text:
        return t('The connection to the phone was interrupted. Keep both devices on the same Wi-Fi and try again.',
                 '与手机的连接已中断。请让两台设备保持连接同一 Wi-Fi 后重试。')
    return t('Huawei Share could not complete this transfer. Check that the phone is unlocked and on the same Wi-Fi.',
             '华为分享未能完成传输。请确认手机已解锁并连接同一 Wi-Fi。')


def main():
    sys.modules.setdefault('engine', sys.modules[__name__])
    if sys.argv[1:2] == ['--huawei-send']:
        from platform_linux import compat, folder_send, send_modes
        compat.install()
        import huawei_runtime
        huawei_runtime.place_exclusive = _place_exclusive
        original_protocol = huawei_runtime.protocol

        def protocol(name):
            module = original_protocol(name)
            if name == 'huawei-transfer-probe':
                folder_send.install_probe_hooks(module)
                send_modes.install_probe_hooks(
                    module, os.environ.get('HUASHARE_SEND_TYPE', 'auto'))
            return module

        huawei_runtime.protocol = protocol
        huawei_runtime.send_worker()
        return
    raise SystemExit('engine helper only supports --huawei-send')


def _place_exclusive(source, destination):
    from .fs import place_exclusive
    return place_exclusive(source, destination)
