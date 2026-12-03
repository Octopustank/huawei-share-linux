# SPDX-License-Identifier: GPL-3.0-only
"""Local Huawei Share receive trust list.

Only the SHA-256 of the phone's canonical DER RSA public key is stored, never
the key itself, a name, an IP address or an account. The fingerprint is learned
from a successfully authenticated encrypted offer, which proves possession of
the private key for that transfer.
"""
import json
import os
import tempfile
import time
from pathlib import Path

PREFIX = 'huawei-key:'
_HEX = set('0123456789abcdef')


def normalize_identifier(value):
    text = str(value or '').strip().lower()
    if text.startswith(PREFIX):
        text = text[len(PREFIX):]
    if len(text) != 64 or any(char not in _HEX for char in text):
        raise ValueError('设备指纹必须是 64 位十六进制，或 huawei-key: 加 64 位十六进制')
    return PREFIX + text


def short(identifier):
    try:
        normalized = normalize_identifier(identifier)
    except ValueError:
        return 'invalid'
    return normalized[len(PREFIX):len(PREFIX) + 12]


class TrustStore:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.devices = {}
        self._load()

    def _load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            devices = data.get('devices', {}) if isinstance(data, dict) else {}
            for identifier, record in devices.items():
                normalized = normalize_identifier(identifier)
                if isinstance(record, dict):
                    self.devices[normalized] = {
                        'name': str(record.get('name', ''))[:80],
                        'added': int(record.get('added', 0) or 0),
                        'last_seen': int(record.get('last_seen', 0) or 0),
                    }
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            raise SystemExit(f'信任文件无法解析: {self.path}')

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({'version': 1, 'devices': self.devices}, ensure_ascii=False, indent=2) + '\n'
        descriptor, temporary = tempfile.mkstemp(prefix='.trusted-', dir=self.path.parent)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def contains(self, identifier):
        try:
            return normalize_identifier(identifier) in self.devices
        except ValueError:
            return False

    def touch(self, identifier, name=''):
        try:
            normalized = normalize_identifier(identifier)
        except ValueError:
            return
        record = self.devices.get(normalized)
        if record is None:
            return
        record['last_seen'] = int(time.time())
        if name:
            record['name'] = str(name)[:80]
        self._save()

    def add(self, identifier, name=''):
        normalized = normalize_identifier(identifier)
        now = int(time.time())
        existing = self.devices.get(normalized)
        self.devices[normalized] = {
            'name': str(name or (existing or {}).get('name', ''))[:80],
            'added': int((existing or {}).get('added', now)),
            'last_seen': int((existing or {}).get('last_seen', 0)),
        }
        self._save()
        return normalized

    def remove(self, identifier):
        normalized = normalize_identifier(identifier)
        if normalized not in self.devices:
            return False
        del self.devices[normalized]
        self._save()
        return True

    def clear(self):
        count = len(self.devices)
        self.devices.clear()
        self._save()
        return count

    def entries(self):
        return sorted(self.devices.items(), key=lambda item: item[1].get('added', 0))
