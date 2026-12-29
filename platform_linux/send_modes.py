# SPDX-License-Identifier: GPL-3.0-only
"""Send-batch classification and preview metadata for the Linux host.

All-image or all-video batches are offered with tag 1 = "0" (gallery) and
filled with source file modification times in preview tag 13, as verified
against HarmonyOS 7. Mixed batches and ordinary files use tag 1 = "3". An
explicit "send as file" request forces "3" for every batch.
"""
import contextlib
import json
import os
from datetime import datetime
from pathlib import Path

from platform_linux import batch_sender

GALLERY_EXTENSIONS = frozenset({
    'jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'heic', 'heif', 'dng',
    'tif', 'tiff', 'avif',
    'mp4', 'mov', 'mkv', 'avi', '3gp', 'm4v', 'webm', 'flv', 'wmv',
    'mpg', 'mpeg', 'ts',
})


def is_gallery_name(name):
    suffix = Path(str(name)).suffix.lower()
    return suffix[1:] in GALLERY_EXTENSIONS if suffix.startswith('.') else False


def is_gallery_batch(names):
    names = list(names)
    return bool(names) and all(is_gallery_name(name) for name in names)


def format_wire_time(ms):
    if type(ms) is not int or ms < 0:
        return ''
    try:
        return datetime.fromtimestamp(ms / 1000).strftime('%Y:%m:%d %H:%M:%S')
    except (OverflowError, OSError, ValueError):
        return ''


def build_preview_metadata(filenames, mtimes_ms):
    added, taken, detail = [], [], []
    for name in filenames:
        value = mtimes_ms.get(name)
        if type(value) is int and value >= 0:
            added.append(value)
            taken.append(value)
            detail.append(format_wire_time(value))
        else:
            added.append(-1)
            taken.append(-1)
            detail.append('')
    return json.dumps({'date_added': added, 'date_taken': taken, 'detail_time': detail},
                      separators=(',', ':')).encode('utf-8')


def load_preview_mtimes(environ=None):
    raw = (os.environ if environ is None else environ).get('HUASHARE_PREVIEW_MTIMES', '')
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {name: value for name, value in data.items()
            if isinstance(name, str) and type(value) is int and value >= 0}


def _rewrite_offer_send_type(module, payload, send_type):
    outer = module.tlvs(payload)
    if len(outer) != 1 or outer[0][0] != 7:
        raise ValueError('offer payload is not a single tag 7 field')
    rebuilt = []
    replaced = False
    for tag, value in module.tlvs(outer[0][1]):
        if tag == 1:
            if replaced:
                raise ValueError('duplicate offer send type field')
            value = send_type.encode('ascii')
            replaced = True
        rebuilt.append(module.auth.tlv(tag, value))
    if not replaced:
        raise ValueError('offer has no send type field')
    return module.auth.tlv(7, b''.join(rebuilt))


def install_probe_hooks(module, send_type_mode=None):
    """Patch one freshly loaded huawei-transfer-probe module in-process."""
    if send_type_mode == 'file':
        module.offer_category = lambda filenames: 'file'
    else:
        original_offer = module.offer

        def offer(*args, **kwargs):
            names = kwargs.get('filenames')
            if names is None:
                names = [args[0] if args else kwargs.get('filename')]
            payload = original_offer(*args, **kwargs)
            send_type = '0' if is_gallery_batch(names) else '3'
            return _rewrite_offer_send_type(module, payload, send_type)

        module.offer = offer

    def file_preview(filenames):
        module.extension_summary(filenames)
        metadata = build_preview_metadata(filenames, load_preview_mtimes())
        names = '|'.join(filenames).encode('utf-8')
        return module.auth.tlv(8, module.auth.tlv(11, names) + module.auth.tlv(13, metadata))

    module.file_preview = file_preview
    original_batch_send = module.batch_files.send

    def batch_send(t, process, key, batch, result, save):
        if batch.count > batch_sender.MAX_FILES_PER_TRANSACTION:
            return batch_sender.send_batch(t, process, key, batch, result, save)
        return original_batch_send(t, process, key, batch, result, save)

    module.batch_files.send = batch_send


@contextlib.contextmanager
def preview_mtime_env(paths):
    mapping = {}
    for path in paths:
        item = Path(path)
        try:
            mapping[item.name] = item.stat().st_mtime_ns // 1_000_000
        except OSError:
            continue
    previous = os.environ.get('HUASHARE_PREVIEW_MTIMES')
    os.environ['HUASHARE_PREVIEW_MTIMES'] = json.dumps(mapping, separators=(',', ':'))
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop('HUASHARE_PREVIEW_MTIMES', None)
        else:
            os.environ['HUASHARE_PREVIEW_MTIMES'] = previous


async def send_files(runtime, peer_id, paths, label, request_id):
    with preview_mtime_env(paths):
        await runtime.send(peer_id, paths, label, request_id)
