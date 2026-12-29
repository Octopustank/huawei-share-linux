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

from platform_linux import batch_sender, folder_paths, folder_send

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


def _rewrite_offer_fields(module, payload, overrides):
    outer = module.tlvs(payload)
    if len(outer) != 1 or outer[0][0] != 7:
        raise ValueError('offer payload is not a single tag 7 field')
    rebuilt = []
    replaced = set()
    for tag, value in module.tlvs(outer[0][1]):
        if tag in overrides:
            if tag in replaced:
                raise ValueError('duplicate offer field')
            value = str(overrides[tag]).encode('ascii')
            replaced.add(tag)
        rebuilt.append(module.auth.tlv(tag, value))
    for tag, value in overrides.items():
        if tag not in replaced:
            if tag == 1:
                raise ValueError('offer has no send type field')
            rebuilt.append(module.auth.tlv(tag, str(value).encode('ascii')))
    return module.auth.tlv(7, b''.join(rebuilt))


def load_folder_count(environ=None):
    raw = (os.environ if environ is None else environ).get(folder_send.FOLDER_COUNT_ENV, '')
    if raw.isascii() and raw.isdigit() and len(raw) <= 5:
        return int(raw)
    return 0


def install_probe_hooks(module, send_type_mode=None):
    """Patch one freshly loaded huawei-transfer-probe module in-process."""
    def extension_summary(filenames):
        names = tuple(filenames)
        if not 1 <= len(names) <= module.batch_files.MAX_FILES:
            raise ValueError('invalid offer file count')
        counts = {}
        for name in names:
            parts = folder_paths.split_wire_path(name, max_bytes=folder_paths.MAX_WIRE_NAME_BYTES)
            extension = Path(parts[-1]).suffix.lower()
            counts[extension] = counts.get(extension, 0) + 1
        return json.dumps(counts, separators=(',', ':'), sort_keys=True)

    module.extension_summary = extension_summary
    original_offer = module.offer

    def offer(*args, **kwargs):
        names = kwargs.get('filenames')
        if names is None:
            names = [args[0] if args else kwargs.get('filename')]
        payload = original_offer(*args, **kwargs)
        folder_count = load_folder_count()
        if folder_count > 0:
            send_type = '4'
        elif send_type_mode == 'file':
            send_type = '3'
        elif is_gallery_batch(names):
            send_type = '0'
        else:
            send_type = '3'
        return _rewrite_offer_fields(module, payload, {1: send_type, 5: str(folder_count)})

    module.offer = offer

    def file_preview(filenames):
        extension_summary(filenames)
        preview_names = [folder_paths.split_wire_path(
            name, max_bytes=folder_paths.MAX_WIRE_NAME_BYTES)[-1] for name in filenames]
        metadata = build_preview_metadata(preview_names, load_preview_mtimes())
        names = '|'.join(preview_names).encode('utf-8')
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
    mapping = folder_send.preview_mtimes(paths)
    keys = ('HUASHARE_PREVIEW_MTIMES', folder_send.FOLDER_COUNT_ENV, folder_send.SNAPSHOT_ROOT_ENV)
    previous = {key: os.environ.get(key) for key in keys}
    os.environ['HUASHARE_PREVIEW_MTIMES'] = json.dumps(mapping, separators=(',', ':'))
    os.environ.pop(folder_send.FOLDER_COUNT_ENV, None)
    os.environ.pop(folder_send.SNAPSHOT_ROOT_ENV, None)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


async def send_files(runtime, peer_id, paths, label, request_id):
    with preview_mtime_env(paths):
        await runtime.send(peer_id, paths, label, request_id)
