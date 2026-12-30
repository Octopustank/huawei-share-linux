# SPDX-License-Identifier: GPL-3.0-only
"""Multi-transaction DFile receiver for large Huawei Share batches.

The phone splits batches larger than 100 files into consecutive DFile
transactions: each has its own manifest (with its own file-ID space), data
frames, DONE and DONE_ACK, separated by a short gap. This receiver keeps the
same disk staging, validation and publish flow as anDrop's batch receiver while
carrying state across transactions until the accepted offer's file count and
total size are reached.
"""
import errno
import hashlib
import os
import shutil
import struct
import sys
import tempfile
import time
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

from platform_linux import folder_paths

OPEN_FILE_WINDOW = 40
OPEN_FILE_STEP = 20


def install_probe_hook(module):
    module.transfer.batch_files.receive = receive


def install_channels_hook(module):
    if getattr(module, '_repeat_preview_installed', False):
        return
    original = module.fixture_preview

    def fixture_preview(t, body, expected=None, diagnostics=None):
        repeated = bool(diagnostics and diagnostics.get('preview_ack_sent'))
        original(t, body, expected, diagnostics)
        if repeated:
            # The phone sends a fresh preview list before each DFile
            # transaction. Let receive() answer previewOK again instead of
            # rejecting it as a repeated fixture preview.
            diagnostics['preview_ack_sent'] = False
            diagnostics['repeated_preview_acknowledged'] = diagnostics.get('repeated_preview_acknowledged', 0) + 1

    module.fixture_preview = fixture_preview
    module._repeat_preview_installed = True


def install_on_runtime(runtime_module):
    if getattr(runtime_module, '_batch_receiver_installed', False):
        return
    original_protocol = runtime_module.protocol

    def protocol(name):
        module = original_protocol(name)
        if name == 'huawei-receive-probe':
            install_probe_hook(module)
        elif name == 'huawei-receive-channels':
            install_channels_hook(module)
        return module

    runtime_module.protocol = protocol
    runtime_module._batch_receiver_installed = True


def receive(t, framing, process, key, batch, destination, result, save, publish_files=None):
    with tempfile.TemporaryDirectory(prefix='.androp-huawei-', dir=destination.parent) as folder:
        writers = OrderedDict()
        try:
            yield from _receive(t, framing, process, key, batch, destination, result, save,
                                Path(folder), writers, publish_files)
        finally:
            for output in writers.values():
                output.close()


def _receive(t, framing, process, key, batch, destination, result, save, staging, writers, publish_files):
    batch_files = t.batch_files
    if not isinstance(batch, batch_files.IncomingBatch):
        raise ValueError('unsupported batch type')
    if batch.size > batch_files.MAX_RECEIVE_TOTAL:
        raise ValueError('incoming batch exceeds offer limits')
    debug = os.environ.get('HUASHARE_DEBUG') == '1'

    def note(text):
        if debug:
            print('[receive] ' + text, file=sys.stderr, flush=True)

    def control(kind, transaction, payload):
        process.stdin.write(t.dfile_encrypt_control(key, t.dfile_packet(kind, 0, transaction, payload)))
        process.stdin.flush()

    if shutil.disk_usage(staging).free < batch.size * 2 + 16 * 1024 * 1024:
        raise OSError(errno.ENOSPC, 'not enough space for incoming files')

    def disk_digest(path):
        with path.open('rb') as source:
            return hashlib.file_digest(source, 'sha256').hexdigest()

    destination_created = False
    records = []
    all_names = set()
    all_dirs = set()
    total_files_seen = 0
    total_size_seen = 0
    session_bytes = 0
    settings = False
    transaction = None
    txn_count = None
    txn_base_files = 0
    metadata = {}
    contents = {}
    sequences = {}
    complete = set()
    published = set()
    done_sent = False
    defer_publish = False

    def publish_completed():
        nonlocal destination_created
        if transaction is None or txn_count is None or len(metadata) != txn_count:
            return
        for file_id in sorted(complete - published):
            entry = metadata[file_id]
            output = writers.pop(entry.global_id, None)
            if output is not None:
                output.close()
            source = staging / str(entry.global_id)
            with source.open('rb') as handle:
                os.fsync(handle.fileno())
                digest = hashlib.file_digest(handle, 'sha256').hexdigest()
            if entry.sha256 is not None and digest != entry.sha256:
                raise ValueError('batch content digest mismatch')
            if not destination_created:
                destination.mkdir(mode=0o700)
                destination_created = True
            parent = destination
            for segment in entry.parts[:-1]:
                parent = parent / segment
                parent.mkdir(mode=0o700, exist_ok=True)
            target = parent / entry.parts[-1]
            source.rename(target)
            if disk_digest(target) != digest:
                raise ValueError('batch saved readback mismatch')
            record = {'file_id': entry.global_id, 'bytes': entry.size, 'sha256': digest}
            if publish_files is not None and not defer_publish:
                saved = publish_files(destination, [record])
                result.setdefault('saved_files', []).extend(saved)
            records.append(record)
            result['received_files'] = list(records)
            published.add(file_id)
            save()

    def maybe_send_done():
        nonlocal done_sent
        if (transaction is None or txn_count is None or done_sent
                or len(metadata) != txn_count or len(published) != txn_count):
            return
        ids = sorted(complete)
        for offset in range(0, len(ids), 7000):
            part = ids[offset:offset + 7000]
            control(6, transaction, struct.pack('!' + 'H' * len(part), *part))
        done_sent = True
        result['dfile_done_sent'] = True
        save()

    deadline = time.monotonic() + 90
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('batch receive deadline')
        header, payload = t.read_dfile_frame(process, min(5, remaining))
        kind, flags, session, trans = header
        counts = result.setdefault('dfile_frame_counts', {})
        counts[str(kind)] = counts.get(str(kind), 0) + 1
        if kind == 8 and not settings:
            if (len(payload) < 100 or struct.unpack_from('!H', payload, 2)[0] != 2
                    or not struct.unpack_from('!I', payload, 20)[0] & 0x100
                    or payload[91] != 1
                    or not struct.unpack_from('!I', payload, 96)[0] & 1):
                raise ValueError('unsupported batch WLAN settings')
            process.stdin.write(t.dfile_settings())
            process.stdin.flush()
            settings = True
        elif kind == 11:
            pass
        elif kind == 1:
            if not settings or not result.get('preview_ack_sent') or done_sent:
                raise ValueError('unsupported batch receive stage')
            if session != 0 or flags != 0:
                raise ValueError('batch header session mismatch')
            if transaction is None:
                transaction = trans
                txn_count = None
                txn_base_files = total_files_seen
                metadata.clear()
                contents.clear()
                sequences.clear()
                complete.clear()
                published.clear()
                done_sent = False
            elif trans != transaction:
                raise ValueError('batch header transaction mismatch')
            plain = t.dfile_decrypt_control(key, header, payload)
            if len(plain) < 2:
                raise ValueError('truncated batch metadata')
            count = struct.unpack_from('!H', plain)[0]
            if txn_count is None:
                if not 1 <= count <= batch.count - txn_base_files:
                    raise ValueError('batch count out of offer range')
                txn_count = count
            elif count != txn_count:
                raise ValueError('batch count mismatch')
            part = []
            offset = 2
            while offset < len(plain):
                if len(plain) - offset < 12:
                    raise ValueError('truncated batch metadata')
                file_id, size, length = struct.unpack_from('!HQH', plain, offset)
                offset += 12
                if length == 0 or offset + length > len(plain):
                    raise ValueError('truncated batch filename')
                name = plain[offset:offset + length]
                offset += length
                if file_id in metadata or not 1 <= file_id <= txn_count:
                    raise ValueError('batch file ID mismatch')
                parts = folder_paths.split_wire_path(name)
                if len(parts) > 1:
                    defer_publish = True
                if not 0 <= size <= batch_files.MAX_RECEIVE_FILE:
                    raise ValueError('incoming file exceeds DFile sequence range')
                entry = SimpleNamespace(name=name, size=size, sha256=None, parts=parts)
                path_key = folder_paths.wire_key(parts)
                parents = set(folder_paths.parent_keys(parts))
                if path_key in all_names or path_key in all_dirs or parents & all_names:
                    raise ValueError('duplicate batch filename')
                if total_files_seen >= batch.count:
                    raise ValueError('batch metadata count exceeds offer')
                all_names.add(path_key)
                all_dirs.update(parents)
                total_files_seen += 1
                total_size_seen += size
                if total_size_seen > batch.size:
                    raise ValueError('batch metadata total differs from accepted offer')
                entry.global_id = total_files_seen
                metadata[file_id] = entry
                contents[file_id] = 0
                sequences[file_id] = 0
                (staging / str(entry.global_id)).touch(mode=0o600, exist_ok=False)
                if size == 0:
                    complete.add(file_id)
                part.append(file_id)
            if len(metadata) > txn_count:
                raise ValueError('batch metadata count exceeds manifest')
            if part:
                control(2, trans, struct.pack('!' + 'H' * len(part), *part))
            note(f'manifest trans={trans} count={txn_count} frame={len(part)} total={total_files_seen}/{batch.count}')
        elif kind == 4:
            if transaction is None or trans != transaction or done_sent:
                raise ValueError('unexpected batch DATA')
            if len(payload) < 6:
                raise ValueError('short batch DATA')
            file_id = struct.unpack_from('!H', payload)[0]
            if file_id not in metadata or file_id in complete:
                raise ValueError('unexpected batch DATA file ID')
            entry = metadata[file_id]
            chunk = framing.decrypt_data_chunk(key, header, payload, sequences[file_id], file_id=file_id)
            if not chunk or contents[file_id] + len(chunk) > entry.size:
                raise ValueError('batch DATA size exceeded')
            end = contents[file_id] + len(chunk) == entry.size
            if flags != (3 if end else (0 if sequences[file_id] == 0 else 1)):
                raise ValueError('batch DATA flag mismatch')
            output = writers.pop(entry.global_id, None)
            if output is None:
                if len(writers) >= OPEN_FILE_WINDOW:
                    for _ in range(OPEN_FILE_STEP):
                        _, oldest = writers.popitem(last=False)
                        oldest.close()
                output = (staging / str(entry.global_id)).open('ab')
            writers[entry.global_id] = output
            output.write(chunk)
            contents[file_id] += len(chunk)
            sequences[file_id] += 1
            session_bytes += len(chunk)
            if end:
                complete.add(file_id)
            result['received_progress_bytes'] = session_bytes
        elif kind == 7:
            if session != 0 or flags != 0:
                raise ValueError('unexpected batch DONE ACK')
            plain = t.dfile_decrypt_control(key, header, payload)
            if plain != b'':
                raise ValueError('invalid batch DONE ACK')
            if done_sent and trans == transaction:
                if not (len(metadata) == txn_count and len(published) == txn_count):
                    raise ValueError('premature batch DONE ACK')
                if total_files_seen == batch.count and total_size_seen == batch.size:
                    if publish_files is not None and defer_publish:
                        saved = publish_files(destination, records)
                        result.setdefault('saved_files', []).extend(saved)
                    result.update(file_received=True, saved_content_verified=True,
                                  reference_content_verified=not isinstance(batch, batch_files.IncomingBatch),
                                  dfile_done_ack_verified=True)
                    save()
                    note(f'done trans={trans} files={total_files_seen}/{batch.count} bytes={total_size_seen}/{batch.size}')
                    return
                note(f'transaction {trans} done, expecting next manifest')
                transaction = None
                txn_count = None
                metadata.clear()
                contents.clear()
                sequences.clear()
                complete.clear()
                published.clear()
                done_sent = False
            # Extra DONE_ACK copies from a finished transaction are harmless.
        elif kind == 9:
            raise ValueError('peer reset batch transfer')
        else:
            # Unknown flow-control or informational frames do not advance state.
            pass
        if transaction is not None:
            publish_completed()
            maybe_send_done()
        if kind in (1, 4, 7, 8):
            deadline = time.monotonic() + 90
        if kind != 4 or counts.get('4', 0) % 256 == 0 or done_sent:
            save()
        yield
