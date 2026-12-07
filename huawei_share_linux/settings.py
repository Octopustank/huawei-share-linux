# SPDX-License-Identifier: GPL-3.0-only
"""Persistent service settings that must survive a daemon restart.

Only the receive folder and whether the device is discoverable are kept. The
temporary "everyone can send" window carries a countdown and is deliberately
not persisted: a restart falls back to the conservative "shared devices
only" state.
"""
import json
import os
import tempfile
from pathlib import Path

DEFAULT_SETTINGS = '~/.config/huawei-share-linux/settings.json'


class Settings:
    def __init__(self, path=DEFAULT_SETTINGS):
        self.path = Path(path).expanduser()
        self.receive_folder = ''
        self.visible = True
        self._load()

    def _load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        folder = data.get('receive_folder')
        if isinstance(folder, str) and folder.strip():
            self.receive_folder = folder.strip()
        self.visible = bool(data.get('visible', True))

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({'version': 1, 'receive_folder': self.receive_folder,
                              'visible': self.visible},
                             ensure_ascii=False, indent=2) + '\n'
        descriptor, temporary = tempfile.mkstemp(prefix='.settings-', dir=self.path.parent)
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

    def set_receive_folder(self, folder):
        self.receive_folder = str(folder)
        self._save()

    def set_visible(self, visible):
        self.visible = bool(visible)
        self._save()
