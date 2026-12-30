# SPDX-License-Identifier: GPL-3.0-only
"""Folder-aware receive offer and publish hooks.

The receive probe authenticates the phone and accepts the offer. This module
replaces its offer inspector so a folder offer uses the larger of the file
count fields (tag 3 / tag 6), records the folder count (tag 5), and still
bounds the accepted file count and total size. Publishing moves the staged
relative-path tree into the user's receive folder without following symlinks
or overwriting existing files.
"""
import hashlib
import json
import os
import stat
import sys
import time
from pathlib import Path

from platform_linux import folder_paths
from platform_linux.fs import place_exclusive
from platform_linux.received_files import mark_download


def _decimal(value, digits):
    if not isinstance(value, bytes) or not value.isascii() or not value.isdigit() or len(value) > digits:
        return None
    return int(value)


def offer_counts(fields):
    """Return bounded numeric offer fields, using tag 6 when tag 3 is empty."""
    tag3 = _decimal(fields.get(3), 5)
    tag6 = _decimal(fields.get(6), 5)
    return {
        'count': max(tag3 or 0, tag6 or 0),
        'folders': _decimal(fields.get(5), 5) or 0,
        'size': _decimal(fields.get(4), 20),
        'send_type': _decimal(fields.get(1), 5),
        'tag3': tag3,
        'tag6': tag6,
    }


def inspect_offer(module, process, opening, result, save, private=None, receive=None,
                  expected_size=77, expected_count=1, accept_bounded_files=False,
                  approve=None, identify=None):
    from cryptography.hazmat.primitives.asymmetric import rsa, padding
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.serialization import (Encoding, PublicFormat,
                                                              load_der_public_key)
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    transfer = module.transfer
    auth = module.auth

    def send(packet):
        process.stdin.write(packet)
        process.stdin.flush()

    deadline = time.monotonic() + 24

    def read():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('receive handshake deadline')
        packet = auth.read_frame(process, min(8, remaining))
        summary = auth.summarize(packet)
        summary['sequence'] = auth.HEADER.unpack_from(packet)[2]
        result.setdefault('receive_frames', []).append(summary)
        save()
        return packet

    header = auth.HEADER.unpack_from(opening)
    value = json.loads(opening[24:].rstrip(b'\0'))
    if header[1] != 8 or value.get('CODE') != 4 or value.get('DST_BUS_NAME') != 'IShareEcologyAuthSession':
        raise ValueError('unsupported receive session')
    private = private or rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = private.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    device_hash = auth.key_hash(public)[:8].hex().upper().encode()
    identity = auth.protocol_v2_identity(public)
    reply = json.dumps({'CODE': 4, 'DEVICE_ID': identity.lower(), 'PEER_NETWORK_ID': identity.lower(),
                        'API_VERSION': 2, 'PKG_NAME': 'ohos.InterConnection.iShare',
                        'SRC_BUS_NAME': 'IShareEcologyAuthSession',
                        'DST_BUS_NAME': 'IShareEcologyAuthSession', 'REQ_ID': '0',
                        'MTU_SIZE': 39968, 'ROUTE_TYPE': 2}, separators=(',', ':')).encode() + b'\0'
    send(auth.HEADER.pack(auth.MAGIC, 8, 0, 1, len(reply)) + reply)
    result['opening_ack_sent'] = True
    result['experimental_petal_opening_ack'] = True
    capability_packet = read()
    mode, body = auth.unpack_envelope(capability_packet)
    if mode != 0:
        raise ValueError('expected plaintext capability request')
    auth.unwrap_tlv(body, 2)
    send(auth.envelope_frame(device_hash, auth.tlv(3, auth.tlv(1, b'')), 0))
    result['capabilities_replied'] = True
    public_packet = read()
    mode, body = auth.unpack_envelope(public_packet)
    if mode != 0:
        raise ValueError('expected public key request')
    peer_der = auth.unwrap_tlv(auth.unwrap_tlv(body, 6), 1)
    peer_public = load_der_public_key(peer_der)
    if not isinstance(peer_public, rsa.RSAPublicKey) or peer_public.key_size != 2048:
        raise ValueError('unsupported peer public key')
    peer_digest = auth.key_hash(peer_der)
    result['peer_hash_diagnostics'] = {
        'envelope_consistent': capability_packet[24:40] == public_packet[24:40],
        'petal_key_hash_matches_envelope': peer_digest[:8].hex().upper().encode() == public_packet[24:40].upper(),
        'opening_identity_bytes': len(str(value.get('DEVICE_ID', '')).encode()),
    }
    send(auth.envelope_frame(device_hash, auth.tlv(6, auth.tlv(2, public)), 0))
    result['public_key_replied'] = True
    save()
    mode, ciphertext = auth.unpack_envelope(read())
    if mode != 3:
        raise ValueError('expected RSA challenge')
    oaep = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
    challenge = auth.unwrap_tlv(auth.unwrap_tlv(private.decrypt(ciphertext, oaep), 6), 3)
    if len(challenge) != 48:
        raise ValueError('invalid challenge length')
    session_key = os.urandom(32)
    encrypted = AESGCM(challenge[16:]).encrypt(challenge[:16], session_key, None)
    ciphertext = peer_public.encrypt(auth.tlv(6, auth.tlv(4, encrypted)), oaep)
    metadata = auth.tlv(1, os.urandom(8))
    envelope = device_hash + b'\x81\xe5\x83' + auth.varint(len(metadata)) + metadata + auth.varint(len(ciphertext)) + ciphertext
    send(auth.frame(9, 0, envelope))
    result['session_key_sent'] = True
    plain = transfer.decrypt_frame(read(), session_key)
    pairs = transfer.tlvs(auth.unwrap_tlv(plain, 7))
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('duplicate offer field')
    result['ephemeral_key_exchange_complete'] = True
    result['offer_integrity_verified'] = True
    result['offer_field_lengths'] = {str(key): len(value) for key, value in fields.items()}
    counts = offer_counts(fields)
    result['offer_tag3'] = counts['tag3']
    result['offer_tag5'] = _decimal(fields.get(5), 5)
    result['offer_tag6'] = counts['tag6']
    count = counts['count']
    folders = counts['folders']
    result['offer_folders'] = folders
    result['matches_synthetic_size_and_count'] = fields.get(4) == b'77' and fields.get(3) == b'1'
    result['expected_synthetic_offer'] = (fields.get(7) == b'androp-huawei-probe-20261017.txt'
                                         and fields.get(4) == b'77' and fields.get(3) == b'1')
    result['peer_identity_authenticated'] = False
    if identify is not None:
        identify(peer_public.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo))
    result['matches_expected_fixture_size_and_count'] = (
        fields.get(4) == str(expected_size).encode() and fields.get(3) == str(expected_count).encode())
    bounded = False
    size = counts['size']
    if accept_bounded_files:
        if size is not None:
            bounded = (1 <= count <= transfer.batch_files.MAX_FILES
                       and 0 <= size <= transfer.batch_files.MAX_RECEIVE_TOTAL)
            if bounded:
                result.update(accepted_file_count=count, accepted_total_bytes=size,
                              bounded_offer_accepted=True)
    result['offer_send_type'] = counts['send_type']
    accepted_offer = bounded if accept_bounded_files else result['matches_expected_fixture_size_and_count']
    if receive is not None and accepted_offer and (approve is None or approve()):
        try:
            receive(device_hash, session_key)
        finally:
            if not result.get('dfile_done_ack_verified') and not result.get('receiver_cancel_attempted'):
                transfer.cancel_receive(process, device_hash, session_key, result, save)
        return
    send(transfer.encrypted_frame(device_hash, session_key, auth.tlv(1, auth.tlv(1, b'user_reject')), 5))
    result['inspection_offer_rejected'] = True
    save()


def install_probe_hook(module):
    if getattr(module, '_folder_offer_installed', False):
        return

    def wrapper(*args, **kwargs):
        try:
            return inspect_offer(module, *args, **kwargs)
        except Exception as error:
            print(f'[Huawei Share] receive failed: {type(error).__name__}: {error}',
                  file=sys.stderr, flush=True)
            raise

    module.inspect_offer = wrapper
    module._folder_offer_installed = True


def _staged_files(staging, directory=None, prefix=()):
    directory = Path(staging) if directory is None else directory
    with os.scandir(directory) as iterator:
        entries = sorted(iterator, key=lambda entry: entry.name)
    for entry in entries:
        info = entry.stat(follow_symlinks=False)
        parts = prefix + (entry.name,)
        if stat.S_ISDIR(info.st_mode):
            yield from _staged_files(staging, Path(entry.path), parts)
        elif stat.S_ISREG(info.st_mode):
            yield Path(entry.path), parts
        else:
            raise ValueError('invalid staged receive file')


def _ensure_directory(destination, parts, created, stopped):
    current = destination
    for part in parts:
        if stopped is not None and stopped.is_set():
            raise ValueError('receive cancelled')
        candidate = current / part
        try:
            info = os.lstat(candidate)
        except FileNotFoundError:
            try:
                os.mkdir(candidate, 0o700)
            except FileExistsError:
                info = os.lstat(candidate)
            else:
                created.append(candidate)
                current = candidate
                continue
        if stat.S_ISLNK(info.st_mode):
            raise ValueError('receive destination contains a symlink')
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('receive destination path conflict')
        current = candidate
    return current


def _unique_directory_name(name, reserved):
    if name not in reserved:
        reserved.add(name)
        return name
    for number in range(1, 10000):
        candidate = f'{name} ({number})'
        if candidate not in reserved:
            reserved.add(candidate)
            return candidate
    raise ValueError('too many folder collisions')


def publish_files(staging, destination, stopped=None):
    """Move every staged file into destination, preserving relative directories.

    A staged top-level directory that already exists in destination is emitted
    under a fresh name such as "tree (1)", keeping the whole incoming folder
    together instead of merging it with the old directory.
    """
    staging = Path(staging)
    destination = Path(destination).resolve(strict=True)
    if not destination.is_dir():
        raise ValueError('save folder unavailable')
    entries = list(_staged_files(staging))
    for _path, parts in entries:
        folder_paths.split_wire_path('/'.join(parts))
    with os.scandir(destination) as iterator:
        reserved = {entry.name for entry in iterator}
    roots = {}
    for root in sorted({parts[0] for _path, parts in entries if len(parts) > 1}):
        roots[root] = _unique_directory_name(root, reserved)
    saved, created = [], []
    try:
        for path, parts in entries:
            if stopped is not None and stopped.is_set():
                raise ValueError('receive cancelled')
            if len(parts) > 1:
                root_name = roots[parts[0]]
                target_dir = _ensure_directory(destination, (root_name,) + parts[1:-1],
                                               created, stopped)
                folder_path = destination / root_name
            else:
                target_dir = destination
                folder_path = None
            size, digest = 0, hashlib.sha256()
            with path.open('rb') as source:
                while chunk := source.read(1024 * 1024):
                    if stopped is not None and stopped.is_set():
                        raise ValueError('receive cancelled')
                    size += len(chunk)
                    digest.update(chunk)
            mark_download(path)
            leaf = Path(parts[-1])
            stem, suffix = leaf.stem, leaf.suffix
            for attempt in range(10000):
                if stopped is not None and stopped.is_set():
                    raise ValueError('receive cancelled')
                name = leaf.name if not attempt else f'{stem} ({attempt}){suffix}'
                target = target_dir / name
                try:
                    place_exclusive(path, target)
                    break
                except FileExistsError:
                    continue
            else:
                raise ValueError('too many filename collisions')
            item = {'path': str(target), 'bytes': size, 'sha256': digest.hexdigest()}
            if folder_path is not None:
                item['folder'] = str(folder_path)
            saved.append(item)
        return saved
    except BaseException:
        for item in saved:
            Path(item['path']).unlink(missing_ok=True)
        for directory in reversed(created):
            try:
                directory.rmdir()
            except OSError:
                pass
        raise


def install_on_runtime(runtime_module):
    if getattr(runtime_module, '_folder_receive_installed', False):
        return
    original_protocol = runtime_module.protocol

    def protocol(name):
        module = original_protocol(name)
        if name == 'huawei-receive-probe':
            install_probe_hook(module)
        return module

    runtime_module.protocol = protocol
    runtime_module.publish_files = publish_files
    runtime_module._folder_receive_installed = True
