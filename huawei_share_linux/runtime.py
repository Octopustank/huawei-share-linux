# SPDX-License-Identifier: GPL-3.0-only
"""Receive/send host around anDrop's Huawei Share protocol modules."""
import asyncio
import base64
import ipaddress
import os
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path[0:0] = [str(ROOT_DIR), str(ROOT_DIR / 'platform_linux'),
                 str(ROOT_DIR / 'vendor' / 'androp' / 'Sources'),
                 str(ROOT_DIR / 'vendor' / 'androp' / 'scripts')]

import platform_linux.engine as _engine_module
sys.modules['engine'] = _engine_module

import huawei_runtime
from platform_linux import (batch_receiver, folder_receive, folder_send,
                            network_routes, send_modes)
from .trust import TrustStore, normalize_identifier, short

batch_receiver.install_on_runtime(huawei_runtime)
folder_send.install_on_runtime(huawei_runtime)
folder_receive.install_on_runtime(huawei_runtime)


class Datagrams:
    """UDP 5684 transport: CoAP discovery datagrams and phone replies."""

    def __init__(self, address, network, deliver):
        self.address = address
        self.network = network
        self.deliver = deliver
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.sock.bind(('', 5684))
        try:
            membership = socket.inet_aton('224.0.0.1') + socket.inet_aton(address)
            self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
            self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address))
        except OSError:
            pass
        self._closed = False
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self):
        while not self._closed:
            try:
                data, (host, port) = self.sock.recvfrom(8193)
            except OSError:
                return
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                continue
            if len(data) > 8192 or host == self.address or ip not in self.network:
                continue
            self.deliver({'host': host, 'port': port, 'local': self.address,
                          'data': base64.b64encode(data).decode()})

    def send(self, host, data):
        if not data or self._closed:
            return
        if host == 'broadcast':
            target = str(self.network.broadcast_address)
        elif host == 'multicast':
            target = '224.0.0.1'
        else:
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                return
            if host == self.address or ip not in self.network:
                return
            target = host
        try:
            self.sock.sendto(data, (target, 5684))
        except OSError:
            pass

    def close(self):
        self._closed = True
        try:
            self.sock.close()
        except OSError:
            pass


class Engine:
    """The small slice of anDrop's host interface that HuaweiRuntime calls."""

    def __init__(self, name, folder, auto_accept=True, verbose=False, trust_store=None,
                 trusted_only=False, confirm_trusted=False, learn=False,
                 approval_handler=None, event_callback=None):
        self.name = name[:60]
        self.destination = str(Path(folder).expanduser().resolve())
        self.auto_accept = auto_accept
        self.verbose = verbose
        self.trust_store = trust_store
        self.trusted_only = trusted_only
        self.confirm_trusted = confirm_trusted
        self.learn = learn
        self.approval_handler = approval_handler
        self.event_callback = event_callback
        self.discovering = True
        self.huawei_enabled = True
        self.session = None
        self.decisions = {}
        self.sends = {}
        self.tasks = {}
        self.runtime = None
        self.loop = None
        self._shown = {}
        self._send_active = False
        self._progress = {}

    @property
    def busy(self):
        return self.session is not None or self._send_active

    def launch(self, coro):
        return asyncio.ensure_future(coro)

    def read_state(self):
        pass

    def start_outgoing(self, session, peer_id):
        if self._send_active:
            return False
        self._send_active = True
        return True

    async def reset(self, session):
        if self.session is session:
            self.session = None
        if session.get('direction') == 'send':
            self._send_active = False
        self._progress.pop(session.get('id'), None)

    async def approve_receive(self, session, offer):
        if self.approval_handler is not None:
            return await self.approval_handler(session, offer)
        count = session.get('count') or 1
        total = int(offer.get('totalSize') or 0)
        identifier = session.get('device_identifier') or ''
        known = bool(self.trust_store and self.trust_store.contains(identifier))
        print(f"\n[Huawei Share] 手机请求发送 {count} 个文件，共 {total} 字节")
        if known:
            print(f"[Huawei Share] 已信任设备: {session.get('peer')}  指纹 {short(identifier)}")
            self.trust_store.touch(identifier, session.get('peer'))
            if not self.confirm_trusted:
                return True
        else:
            shown = short(identifier) if identifier else '未收到设备指纹'
            print(f"[Huawei Share] 未信任设备: {session.get('peer')}  指纹 {shown}")
            if self.trusted_only:
                print('[Huawei Share] 当前为仅信任模式，拒绝该设备；不会下载文件。')
                return False
            if self.learn:
                print('[Huawei Share] 接受成功后会把这个设备登记到信任列表。')
        if self.auto_accept:
            print('[Huawei Share] 自动接受（请同时在手机上点确认）')
            return True
        answer = await asyncio.to_thread(input, '接受这次接收吗？[y/N] ')
        return answer.strip().lower() in ('y', 'yes')

    def progress(self, session, done, total):
        if not total:
            return
        sid = session.get('id')
        now = time.monotonic()
        last = self._progress.get(sid)
        if last and last[1] == done and done == total:
            return
        if last and now - last[0] < 0.8 and done != total:
            return
        self._progress[sid] = (now, done)
        percent = min(100, int(done * 100 / total))
        print(f"[Huawei Share] {'接收' if session.get('direction') == 'receive' else '发送'} {percent}% ({done}/{total})")
        if self.event_callback is not None:
            try:
                self.event_callback(session, 'progress', {'done': done, 'total': total})
            except Exception:
                pass

    def complete_received_files(self, session, files, count, total):
        print(f"\n[Huawei Share] 接收完成：{count} 个文件，共 {total} 字节")
        for item in files:
            path = item.get('path') if isinstance(item, dict) else str(item)
            size = item.get('bytes') if isinstance(item, dict) else ''
            digest = item.get('sha256') if isinstance(item, dict) else ''
            print(f"  保存: {path}  {size} bytes  sha256={digest}")
        identifier = session.get('device_identifier') or ''
        if session.pop('trust_after_success', False) and self.trust_store and identifier:
            try:
                self.trust_store.add(identifier, session.get('peer'))
                print(f"[Huawei Share] 已登记信任设备: {session.get('peer')}  指纹 {short(identifier)}")
            except ValueError:
                pass
        if self.learn and self.trust_store and identifier and not self.trust_store.contains(identifier):
            try:
                self.trust_store.add(identifier, session.get('peer'))
                print(f"[Huawei Share] 已登记信任设备: {session.get('peer')}  指纹 {short(identifier)}")
            except ValueError:
                pass
        if self.event_callback is not None:
            try:
                self.event_callback(session, 'received', {'count': count, 'total': total, 'files': files})
            except Exception:
                pass

    def update(self, session, state, **kw):
        direction = session.get('direction')
        if direction == 'send':
            if state == 'preparing' and 'total' in kw:
                print(f"[Huawei Share] 准备发送 {kw.get('count', '')} 个文件")
            elif state == 'waiting':
                print('[Huawei Share] 等待手机确认接收')
            elif state == 'complete':
                print(f"[Huawei Share] 发送完成：{kw.get('count', '')} 个文件，{kw.get('total', '')} 字节")
            elif state in ('failed', 'declined', 'cancelled'):
                label = {'failed': '失败', 'declined': '被拒绝', 'cancelled': '已取消'}.get(state, state)
                print(f"[Huawei Share] 发送{label}: {kw.get('detail', '')}")
        else:
            if state in ('declined', 'cancelled', 'failed'):
                label = {'declined': '被拒绝', 'cancelled': '已取消', 'failed': '失败'}.get(state, state)
                print(f"[Huawei Share] 接收{label}: {kw.get('detail', '')}")
        if self.event_callback is not None:
            try:
                self.event_callback(session, state, kw)
            except Exception:
                pass
        if state == 'failed' and direction == 'send' and self.verbose:
            import traceback
            traceback.print_exc()

    def publish_peers(self):
        if self.runtime is None:
            return
        now = {}
        for peer in self.runtime.visible_peers():
            now['hw:' + peer['id']] = peer
        for key, peer in now.items():
            if key not in self._shown:
                print(f"[Huawei Share] 发现设备: {peer.get('name') or 'Huawei'} ({peer.get('kind') or 'device'})")
        for key in [key for key in self._shown if key not in now]:
            print(f"[Huawei Share] 设备离开: {self._shown[key]}")
        self._shown = {key: peer.get('name') or 'Huawei' for key, peer in now.items()}


def _emit_factory(holder, verbose):
    discovery_state = {'enabled': None}

    def emit(event, **data):
        if event == 'huawei_datagram':
            transport = holder.get('datagrams')
            if transport is not None:
                try:
                    transport.send(data.get('host', ''), base64.b64decode(data.get('data', '')))
                except (ValueError, TypeError):
                    pass
        elif event == 'diagnostic':
            if verbose or data.get('detail') in ('huawei_receive_failed', 'huawei_send_failed'):
                print('[Huawei Share] diagnostic: ' + ' '.join(f'{key}={value}' for key, value in data.items()),
                      flush=True)
        elif event == 'huawei_discovery':
            enabled = bool(data.get('enabled'))
            if discovery_state['enabled'] != enabled:
                discovery_state['enabled'] = enabled
                print(f"[Huawei Share] 发现服务: {'开启' if enabled else '关闭'}")
    return emit


def _setup(args):
    if getattr(args, 'command', None) == 'send':
        os.environ['HUASHARE_SEND_TYPE'] = 'file' if getattr(args, 'as_file', False) else 'auto'
    else:
        os.environ.pop('HUASHARE_SEND_TYPE', None)
    if getattr(args, 'verbose', False):
        os.environ['HUASHARE_DEBUG'] = '1'
    else:
        os.environ.pop('HUASHARE_DEBUG', None)
    detected = network_routes.detect_address()
    if args.address:
        address = args.address
        prefix = args.prefix or 24
    elif detected:
        _, address, prefix = detected
    else:
        raise SystemExit('找不到可用的局域网 IPv4 地址，请用 --address 指定。')
    try:
        network = ipaddress.IPv4Network(f'{address}/{prefix}', strict=False)
    except ValueError:
        raise SystemExit(f'地址或前缀无效: {address}/{prefix}')
    os.environ['HUASHARE_ADDRESS'] = address
    os.environ['HUASHARE_PREFIX'] = str(prefix)

    folder = Path(args.folder).expanduser().resolve()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        # The daemon keeps running with an unusable folder: the folder is
        # re-checked before every transfer and the failure is reported there.
        if not getattr(args, 'tolerate_folder_error', False):
            raise
    identity = Path(args.identity).expanduser().resolve()
    identity.parent.mkdir(parents=True, exist_ok=True)
    trust_store = None
    trust_file = getattr(args, 'trust_file', '')
    if trust_file:
        trust_store = TrustStore(trust_file)

    engine = Engine(args.name or socket.gethostname(), folder, auto_accept=getattr(args, 'auto', False),
                    verbose=args.verbose, trust_store=trust_store,
                    trusted_only=getattr(args, 'trusted_only', False),
                    confirm_trusted=getattr(args, 'confirm_trusted', False),
                    learn=getattr(args, 'learn', False))
    loop = asyncio.get_running_loop()
    engine.loop = loop
    holder = {}
    emit = _emit_factory(holder, args.verbose)
    runtime = huawei_runtime.HuaweiRuntime(engine, emit)
    runtime.identity_path = identity
    engine.runtime = runtime
    datagrams = Datagrams(address, network, lambda obj: loop.call_soon_threadsafe(runtime.datagram, obj))
    holder['datagrams'] = datagrams
    task = asyncio.ensure_future(runtime.run())
    return engine, runtime, datagrams, task, address, prefix, folder, identity


async def serve(args):
    engine, runtime, datagrams, task, address, prefix, folder, identity = _setup(args)
    print(f'[Huawei Share] 本机地址: {address}/{prefix}')
    print(f'[Huawei Share] 保存目录: {folder}')
    print(f'[Huawei Share] 身份文件: {identity}')
    print(f'[Huawei Share] 名称: {engine.name}')
    if engine.trust_store:
        count = len(engine.trust_store.entries())
        print(f'[Huawei Share] 信任设备: {count} 台  ({"仅信任模式" if engine.trusted_only else "所有人可请求"})')
        if engine.trusted_only and count == 0:
            print('[Huawei Share] 警告: 仅信任模式且信任列表为空，所有设备都会被拒绝。')
    print('[Huawei Share] 已开始监听 UDP 5684，等待手机发现；Ctrl-C 退出。')
    try:
        await asyncio.Event().wait()
    finally:
        runtime.cancel()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        datagrams.close()
        print('\n[Huawei Share] 已退出')


async def discover(args):
    engine, runtime, datagrams, task, address, prefix, folder, identity = _setup(args)
    print(f'[Huawei Share] 在 {address}/{prefix} 上监听 {args.seconds} 秒，请在手机上打开华为分享。')
    deadline = time.monotonic() + args.seconds
    last = set()
    try:
        while time.monotonic() < deadline:
            peers = runtime.visible_peers()
            current = {peer['id'] for peer in peers}
            if current != last:
                last = current
                if peers:
                    for peer in peers:
                        print(f"  {peer.get('name') or 'Huawei'}  类型={peer.get('kind') or '?'}  品牌={peer.get('brand') or '?'}")
                else:
                    print('  （还没有发现设备）')
            await asyncio.sleep(0.5)
    finally:
        runtime.cancel()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        datagrams.close()


async def send(args):
    engine, runtime, datagrams, task, address, prefix, folder, identity = _setup(args)
    files = []
    for item in args.files:
        raw = Path(item).expanduser()
        if raw.is_symlink():
            raise SystemExit(f'不能发送符号链接: {raw}')
        path = raw.resolve()
        if not (path.is_file() or path.is_dir()):
            raise SystemExit(f'不是普通文件或文件夹: {path}')
        files.append(path)
    print(f'[Huawei Share] 本机地址: {address}/{prefix}，等待手机出现在列表中（最多 {args.wait} 秒）')
    deadline = time.monotonic() + args.wait
    peers = []
    try:
        while time.monotonic() < deadline:
            peers = runtime.visible_peers()
            if peers:
                break
            await asyncio.sleep(0.5)
        if not peers:
            print('[Huawei Share] 没有发现华为设备。请在手机上打开华为分享，保持亮屏并连接同一 Wi-Fi。')
            return
        print('[Huawei Share] 发现的设备:')
        for index, peer in enumerate(peers, 1):
            print(f"  {index}. {peer.get('name') or 'Huawei'}  类型={peer.get('kind') or '?'}")
        if args.peer:
            index = args.peer - 1
            if not 0 <= index < len(peers):
                raise SystemExit('--peer 序号超出范围')
            peer = peers[index]
        elif len(peers) == 1:
            peer = peers[0]
        else:
            choice = await asyncio.to_thread(input, '选择设备序号: ')
            try:
                index = int(choice) - 1
                peer = peers[index]
            except (ValueError, IndexError):
                raise SystemExit('无效的设备序号')
        print(f"[Huawei Share] 向 {peer.get('name') or 'Huawei'} 发送 {len(files)} 个项目")
        await send_modes.send_files(runtime, peer['id'], files,
                                    peer.get('name') or 'Huawei', uuid.uuid4().hex)
    finally:
        runtime.cancel()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        datagrams.close()
