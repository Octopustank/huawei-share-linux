import importlib.util
import socket
import struct
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from platform_linux import batch_sender, send_modes

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / 'vendor' / 'androp' / 'scripts' / 'huawei-transfer-probe.py'
for entry in (ROOT / 'platform_linux', ROOT / 'vendor' / 'androp' / 'Sources',
              ROOT / 'vendor' / 'androp' / 'scripts', ROOT):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))


def load_probe():
    spec = importlib.util.spec_from_file_location('huawei_transfer_probe_batch_test', PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Entry:
    def __init__(self, name, content=b''):
        self.name = name.encode('utf-8')
        self.size = len(content)
        self.content = content

    def chunks(self):
        for offset in range(0, len(self.content), 1422):
            yield self.content[offset:offset + 1422]


class GroupedBatchSenderTests(unittest.TestCase):
    def test_large_batch_uses_grouped_transactions_and_repeated_done_ack(self):
        module = load_probe()
        key = bytes(range(32))
        entries = [Entry(f'file_{i:03}.txt', b'hello' if i == 120 else b'')
                   for i in range(1, 121)]
        batch = module.batch_files.Batch(entries)
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        process = SimpleNamespace(stdin=left, stdout=left)
        phone_process = SimpleNamespace(stdout=right)
        observed = {'manifests': [], 'data': [], 'acks': []}
        errors = []

        def send_control(kind, transaction, payload):
            packet = module.dfile_encrypt_control(
                key, module.dfile_packet(kind, 0, transaction, payload))
            right.sendall(packet)

        def read_manifest(transaction, expected):
            entries_seen = []
            count_seen = None
            frames = 0
            while len(entries_seen) < expected:
                header, payload = module.read_dfile_frame(phone_process, 10)
                self.assertEqual(header[:3], (1, 0, 0))
                self.assertEqual(header[3], transaction)
                plain = module.dfile_decrypt_control(key, header, payload)
                count = struct.unpack_from('!H', plain)[0]
                count_seen = count if count_seen is None else count_seen
                self.assertEqual(count, count_seen)
                self.assertEqual(count, expected)
                offset = 2
                while offset < len(plain):
                    file_id, size, length = struct.unpack_from('!HQH', plain, offset)
                    offset += 12
                    name = plain[offset:offset + length]
                    offset += length
                    entries_seen.append((file_id, size, name))
                frames += 1
                self.assertLessEqual(frames, 10)
            self.assertEqual([fid for fid, _, _ in entries_seen], list(range(1, expected + 1)))
            observed['manifests'].append((transaction, count_seen, frames))

        def read_acks(transaction, count):
            for _ in range(count):
                header, payload = module.read_dfile_frame(phone_process, 10)
                self.assertEqual((header[0], header[3]), (7, transaction))
                self.assertEqual(module.dfile_decrypt_control(key, header, payload), b'')

        def phone():
            try:
                read_manifest(1, 100)
                ids = list(range(1, 101))
                send_control(2, 1, struct.pack('!100H', *ids))
                send_control(6, 1, struct.pack('!50H', *ids[:50]))
                read_acks(1, 1)
                send_control(6, 1, struct.pack('!50H', *ids[50:]))
                read_acks(1, 3)
                observed['acks'].append((1, 4))

                read_manifest(2, 20)
                ids = list(range(1, 21))
                send_control(2, 2, struct.pack('!20H', *ids))
                header, payload = module.read_dfile_frame(phone_process, 10)
                self.assertEqual(header[:4], (4, 3, 0, 2))
                self.assertEqual(struct.unpack_from('!H', payload)[0], 20)
                self.assertEqual(struct.unpack_from('!I', payload, 2)[0], 0)
                sealed = payload[6:-12]
                nonce = payload[-12:]
                plain = AESGCM(key[:16]).decrypt(nonce, sealed, b'A' * 64)
                self.assertEqual(struct.unpack_from('!HIH', plain), (20, 0, 2))
                self.assertEqual(plain[8:], b'hello')
                observed['data'].append((header[3], struct.unpack_from('!H', payload)[0]))
                # A device may close the transaction with a different final
                # transaction number; mirror HiShare and answer on its number.
                send_control(6, 1, struct.pack('!20H', *ids))
                read_acks(1, 3)
                observed['acks'].append((1, 3))
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=phone)
        thread.start()
        result = {}
        with mock.patch.object(batch_sender, 'BATCH_GAP_SECONDS', 0), \
             mock.patch.object(batch_sender, 'DONE_ACK_INTERVAL_SECONDS', 0):
            batch_sender.send_batch(module, process, key, batch, result, lambda: None)
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(observed['manifests'], [(1, 100, 2), (2, 20, 1)])
        self.assertEqual(observed['data'], [(2, 20)])
        self.assertEqual(observed['acks'], [(1, 4), (1, 3)])
        self.assertEqual(result['batch_transactions'], [
            {'transaction': 1, 'files': 100, 'bytes': 0},
            {'transaction': 2, 'files': 20, 'bytes': 5},
        ])
        self.assertEqual(result['batch_file_ids_queued'], list(range(1, 121)))
        self.assertEqual(result['batch_file_ids_done'], list(range(1, 121)))
        self.assertEqual(result['data_bytes_queued'], 5)
        self.assertTrue(result['dfile_transfer_done_received'])
        self.assertTrue(result['dfile_done_ack_sent'])
        self.assertTrue(result['file_data_sent'])

    def test_sender_tolerates_phone_closing_after_first_final_ack(self):
        module = load_probe()
        key = bytes(range(32))
        batch = module.batch_files.Batch(
            [Entry(f'f{i:03}.txt', b'') for i in range(1, 102)])
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        process = SimpleNamespace(stdin=left, stdout=left)
        phone_process = SimpleNamespace(stdout=right)
        errors = []

        def send_control(kind, transaction, payload):
            right.sendall(module.dfile_encrypt_control(
                key, module.dfile_packet(kind, 0, transaction, payload)))

        def read_manifest(transaction, expected):
            seen = 0
            while seen < expected:
                header, payload = module.read_dfile_frame(phone_process, 10)
                self.assertEqual(header[:3], (1, 0, 0))
                self.assertEqual(header[3], transaction)
                plain = module.dfile_decrypt_control(key, header, payload)
                self.assertEqual(struct.unpack_from('!H', plain)[0], expected)
                offset = 2
                while offset < len(plain):
                    _fid, _size, length = struct.unpack_from('!HQH', plain, offset)
                    offset += 12 + length
                    seen += 1

        def phone():
            try:
                read_manifest(1, 100)
                ids = struct.pack('!100H', *range(1, 101))
                send_control(2, 1, ids)
                send_control(6, 1, ids)
                for _ in range(3):
                    header, _payload = module.read_dfile_frame(phone_process, 10)
                    self.assertEqual((header[0], header[3]), (7, 1))
                read_manifest(2, 1)
                one = struct.pack('!H', 1)
                send_control(2, 2, one)
                send_control(6, 2, one)
                header, _payload = module.read_dfile_frame(phone_process, 10)
                self.assertEqual((header[0], header[3]), (7, 2))
                right.close()
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=phone)
        thread.start()
        result = {}
        with mock.patch.object(batch_sender, 'BATCH_GAP_SECONDS', 0), \
             mock.patch.object(batch_sender, 'DONE_ACK_INTERVAL_SECONDS', 0):
            batch_sender.send_batch(module, process, key, batch, result, lambda: None)
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(result['dfile_transfer_done_received'])
        self.assertEqual(result['batch_transactions'], [
            {'transaction': 1, 'files': 100, 'bytes': 0},
            {'transaction': 2, 'files': 1, 'bytes': 0},
        ])

    def test_probe_hook_only_replaces_batches_over_limit(self):
        module = load_probe()
        original = mock.MagicMock(return_value='original')
        module.batch_files.send = original
        send_modes.install_probe_hooks(module)
        small = SimpleNamespace(count=2)
        self.assertEqual(module.batch_files.send(module, None, b'key', small, {}, lambda: None),
                         'original')
        original.assert_called_once()
        with mock.patch.object(batch_sender, 'send_batch', return_value='grouped') as grouped:
            big = SimpleNamespace(count=101)
            self.assertEqual(module.batch_files.send(module, None, b'key', big, {}, lambda: None),
                             'grouped')
            grouped.assert_called_once()


if __name__ == '__main__':
    unittest.main()
