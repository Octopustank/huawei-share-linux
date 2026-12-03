# SPDX-License-Identifier: GPL-3.0-only
"""Small GTK4 helpers for file picking and clipboard sharing."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gio, GLib, Gtk


def _request_send(paths):
    import dbus
    try:
        bus = dbus.SessionBus()
        remote = bus.get_object('io.github.octopustank.HuaweiShare',
                                '/io/github/octopustank/HuaweiShare')
        iface = dbus.Interface(remote, 'io.github.octopustank.HuaweiShare')
        result = iface.RequestSend(json.dumps([str(path) for path in paths], ensure_ascii=False))
        value = json.loads(result)
        if isinstance(value, dict) and value.get('error'):
            raise RuntimeError(value['error'])
    except Exception as error:
        print(f'华为分享服务未运行: {error}', file=sys.stderr)
        return False
    return True


def _file_paths_from_uri_list(text):
    paths = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('file://'):
            line = unquote(urlparse(line).path)
        path = Path(line).expanduser()
        if path.is_file() and not path.is_symlink():
            paths.append(path)
    return paths


def _clipboard_text(mime):
    commands = [
        ['wl-paste', '--no-newline', '--type', mime],
        ['xclip', '-selection', 'clipboard', '-t', mime, '-o'],
    ]
    for command in commands:
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=3)
            if result.returncode == 0:
                return result.stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
    return ''


def clipboard_send():
    text = _clipboard_text('text/uri-list')
    paths = _file_paths_from_uri_list(text)
    if not paths:
        plain = _clipboard_text('text/plain')
        if not plain:
            print('剪贴板里没有文件或文本', file=sys.stderr)
            return 1
        folder = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'huawei-share' / 'outbox'
        folder.mkdir(parents=True, exist_ok=True)
        name = 'clipboard-' + GLib.DateTime.new_now_local().format('%Y%m%d-%H%M%S') + '.txt'
        path = folder / name
        path.write_text(plain, encoding='utf-8')
        paths = [path]
    return 0 if _request_send(paths) else 1


def pick_files():
    app = Gtk.Application(application_id='io.github.octopustank.HuaweiShare.Picker',
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    selected_paths = []

    def selected(dialog, result):
        try:
            file = dialog.open_finish(result)
            path = file.get_path() if file else None
            if not path and file is not None:
                uri = file.get_uri()
                if uri.startswith('file://'):
                    path = unquote(urlparse(uri).path)
            if path:
                print(f'[Huawei Share] 选择发送文件: {path}', file=sys.stderr)
                selected_paths.append(Path(path))
            else:
                print('[Huawei Share] 文件选择没有返回本地路径', file=sys.stderr)
        except Exception as error:
            print(f'文件选择失败: {error}', file=sys.stderr)
        finally:
            app.release()
            app.quit()

    def activate(_app):
        # Gtk.FileDialog is not a window and does not keep the application
        # alive by itself; hold it until the dialog callback has run.
        _app.hold()
        dialog = Gtk.FileDialog(title='选择要发送的文件')
        _app._dialog = dialog
        try:
            dialog.open(None, None, selected)
        except Exception:
            _app.release()
            _app.quit()
            raise

    app.connect('activate', activate)
    status = app.run([])
    if selected_paths:
        return 0 if _request_send(selected_paths) else 1
    return status
