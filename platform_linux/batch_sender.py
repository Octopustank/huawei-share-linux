# SPDX-License-Identifier: GPL-3.0-only
"""Grouped DFile batch sender for large file sets.

HarmonyOS 7 receives every file when one DFile transaction carries more than
100 files, but its receive UI stays at 100% instead of completing. HiShare's
working sender splits such batches into transactions of at most 100 files,
each with its own manifest, file-ID space and DONE/DONE_ACK cycle, then waits
500 ms before the next transaction. Small batches keep using anDrop's path.
"""
import os
import secrets
import select
import struct
import sys
import time

MAX_FILES_PER_TRANSACTION = 100
BATCH_GAP_SECONDS = 0.5
DONE_ACK_REPEATS = 3
DONE_ACK_INTERVAL_SECONDS = 0.015
MANIFEST_FRAME_BUDGET = 1400


def _manifest_frames(t, group, transaction):
    payload = struct.pack('!H', group.count)
    for file_id, entry in enumerate(group.entries, 1):
        unit = struct.pack('!HQH', file_id, entry.size, len(entry.name)) + entry.name
        if len(payload) + len(unit) > MANIFEST_FRAME_BUDGET:
            if len(payload) <= 2:
                raise ValueError('batch filename does not fit a manifest frame')
            yield t.dfile_packet(1, 0, transaction, payload)
            payload = struct.pack('!H', group.count)
        payload += unit
    yield t.dfile_packet(1, 0, transaction, payload)


def _data_chunk(t, key, chunk, sequence, flag, file_id, transaction):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not 1 <= len(chunk) <= 1422 or not 0 <= sequence < 2 ** 32 or flag not in (0, 1, 3) or file_id == 0:
        raise ValueError('invalid bounded DFile data chunk')
    nonce = secrets.token_bytes(12)
    # The authenticated inner header carries file ID, sequence and transaction;
    # anDrop's helper hardcodes the transaction to 1, which breaks later groups.
    plain = struct.pack('!HIH', file_id, sequence, transaction) + chunk
    payload = (struct.pack('!HI', file_id, sequence)
               + AESGCM(key[:16]).encrypt(nonce, plain, b'A' * 64) + nonce)
    return t.dfile_packet(4, flag, transaction, payload)


def _control(t, key, kind, transaction, payload=b''):
    return t.dfile_encrypt_control(key, t.dfile_packet(kind, 0, transaction, payload))


def send_batch(t, process, key, batch, result, save):
    """Send one offer's batch as consecutive <=100-file DFile transactions."""
    debug = os.environ.get('HUASHARE_DEBUG') == '1'

    def note(text):
        if debug:
            print('[batch] ' + text, file=sys.stderr, flush=True)

    deadline = time.monotonic() + 60
    try:
        fd = process.stdin.fileno()
    except (AttributeError, OSError):
        fd = None
    if fd is not None:
        os.set_blocking(fd, False)
    try:
        read_fd = process.stdout.fileno()
    except (AttributeError, OSError):
        read_fd = None
    if read_fd is not None:
        os.set_blocking(read_fd, False)

    incoming = bytearray()
    pending = []
    result.setdefault('batch_control_frames', [])
    result.setdefault('batch_control_counts', {})
    result.setdefault('batch_transactions', [])
    seen_pending = set()

    def accept_frame(header, payload):
        kind, flags, session, transaction = header
        counts = result.setdefault('batch_control_counts', {})
        counts[str(kind)] = counts.get(str(kind), 0) + 1
        frames = result['batch_control_frames']
        if len(frames) < 128:
            frames.append({'type': kind, 'transaction': transaction, 'bytes': len(payload)})
        if kind == 11:
            return
        if kind in (13, 22):
            pending.append((kind, transaction, b''))
            return
        if kind == 9:
            raise ValueError('peer reset batch transfer')
        if kind not in (2, 3, 5, 6) or session != 0 or flags != 0:
            return
        payload = t.dfile_decrypt_control(key, header, payload)
        extra = f' data={payload[:16].hex()}' if kind == 5 else ''
        note(f'rx kind={kind} trans={transaction} payload={len(payload)}{extra}')
        if kind == 5:
            return
        marker = (kind, transaction, payload)
        if marker not in seen_pending:
            seen_pending.add(marker)
            pending.append(marker)

    def read_available():
        try:
            data = os.read(read_fd, 65536)
        except BlockingIOError:
            return
        if not data:
            raise ValueError('batch send connection closed')
        incoming.extend(data)
        while len(incoming) >= 8:
            kind, flags, session, transaction, size = struct.unpack_from('!BBHHH', incoming)
            if not 1 <= kind <= 14 or size > 14720:
                raise ValueError('invalid DFile framing')
            if len(incoming) < 8 + size:
                break
            payload = bytes(incoming[8:8 + size])
            del incoming[:8 + size]
            accept_frame((kind, flags, session, transaction), payload)

    def next_control():
        while not pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError('batch send deadline')
            if read_fd is None:
                header, payload = t.read_dfile_frame(process, remaining)
                accept_frame(header, payload)
            elif select.select([read_fd], [], [], remaining)[0]:
                read_available()
            else:
                raise ValueError('batch send deadline')
        item = pending.pop(0)
        seen_pending.discard(item)
        return item

    def write(packet):
        nonlocal deadline
        if fd is None:
            process.stdin.write(packet)
            process.stdin.flush()
            deadline = time.monotonic() + 60
            return
        view = memoryview(packet)
        while view:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError('batch send deadline')
            readable, writable, _ = select.select([read_fd] if read_fd is not None else [], [fd], [], remaining)
            if readable:
                read_available()
            if not writable:
                continue
            try:
                count = os.write(fd, view)
            except BlockingIOError:
                continue
            if count <= 0:
                raise ValueError('batch send pipe closed')
            view = view[count:]
            deadline = time.monotonic() + 60

    entries = tuple(batch.entries)
    groups = [entries[offset:offset + MAX_FILES_PER_TRANSACTION]
              for offset in range(0, len(entries), MAX_FILES_PER_TRANSACTION)]
    total = batch.count
    queued_bytes = 0
    queued_ids = []
    done_ids = []
    group_base = 0
    last_save = time.monotonic()

    for group_no, group_entries in enumerate(groups, 1):
        if group_no > 1:
            time.sleep(BATCH_GAP_SECONDS)
        group = t.batch_files.Batch(group_entries)
        result['batch_transactions'].append({
            'transaction': group_no, 'files': group.count, 'bytes': group.size,
        })
        for packet in _manifest_frames(t, group, group_no):
            write(t.dfile_encrypt_control(key, packet))
        note(f'tx manifest trans={group_no} files={group.count} bytes={group.size}')
        result['batch_header_sent'] = True
        sent, done = set(), set()
        while True:
            kind, transaction, payload = next_control()
            if kind in (13, 22):
                time.sleep(0.05 if kind == 13 else 0.02)
                continue
            if kind in (2, 3):
                requested = t.batch_files.id_list(payload, group.count)
                note(f'request trans={transaction} ids={len(requested)}')
                for file_id in requested:
                    if file_id in sent:
                        continue
                    entry = group.entries[file_id - 1]
                    offset = 0
                    for sequence, chunk in enumerate(entry.chunks()):
                        flag = 3 if offset + len(chunk) == entry.size else (0 if sequence == 0 else 1)
                        write(_data_chunk(t, key, chunk, sequence, flag, file_id, transaction))
                        offset += len(chunk)
                        queued_bytes += len(chunk)
                        result['data_bytes_queued'] = queued_bytes
                        now = time.monotonic()
                        if now - last_save >= 0.2:
                            save()
                            last_save = now
                    sent.add(file_id)
                    queued_ids.append(group_base + file_id)
                    result['batch_file_ids_queued'] = sorted(queued_ids)
                    save()
            elif kind == 6:
                ids = set(t.batch_files.id_list(payload, group.count))
                note(f'done trans={transaction} ids={len(ids)} total={len(done | ids)}/{group.count}')
                if not ids <= sent:
                    raise ValueError('premature batch DONE')
                new_ids = ids - done
                done |= ids
                done_ids.extend(group_base + file_id for file_id in sorted(new_ids))
                result['batch_file_ids_done'] = sorted(done_ids)
                if len(done) == group.count:
                    for repeat in range(DONE_ACK_REPEATS):
                        try:
                            write(_control(t, key, 7, transaction, b''))
                        except (OSError, ValueError) as error:
                            if repeat == 0:
                                raise
                            # A phone may close as soon as it reads the first
                            # ACK; HiShare tolerates the trailing copies too.
                            note(f'ack copy {repeat + 1} after peer close: {error}')
                            break
                        if repeat + 1 < DONE_ACK_REPEATS:
                            time.sleep(DONE_ACK_INTERVAL_SECONDS)
                    break
                write(_control(t, key, 7, transaction, b''))
                save()
        group_base += group.count

    result.update(file_data_sent=bool(batch.size),
                  dfile_transfer_done_received=True,
                  dfile_done_ack_sent=True,
                  batch_file_ids_done=sorted(set(done_ids)))
    save()
