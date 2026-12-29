import importlib.util
import socket
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from platform_linux import batch_receiver, batch_sender

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / 'vendor' / 'androp' / 'scripts' / 'huawei-transfer-probe.py'
CHANNELS = ROOT / 'vendor' / 'androp' / 'scripts' / 'huawei-receive-channels.py'
for entry in (ROOT / 'platform_linux', ROOT / 'vendor' / 'androp' / 'Sources',
              ROOT / 'vendor' / 'androp' / 'scripts', ROOT):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MultiTransactionReceiveTests(unittest.TestCase):
    def test_runtime_installs_the_batch_receive_hook(self):
        import huawei_runtime
        import huawei_share_linux.runtime  # noqa: F401
        receiver = huawei_runtime.protocol('huawei-receive-probe')
        channels = huawei_runtime.protocol('huawei-receive-channels')
        self.assertIs(receiver.transfer.batch_files.receive, batch_receiver.receive)
        self.assertTrue(channels._repeat_preview_installed)

    def test_repeated_preview_is_validated_and_reacknowledged(self):
        module = SimpleNamespace(fixture_preview=lambda t, body, expected=None, diagnostics=None:
                                 diagnostics.update({'validated': True}))
        batch_receiver.install_channels_hook(module)
        result = {'preview_ack_sent': True}
        module.fixture_preview(None, b'body', diagnostics=result)
        self.assertFalse(result['preview_ack_sent'])
        self.assertEqual(result['repeated_preview_acknowledged'], 1)
        self.assertTrue(result['validated'])
        first = {'validated': True}
        module.fixture_preview(None, b'body', diagnostics=first)
        self.assertEqual(first, {'validated': True})

    def test_receives_two_transactions_and_splits_manifest_frames(self):
        probe = load_module('probe_receive_test', PROBE)
        channels = load_module('channels_receive_test', CHANNELS)
        key = bytes(range(32))
        first_content = b'hello'
        second_content = bytes(range(256)) * 7 + b'tail'  # 1796 bytes, two chunks
        batch = probe.batch_files.IncomingBatch(3, len(first_content) + len(second_content))
        left, right = socket.socketpair()
        process = SimpleNamespace(stdin=left.makefile('wb'), stdout=left.makefile('rb'))
        phone_process = SimpleNamespace(stdout=right)
        errors = []

        def send_control(kind, transaction, payload):
            right.sendall(probe.dfile_encrypt_control(
                key, probe.dfile_packet(kind, 0, transaction, payload)))

        def read_control(expected_kind, expected_trans):
            header, payload = probe.read_dfile_frame(phone_process, 10)
            self.assertEqual((header[0], header[3]), (expected_kind, expected_trans))
            plain = probe.dfile_decrypt_control(key, header, payload)
            return plain

        def manifest_payload(count, entries):
            payload = struct.pack('!H', count)
            for file_id, name, size in entries:
                encoded = name.encode('utf-8')
                payload += struct.pack('!HQH', file_id, size, len(encoded)) + encoded
            return payload

        def chunk_flags(content):
            chunks = [content[offset:offset + 1422] for offset in range(0, len(content), 1422)]
            for index, chunk in enumerate(chunks):
                end = index == len(chunks) - 1
                flags = 3 if end else (0 if index == 0 else 1)
                yield index, flags, chunk

        def phone():
            try:
                right.sendall(probe.dfile_settings())
                header, _payload = probe.read_dfile_frame(phone_process, 10)
                self.assertEqual(header[0], 8)

                # Transaction 1: two manifest frames, one empty file and one text file.
                send_control(1, 1, manifest_payload(2, [(1, 'empty.txt', 0)]))
                send_control(1, 1, manifest_payload(2, [(2, 'a.txt', len(first_content))]))
                acked = set()
                for _ in range(2):
                    plain = read_control(2, 1)
                    acked |= set(struct.unpack('!' + 'H' * (len(plain) // 2), plain))
                self.assertEqual(acked, {1, 2})
                for sequence, flags, chunk in chunk_flags(first_content):
                    right.sendall(batch_sender._data_chunk(
                        probe, key, chunk, sequence, flags, 2, 1))
                done = read_control(6, 1)
                self.assertEqual(set(struct.unpack('!' + 'H' * (len(done) // 2), done)), {1, 2})
                for _ in range(3):
                    send_control(7, 1, b'')

                # Transaction 2: one file of two data chunks, IDs restart at 1.
                send_control(1, 2, manifest_payload(1, [(1, 'b.bin', len(second_content))]))
                plain = read_control(2, 2)
                self.assertEqual(struct.unpack('!H', plain), (1,))
                for sequence, flags, chunk in chunk_flags(second_content):
                    right.sendall(batch_sender._data_chunk(
                        probe, key, chunk, sequence, flags, 1, 2))
                done = read_control(6, 2)
                self.assertEqual(struct.unpack('!H', done), (1,))
                for _ in range(3):
                    send_control(7, 2, b'')
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=phone)
        thread.start()
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / 'staging'
            result = {'preview_ack_sent': True}
            reader = batch_receiver.receive(
                probe, SimpleNamespace(decrypt_data_chunk=channels.decrypt_data_chunk),
                process, key, batch, destination, result, lambda: None)
            finished = False
            for _ in range(100):
                try:
                    next(reader)
                except StopIteration:
                    finished = True
                    break
            self.assertTrue(finished)
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual((destination / 'empty.txt').read_bytes(), b'')
            self.assertEqual((destination / 'a.txt').read_bytes(), first_content)
            self.assertEqual((destination / 'b.bin').read_bytes(), second_content)
            self.assertTrue(result['dfile_done_ack_verified'])
            self.assertTrue(result['file_received'])
            self.assertTrue(result['saved_content_verified'])
            self.assertFalse(result['reference_content_verified'])
            self.assertEqual(result['received_progress_bytes'],
                             len(first_content) + len(second_content))
            self.assertEqual(len(result['received_files']), 3)
            self.assertEqual([item['file_id'] for item in result['received_files']], [1, 2, 3])
        process.stdin.close()
        process.stdout.close()
        left.close()
        right.close()


if __name__ == '__main__':
    unittest.main()
