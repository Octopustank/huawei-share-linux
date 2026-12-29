# SPDX-License-Identifier: GPL-3.0-only
"""Expand folders into relative-path files for the Huawei Share sender.

The protocol manifest has no directory entries: folders are represented only
by files whose manifest name is a relative path with the selected folder name
as its first segment. Empty directories therefore cannot be sent. Sources are
snapshotted into a mirror directory before transmission, and the child sender
recovers each wire name from the snapshot root passed in the environment.
"""
import errno
import hashlib
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

from platform_linux import folder_paths

COPY_CHUNK = 1024 * 1024
MAX_DEPTH = 64
SNAPSHOT_ROOT_ENV = 'HUASHARE_SEND_SNAPSHOT_ROOT'
FOLDER_COUNT_ENV = 'HUASHARE_FOLDER_COUNT'


@dataclass(frozen=True)
class Candidate:
    path: Path
    wire_name: tuple
    size: int
    identity: tuple


@dataclass
class Collected:
    files: list
    folder_count: int
    skipped: int
    total: int


def identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _walk(directory, prefix, depth, state, max_name_bytes, max_files, max_file, max_total):
    if depth > MAX_DEPTH:
        raise ValueError('folder nesting is too deep')
    with os.scandir(directory) as iterator:
        entries = sorted(iterator, key=lambda entry: entry.name)
    for entry in entries:
        info = entry.stat(follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            state['skipped'] += 1
            continue
        folder_paths.validate_segment(entry.name)
        parts = prefix + (entry.name,)
        if stat.S_ISDIR(info.st_mode):
            _walk(Path(entry.path), parts, depth + 1, state,
                  max_name_bytes, max_files, max_file, max_total)
            continue
        name = '/'.join(parts)
        folder_paths.split_wire_path(name, max_bytes=max_name_bytes)
        if len(state['files']) >= max_files:
            raise ValueError('file count exceeds DFile uint16 range')
        if not 0 <= info.st_size <= max_file:
            raise ValueError('source file exceeds DFile sequence range')
        state['total'] += info.st_size
        if state['total'] > max_total:
            raise ValueError('send batch exceeds DFile size range')
        state['files'].append(Candidate(Path(entry.path), parts, info.st_size, identity(info)))


def collect(paths, *, max_files, max_file, max_total, max_name_bytes=folder_paths.MAX_WIRE_NAME_BYTES):
    """Expand explicit files and folders into deterministic relative-path entries."""
    state = {'files': [], 'skipped': 0, 'total': 0}
    folder_count = 0
    roots = set()
    for raw in paths:
        path = Path(raw)
        try:
            info = path.lstat()
        except OSError as error:
            raise ValueError(f'source unavailable: {path}') from error
        if stat.S_ISLNK(info.st_mode):
            raise ValueError('symlink source is not supported')
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError('source is not a regular file or directory')
        folder_paths.validate_segment(path.name)
        root_key = folder_paths.wire_key((path.name,))
        if root_key in roots:
            raise ValueError('duplicate or filesystem-equivalent source names')
        roots.add(root_key)
        if stat.S_ISREG(info.st_mode):
            folder_paths.split_wire_path(path.name, max_bytes=max_name_bytes)
            if len(state['files']) >= max_files:
                raise ValueError('file count exceeds DFile uint16 range')
            if not 0 <= info.st_size <= max_file:
                raise ValueError('source file exceeds DFile sequence range')
            state['total'] += info.st_size
            if state['total'] > max_total:
                raise ValueError('send batch exceeds DFile size range')
            state['files'].append(Candidate(path, (path.name,), info.st_size, identity(info)))
            continue
        before = len(state['files'])
        _walk(path, (path.name,), 0, state, max_name_bytes, max_files, max_file, max_total)
        if len(state['files']) == before:
            state['skipped'] += 1
        else:
            folder_count += 1
    files = state['files']
    if not files:
        raise ValueError('selected folders contain no regular files')
    file_keys, directory_keys = set(), set()
    for candidate in files:
        key = folder_paths.wire_key(candidate.wire_name)
        parents = set(folder_paths.parent_keys(candidate.wire_name))
        if key in file_keys or key in directory_keys or parents & file_keys:
            raise ValueError('duplicate or conflicting relative paths')
        file_keys.add(key)
        directory_keys.update(parents)
    return Collected(files, folder_count, state['skipped'], state['total'])


def preview_mtimes(paths):
    """Map each source basename to its modification time for preview metadata."""
    result = {}
    def remember(path, info):
        if 0 <= info.st_mtime_ns:
            result[Path(path).name] = info.st_mtime_ns // 1_000_000
    def walk(directory):
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError:
            return
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                remember(entry.path, info)
            elif stat.S_ISDIR(info.st_mode):
                walk(entry.path)
    for raw in paths:
        path = Path(raw)
        try:
            info = path.lstat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            remember(path, info)
        elif stat.S_ISDIR(info.st_mode):
            walk(path)
    return result


class FolderDiskFile:
    """One snapshot file with a relative-path wire name and verified chunks."""
    def __init__(self, path, info, digest, wire_name):
        self.path = Path(path)
        self.name = '/'.join(wire_name).encode('utf-8')
        self.size = info.st_size
        self.sha256 = digest
        self.identity = identity(info)

    def chunks(self):
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            source = os.fdopen(fd, 'rb')
        except BaseException:
            os.close(fd)
            raise
        with source:
            if identity(os.fstat(source.fileno())) != self.identity:
                raise ValueError('source changed after snapshot')
            digest, size = hashlib.sha256(), 0
            while chunk := source.read(1422):
                size += len(chunk)
                if size > self.size:
                    raise ValueError('source changed after snapshot')
                digest.update(chunk)
                yield chunk
            if (size != self.size or identity(os.fstat(source.fileno())) != self.identity
                    or digest.hexdigest() != self.sha256):
                raise ValueError('source changed after snapshot')


class FolderBatch:
    def __init__(self, entries, folder_count=0):
        self.entries = tuple(entries)
        self.count = len(self.entries)
        self.size = sum(entry.size for entry in self.entries)
        self.name = self.entries[0].name
        self.folder_count = folder_count


def _read_digest(path, info, stopped):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        source = os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise
    with source:
        if identity(os.fstat(source.fileno())) != identity(info):
            raise ValueError('source changed before snapshot')
        digest, copied = hashlib.sha256(), 0
        while chunk := source.read(COPY_CHUNK):
            if stopped is not None and stopped.is_set():
                raise ValueError('send cancelled')
            copied += len(chunk)
            if copied > info.st_size:
                raise ValueError('source changed during snapshot')
            digest.update(chunk)
        if copied != info.st_size or identity(os.fstat(source.fileno())) != identity(info):
            raise ValueError('source changed during snapshot')
        return digest.hexdigest()


def _copy_snapshot(path, info, target, stopped):
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        source = os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise
    with source, target.open('xb') as output:
        if identity(os.fstat(source.fileno())) != identity(info):
            raise ValueError('source changed before snapshot')
        digest, copied = hashlib.sha256(), 0
        while chunk := source.read(COPY_CHUNK):
            if stopped is not None and stopped.is_set():
                raise ValueError('send cancelled')
            copied += len(chunk)
            if copied > info.st_size:
                raise ValueError('source changed during snapshot')
            digest.update(chunk)
            output.write(chunk)
        if copied != info.st_size or identity(os.fstat(source.fileno())) != identity(info):
            raise ValueError('source changed during snapshot')
        return digest.hexdigest()


def _from_snapshot_root(paths, root, limits):
    root = Path(root).resolve()
    files, total, keys = [], 0, set()
    for raw in paths:
        path = Path(raw).resolve()
        try:
            relative = path.relative_to(root)
        except ValueError:
            raise ValueError('snapshot file is outside the send snapshot') from None
        parts = folder_paths.split_wire_path(relative.as_posix(), max_bytes=limits['max_name_bytes'])
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('snapshot source is not a regular file')
        key = folder_paths.wire_key(parts)
        if key in keys:
            raise ValueError('duplicate or filesystem-equivalent source names')
        keys.add(key)
        if len(files) >= limits['max_files']:
            raise ValueError('file count exceeds DFile uint16 range')
        if not 0 <= info.st_size <= limits['max_file']:
            raise ValueError('source file exceeds DFile sequence range')
        total += info.st_size
        if total > limits['max_total']:
            raise ValueError('send batch exceeds DFile size range')
        digest = _read_digest(path, info, limits['stopped'])
        files.append(FolderDiskFile(path, info, digest, parts))
    if not files:
        raise ValueError('selected folders contain no regular files')
    return FolderBatch(files, folder_count=limits['folder_count'])


def prepare_batch(batch_files, paths, *, snapshot_dir=None, stopped=None):
    limits = {
        'max_files': batch_files.MAX_FILES,
        'max_file': batch_files.MAX_SEND_FILE,
        'max_total': batch_files.MAX_SEND_TOTAL,
        'max_name_bytes': folder_paths.MAX_WIRE_NAME_BYTES,
        'stopped': stopped,
        'folder_count': 0,
    }
    root_value = os.environ.get(SNAPSHOT_ROOT_ENV)
    if snapshot_dir is None and root_value:
        try:
            return _from_snapshot_root(paths, root_value, limits)
        except (ValueError, OSError):
            # A stale environment value must not reinterpret arbitrary sources.
            root = Path(root_value).resolve()
            if all(Path(path).resolve().is_relative_to(root) for path in paths):
                raise
    collected = collect(paths,
                        max_files=limits['max_files'],
                        max_file=limits['max_file'],
                        max_total=limits['max_total'],
                        max_name_bytes=limits['max_name_bytes'])
    limits['folder_count'] = collected.folder_count
    entries = []
    if snapshot_dir is not None:
        snapshot_dir = Path(snapshot_dir)
        if shutil.disk_usage(snapshot_dir).free < collected.total:
            raise OSError(errno.ENOSPC, 'not enough space for send snapshot')
        for candidate in collected.files:
            if stopped is not None and stopped.is_set():
                raise ValueError('send cancelled')
            target = snapshot_dir.joinpath(*candidate.wire_name)
            source_info = candidate.path.lstat()
            if not stat.S_ISREG(source_info.st_mode) or identity(source_info) != candidate.identity:
                raise ValueError('source changed before snapshot')
            digest = _copy_snapshot(candidate.path, source_info, target, stopped)
            entries.append(FolderDiskFile(target, target.stat(), digest, candidate.wire_name))
        os.environ[SNAPSHOT_ROOT_ENV] = str(snapshot_dir.resolve())
    else:
        for candidate in collected.files:
            source_info = candidate.path.lstat()
            if not stat.S_ISREG(source_info.st_mode) or identity(source_info) != candidate.identity:
                raise ValueError('source changed before snapshot')
            digest = _read_digest(candidate.path, source_info, stopped)
            entries.append(FolderDiskFile(candidate.path, source_info, digest, candidate.wire_name))
    os.environ[FOLDER_COUNT_ENV] = str(collected.folder_count)
    return FolderBatch(entries, folder_count=collected.folder_count)


def install_probe_hooks(module):
    batch_files = module.batch_files
    if getattr(batch_files, '_folder_paths_installed', False):
        return

    def from_paths(paths, *, snapshot_dir=None, stopped=None):
        return prepare_batch(batch_files, paths, snapshot_dir=snapshot_dir, stopped=stopped)

    batch_files.Batch.from_paths = staticmethod(from_paths)
    batch_files._folder_paths_installed = True


def install_on_runtime(runtime_module):
    if getattr(runtime_module, '_folder_send_installed', False):
        return
    original_protocol = runtime_module.protocol

    def protocol(name):
        module = original_protocol(name)
        if name == 'huawei-transfer-probe':
            install_probe_hooks(module)
        return module

    runtime_module.protocol = protocol
    runtime_module._folder_send_installed = True
