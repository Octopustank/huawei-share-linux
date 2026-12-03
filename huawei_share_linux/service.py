# SPDX-License-Identifier: GPL-3.0-only
"""Long-running Huawei Share service and its IPC-independent state machine."""
import asyncio
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from . import runtime as rt
from .trust import short

API_VERSION = 1
SERVICE_VERSION = '0.2.0'


@dataclass
class ServiceConfig:
    name: str = ''
    folder: str = '~/Downloads'
    identity: str = '~/.local/share/huawei-share-linux/identity.pem'
    trust_file: str = '~/.config/huawei-share-linux/trusted.json'
    address: str = ''
    prefix: int | None = None
    default_presence: str = 'trusted'
    auto_accept: bool = False
    confirm_trusted: bool = False
    learn: bool = False
    verbose: bool = False
    send_as_file: bool = True


class HuaweiService:
    def __init__(self, config: ServiceConfig):
        self.config = config
        self.engine = None
        self.runtime = None
        self.datagrams = None
        self._task = None
        self._loop = None
        self._presence = config.default_presence
        self._presence_deadline = 0.0
        self._presence_task = None
        self._event_sink = None
        self._started = False
        self._folder_error = ''
        self._folder_task = None
        self._approvals = {}
        self._pending_sends = {}
        self._last_transfer = None
        self._event_seq = 0

    def set_event_sink(self, sink):
        """sink(name: str, payload: dict) is called from the asyncio thread."""
        self._event_sink = sink

    def _emit(self, name, payload):
        if self._event_sink is not None:
            try:
                self._event_sink(name, payload)
            except Exception:
                pass

    def _next_event(self):
        self._event_seq += 1
        return self._event_seq

    def _on_engine_event(self, session, state, extra):
        direction = session.get('direction')
        if state == 'received':
            seq = self._next_event()
            payload = {'seq': seq, 'direction': 'receive', 'ok': True,
                       'count': extra.get('count', 0), 'total': extra.get('total', 0),
                       'files': extra.get('files', []), 'peer': session.get('peer', '')}
            self._last_transfer = {**payload, 'state': 'complete'}
            self._emit('TransferFinished', payload)
        elif state in ('failed', 'declined', 'cancelled'):
            seq = self._next_event()
            payload = {'seq': seq, 'direction': direction or 'receive', 'ok': False,
                       'state': state, 'detail': extra.get('detail', ''),
                       'peer': session.get('peer', '')}
            self._last_transfer = payload
            self._emit('TransferFinished', payload)
        elif direction == 'send' and state == 'complete':
            seq = self._next_event()
            payload = {'seq': seq, 'direction': 'send', 'ok': True,
                       'count': extra.get('count', 0), 'total': extra.get('total', 0),
                       'peer': session.get('peer', '')}
            self._last_transfer = {**payload, 'state': 'complete'}
            self._emit('TransferFinished', payload)
        else:
            self._emit('StateChanged', self.get_state())

    def _apply_presence(self):
        if self.engine is None:
            return
        if self._presence == 'hidden':
            self.engine.huawei_enabled = False
            self.engine.trusted_only = True
        elif self._presence == 'trusted':
            self.engine.huawei_enabled = True
            self.engine.trusted_only = True
        else:
            self.engine.huawei_enabled = True
            self.engine.trusted_only = False

    async def start(self):
        self._loop = asyncio.get_running_loop()
        args = SimpleNamespace(
            command='daemon', address=self.config.address, prefix=self.config.prefix,
            name=self.config.name or None, identity=self.config.identity,
            verbose=self.config.verbose, folder=self.config.folder,
            trust_file=self.config.trust_file, auto=self.config.auto_accept,
            trusted_only=self.config.default_presence == 'trusted',
            confirm_trusted=self.config.confirm_trusted, learn=self.config.learn,
        )
        (self.engine, self.runtime, self.datagrams, self._task,
         self.address, self.prefix, self.folder, self.identity) = rt._setup(args)
        self.engine.approval_handler = self._approve
        self.engine.event_callback = self._on_engine_event
        self._apply_presence()
        self._started = True
        self._folder_task = asyncio.create_task(self._watch_folder())

    async def stop(self):
        if not self._started:
            return
        if self._presence_task is not None:
            self._presence_task.cancel()
        if self._folder_task is not None:
            self._folder_task.cancel()
        try:
            self.runtime.cancel()
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        finally:
            self.datagrams.close()
            self._started = False

    async def set_presence(self, mode, seconds=0):
        if mode not in ('everyone', 'trusted', 'hidden'):
            raise ValueError('presence must be everyone, trusted or hidden')
        if self._presence_task is not None:
            self._presence_task.cancel()
            self._presence_task = None
        self._presence = mode
        self._presence_deadline = time.monotonic() + seconds if seconds else 0.0
        self._apply_presence()
        if seconds:
            self._presence_task = asyncio.create_task(self._expire_presence(seconds))
        self._emit('StateChanged', self.get_state())

    async def _expire_presence(self, seconds):
        try:
            await asyncio.sleep(seconds)
            fallback = self.config.default_presence if self.config.default_presence != 'everyone' else 'trusted'
            await self.set_presence(fallback, 0)
        except asyncio.CancelledError:
            raise

    def get_state(self):
        peers = []
        if self.runtime is not None:
            peers = [{'id': p['id'], 'name': p.get('name', ''), 'kind': p.get('kind', ''),
                      'brand': p.get('brand', '')} for p in self.runtime.visible_peers()]
        remaining = max(0, int(self._presence_deadline - time.monotonic())) if self._presence_deadline else 0
        return {
            'api_version': API_VERSION,
            'service_version': SERVICE_VERSION,
            'device_name': self.engine.name if self.engine else '',
            'presence': self._presence,
            'remaining_seconds': remaining,
            'receive_folder': str(self.folder) if getattr(self, 'folder', None) else '',
            'receive_folder_error': self._folder_error,
            'send_as_file': bool(self.config.send_as_file),
            'trusted_count': len(self.engine.trust_store.entries()) if self.engine and self.engine.trust_store else 0,
            'peers': peers,
            'busy': bool(self.engine.busy) if self.engine else False,
            'pending_approvals': [dict(value[2]) for value in self._approvals.values()],
            'pending_sends': list(self._pending_sends.values()),
            'last_transfer': self._last_transfer,
        }

    def list_trusted(self):
        if self.engine is None or self.engine.trust_store is None:
            return []
        return [{'id': identifier, 'name': record.get('name', ''),
                 'last_seen': record.get('last_seen', 0)}
                for identifier, record in self.engine.trust_store.entries()]

    def remove_trusted(self, identifier):
        if self.engine is None or self.engine.trust_store is None:
            return False
        return self.engine.trust_store.remove(identifier)

    def clear_trusted(self):
        if self.engine is None or self.engine.trust_store is None:
            return 0
        return self.engine.trust_store.clear()

    def set_receive_folder(self, value):
        target = Path(value).expanduser().resolve()
        try:
            target.mkdir(parents=True, exist_ok=True)
            if not target.is_dir() or not os.access(target, os.W_OK):
                raise OSError('目录不存在或不可写')
        except OSError as error:
            self._folder_error = str(error)
            self._emit('StateChanged', self.get_state())
            return False
        self.folder = target
        if self.engine is not None:
            self.engine.destination = target
        self._folder_error = ''
        self._emit('StateChanged', self.get_state())
        return True

    async def _watch_folder(self):
        while True:
            try:
                await asyncio.sleep(5)
                target = Path(self.folder)
                target.mkdir(parents=True, exist_ok=True)
                if not target.is_dir() or not os.access(target, os.W_OK):
                    raise OSError('目录不存在或不可写')
                if self._folder_error:
                    self._folder_error = ''
                    self._emit('StateChanged', self.get_state())
            except asyncio.CancelledError:
                raise
            except OSError as error:
                if str(error) != self._folder_error:
                    self._folder_error = str(error)
                    self._emit('StateChanged', self.get_state())

    def request_send(self, uris):
        paths = _paths(uris)
        if not paths:
            raise ValueError('没有可选择发送的文件')
        request_id = uuid.uuid4().hex
        payload = {
            'id': request_id,
            'files': [str(path) for path in paths],
            'names': [path.name for path in paths],
        }
        self._pending_sends[request_id] = payload
        self._emit('SendRequested', payload)
        return request_id

    def begin_send(self, uris, peer_id, request_id=None, send_as_file=None):
        paths = _paths(uris)
        if not paths:
            raise ValueError('没有可选择发送的文件')
        request_id = request_id or uuid.uuid4().hex
        self._pending_sends.pop(request_id, None)
        if send_as_file is None:
            send_as_file = self.config.send_as_file
        self._loop.call_soon_threadsafe(
            lambda: self._loop.create_task(self._send(request_id, paths, peer_id, bool(send_as_file))))
        return request_id

    async def _send(self, request_id, paths, peer_id, send_as_file=True):
        os.environ['HUASHARE_SEND_TYPE'] = 'file' if send_as_file else 'photo'
        peer = next((p for p in self.runtime.visible_peers() if p['id'] == peer_id), None)
        if peer is None:
            payload = {'seq': self._next_event(), 'direction': 'send', 'ok': False,
                       'state': 'failed', 'detail': 'device unavailable', 'peer': ''}
            self._last_transfer = payload
            self._emit('TransferFinished', payload)
            return
        try:
            await self.runtime.send(peer_id, paths, peer.get('name') or 'Huawei', request_id)
        except Exception as error:
            payload = {'seq': self._next_event(), 'direction': 'send', 'ok': False,
                       'state': 'failed', 'detail': str(error), 'peer': peer.get('name', '')}
            self._last_transfer = payload
            self._emit('TransferFinished', payload)

    async def _approve(self, session, offer):
        identifier = session.get('device_identifier') or ''
        known = bool(self.engine.trust_store and self.engine.trust_store.contains(identifier))
        if known:
            self.engine.trust_store.touch(identifier, session.get('peer'))
            return not self.engine.confirm_trusted
        if self.engine.trusted_only:
            return False
        if self.config.auto_accept:
            return True
        request_id = uuid.uuid4().hex
        future = self._loop.create_future()
        approval = {
            'id': request_id,
            'peer': session.get('peer', ''),
            'fingerprint': identifier,
            'short_fingerprint': short(identifier) if identifier else '',
            'count': session.get('count', 0),
            'total': int(offer.get('totalSize') or 0),
        }
        self._approvals[request_id] = (future, session, approval)
        self._emit('ApprovalRequested', approval)
        try:
            action = await asyncio.wait_for(future, timeout=120)
        except asyncio.TimeoutError:
            action = 'reject'
        finally:
            self._approvals.pop(request_id, None)
        if action == 'trust':
            session['trust_after_success'] = True
            return True
        return action == 'once'

    def respond_approval(self, request_id, action):
        entry = self._approvals.get(request_id)
        if entry is None:
            return False
        future, _session, _approval = entry
        if action not in ('trust', 'once', 'reject'):
            action = 'reject'
        if not future.done():
            self._loop.call_soon_threadsafe(future.set_result, action)
        return True


def _paths(uris):
    result = []
    for value in uris:
        text = str(value)
        if text.startswith('file://'):
            from urllib.parse import unquote, urlparse
            parsed = urlparse(text)
            text = unquote(parsed.path)
        raw = Path(text).expanduser()
        if raw.is_symlink():
            raise ValueError(f'不是普通文件: {raw}')
        path = raw.resolve()
        if not path.is_file():
            raise ValueError(f'不是普通文件: {path}')
        result.append(path)
    return result
