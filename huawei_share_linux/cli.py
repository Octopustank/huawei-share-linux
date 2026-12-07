# SPDX-License-Identifier: GPL-3.0-only
"""Command line front end for the Linux Huawei Share implementation."""
import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[0:0] = [str(ROOT), str(ROOT / 'platform_linux'), str(ROOT / 'vendor' / 'androp' / 'Sources'),
                 str(ROOT / 'vendor' / 'androp' / 'scripts')]

from platform_linux import compat
compat.install()

import platform_linux.engine as _engine_module
sys.modules['engine'] = _engine_module

import huawei_runtime
from platform_linux.fs import place_exclusive
huawei_runtime.place_exclusive = place_exclusive

from . import runtime
from .trust import TrustStore, normalize_identifier, short
from .service import DEFAULT_FOLDER, ServiceConfig
from .settings import DEFAULT_SETTINGS


DEFAULT_IDENTITY = '~/.local/share/huawei-share-linux/identity.pem'
DEFAULT_TRUST = '~/.config/huawei-share-linux/trusted.json'


def add_common(parser):
    parser.add_argument('--address', help='本机局域网 IPv4 地址，默认自动选择')
    parser.add_argument('--prefix', type=int, help='局域网前缀长度，默认自动或 24')
    parser.add_argument('--name', help='在手机上显示的本机名称')
    parser.add_argument('--identity', default=DEFAULT_IDENTITY, help='本机 Huawei 身份 PEM')
    parser.add_argument('--verbose', action='store_true', help='打印协议诊断')


def _dbus_client_command(args):
    import dbus
    import json
    try:
        bus = dbus.SessionBus()
        remote = bus.get_object('io.github.octopustank.HuaweiShare', '/io/github/octopustank/HuaweiShare')
        iface = dbus.Interface(remote, 'io.github.octopustank.HuaweiShare')
        if args.command == 'status':
            print(iface.GetState())
            return 0
        payload = json.dumps([str(Path(path).expanduser().resolve()) for path in args.files],
                              ensure_ascii=False)
        result = iface.RequestSend(payload)
        value = json.loads(result)
        if isinstance(value, dict) and value.get('error'):
            print(value['error'], file=sys.stderr)
            return 1
        return 0
    except Exception as error:
        print(f'华为分享服务未运行: {error}', file=sys.stderr)
        return 1


def main():
    parser = argparse.ArgumentParser(prog='huawei-share', description='Linux Huawei Share（仅文件）')
    sub = parser.add_subparsers(dest='command')

    receive = sub.add_parser('receive', aliases=['serve'], help='接收手机发来的文件')
    add_common(receive)
    receive.add_argument('--folder', default=DEFAULT_FOLDER, help='保存目录')
    receive.add_argument('--auto', action='store_true', help='自动接受所有设备（默认只自动接受已信任设备）')
    receive.add_argument('--trusted-only', action='store_true', help='只接受已登记信任设备，未知设备直接拒绝')
    receive.add_argument('--confirm-trusted', action='store_true', help='已信任设备也需要每次在电脑端确认')
    receive.add_argument('--learn', action='store_true', help='成功接收后自动把新设备登记为信任设备')
    receive.add_argument('--trust-file', default=DEFAULT_TRUST, help='信任设备列表文件')

    discover = sub.add_parser('discover', help='发现附近的华为设备')
    add_common(discover)
    discover.add_argument('--folder', default=DEFAULT_FOLDER, help='占位保存目录，不会写入')
    discover.add_argument('--seconds', type=int, default=30, help='监听秒数')

    send = sub.add_parser('send', help='向华为设备发送文件')
    add_common(send)
    send.add_argument('--folder', default=DEFAULT_FOLDER, help='占位目录，不会写入')
    send.add_argument('--wait', type=int, default=30, help='等待设备出现的秒数')
    send.add_argument('--peer', type=int, help='直接选择设备序号（从 1 开始）')
    send.add_argument('--photo', action='store_true', help='实验：按图片发送，手机会尝试图库预览（当前可能白屏，默认按文件发送）')
    send.add_argument('--as-file', action='store_true', help='兼容旧用法；现在默认就是按文件发送')
    send.add_argument('files', nargs='+', help='要发送的普通文件')

    daemon = sub.add_parser('daemon', help='运行常驻服务（供 GNOME 扩展和脚本调用）')
    add_common(daemon)
    daemon.add_argument('--folder', default=None, help='默认保存目录；不指定则用已保存的设置')
    daemon.add_argument('--trust-file', default=DEFAULT_TRUST, help='信任设备列表文件')
    daemon.add_argument('--settings-file', default=DEFAULT_SETTINGS, help='设置文件路径')
    daemon.add_argument('--default-presence', choices=('trusted', 'everyone', 'hidden'), default=None,
                        help='启动时的可见状态；不指定则用已保存的设置')
    daemon.add_argument('--confirm-trusted', action='store_true', help='已信任设备也每次确认')
    daemon.add_argument('--learn', action='store_true', help='成功接收后自动登记新设备')

    request_send = sub.add_parser('request-send', help='请求 GNOME 扩展弹出目标选择器（Nautilus 脚本用）')
    request_send.add_argument('files', nargs='+', help='要发送的普通文件')

    status = sub.add_parser('status', help='读取常驻服务状态（JSON）')

    pick_file = sub.add_parser('pick-file', help='打开文件选择器并请求发送')
    clipboard = sub.add_parser('clipboard-send', help='发送剪贴板中的文件或纯文本')

    trust = sub.add_parser('trust', help='管理接收信任设备')
    trust.add_argument('--file', default=DEFAULT_TRUST, help='信任设备列表文件')
    trust_action = trust.add_subparsers(dest='trust_action', required=True)
    trust_action.add_parser('list', help='列出已登记设备')
    trust_add = trust_action.add_parser('add', help='登记一个设备指纹')
    trust_add.add_argument('fingerprint', help='日志里的 huawei-key:... 指纹')
    trust_add.add_argument('--name', default='', help='本机显示名称')
    trust_remove = trust_action.add_parser('remove', help='移除一个设备')
    trust_remove.add_argument('fingerprint')

    args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        return 1
    if args.command == 'daemon':
        from .dbus_service import run_daemon
        config = ServiceConfig(name=args.name or '', folder=args.folder or '', identity=args.identity,
                               trust_file=args.trust_file, settings_file=args.settings_file,
                               address=args.address or '', prefix=args.prefix,
                               default_presence=args.default_presence or 'trusted',
                               explicit_presence=args.default_presence is not None,
                               confirm_trusted=args.confirm_trusted, learn=args.learn,
                               verbose=args.verbose)
        try:
            run_daemon(config)
        except Exception as error:
            print(f'无法启动 D-Bus 服务: {error}', file=sys.stderr)
            return 1
        return 0
    if args.command in ('request-send', 'status'):
        return _dbus_client_command(args)
    if args.command in ('pick-file', 'clipboard-send'):
        from . import ui
        return ui.pick_files() if args.command == 'pick-file' else ui.clipboard_send()
    if args.command == 'trust':
        store = TrustStore(args.file)
        if args.trust_action == 'list':
            entries = store.entries()
            if not entries:
                print('信任列表为空')
            for identifier, record in entries:
                print(f"{identifier}  {record.get('name') or '-'}  last_seen={record.get('last_seen') or '-'}")
        elif args.trust_action == 'add':
            try:
                identifier = store.add(args.fingerprint, args.name)
            except ValueError as error:
                print(error)
                return 1
            print(f'已登记: {identifier}')
        elif args.trust_action == 'remove':
            try:
                removed = store.remove(args.fingerprint)
            except ValueError as error:
                print(error)
                return 1
            print('已移除' if removed else '没有这个设备')
        return 0
    try:
        if args.command in ('receive', 'serve'):
            asyncio.run(runtime.serve(args))
        elif args.command == 'discover':
            asyncio.run(runtime.discover(args))
        elif args.command == 'send':
            asyncio.run(runtime.send(args))
    except KeyboardInterrupt:
        pass
    return 0
