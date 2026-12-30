import hashlib
import importlib.util
import io
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from platform_linux import (batch_receiver, batch_sender, folder_paths,
                            folder_receive, folder_send, send_modes)

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / 'vendor' / 'androp' / 'scripts' / 'huawei-transfer-probe.py'
RECEIVE_PROBE = ROOT / 'vendor' / 'androp' / 'scripts' / 'huawei-receive-probe.py'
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


def parse_offer(module, payload):
    outer = module.tlvs(payload)
    assert len(outer) == 1 and outer[0][0] == 7
    return dict(module.tlvs(outer[0][1]))


def parse_preview(module, payload):
    outer = module.tlvs(payload)
    assert len(outer) == 1 and outer[0][0] == 8
    fields = dict(module.tlvs(outer[0][1]))
    return fields[11].decode('utf-8'), json.loads(fields[13].decode('utf-8'))


class FolderPathTests(unittest.TestCase):
    def test_valid_relative_paths_split_into_segments(self):
        self.assertEqual(folder_paths.split_wire_path('相册/2024/a.jpg'),
                         ('相册', '2024', 'a.jpg'))
        self.assertEqual(folder_paths.split_wire_path('a.txt'.encode()), ('a.txt',))

    def test_unsafe_paths_are_rejected(self):
        for value in ('', '/abs.txt', '../x', 'a/../b', 'a//b', 'a/', 'a\\b',
                      'C:/x', 'a\x00b', 'a\nb', 'a /b', 'a./b'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    folder_paths.split_wire_path(value)
        with self.assertRaises(ValueError):
            folder_paths.split_wire_path(b'\xff')

    def test_wire_key_normalizes_case_and_unicode(self):
        self.assertEqual(folder_paths.wire_key(('É', 'a.txt')),
                         folder_paths.wire_key(('e\u0301', 'A.TXT')))


class FolderSendTests(unittest.TestCase):
    def make_tree(self, root):
        tree = Path(root) / 'tree'
        (tree / 'sub' / 'deep').mkdir(parents=True)
        (tree / '空目录').mkdir()
        (tree / 'a.txt').write_text('alpha')
        (tree / 'sub' / 'b.bin').write_bytes(b'bravo')
        (tree / 'sub' / 'deep' / 'c.bin').write_bytes(b'charlie')
        os.symlink(tree / 'a.txt', tree / 'link.txt')
        return tree

    def test_collect_expands_folders_and_skips_links_and_empty_dirs(self):
        with tempfile.TemporaryDirectory() as folder:
            tree = self.make_tree(folder)
            outside = Path(folder) / 'single.txt'
            outside.write_text('one')
            collected = folder_send.collect(
                [tree, outside], max_files=100, max_file=10**9, max_total=10**9)
            names = [candidate.wire_name for candidate in collected.files]
            self.assertEqual(collected.folder_count, 1)
            self.assertEqual(collected.skipped, 1)
            self.assertEqual(names, [
                ('tree', 'a.txt'), ('tree', 'sub', 'b.bin'),
                ('tree', 'sub', 'deep', 'c.bin'), ('single.txt',),
            ])
            self.assertEqual(collected.total, len('alpha') + 5 + 7 + 3)

    def test_collect_rejects_empty_or_duplicate_roots(self):
        with tempfile.TemporaryDirectory() as folder:
            empty = Path(folder) / 'empty'
            empty.mkdir()
            with self.assertRaises(ValueError):
                folder_send.collect([empty], max_files=100, max_file=10**9, max_total=10**9)
            left = Path(folder) / 'left'
            right = Path(folder) / 'right'
            left.mkdir(); right.mkdir()
            (left / 'same').mkdir(); (right / 'same').mkdir()
            (left / 'same' / 'a.txt').write_text('a')
            (right / 'same' / 'b.txt').write_text('b')
            with self.assertRaises(ValueError):
                folder_send.collect([left / 'same', right / 'same'],
                                    max_files=100, max_file=10**9, max_total=10**9)

    def test_snapshot_round_trip_preserves_wire_names(self):
        probe = load_probe()
        folder_send.install_probe_hooks(probe)
        with tempfile.TemporaryDirectory() as folder:
            tree = self.make_tree(folder)
            snapshot = Path(folder) / 'snap'
            snapshot.mkdir()
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(folder_send.SNAPSHOT_ROOT_ENV, None)
                os.environ.pop(folder_send.FOLDER_COUNT_ENV, None)
                batch = probe.batch_files.Batch.from_paths([tree], snapshot_dir=snapshot)
                names = [entry.name.decode() for entry in batch.entries]
                self.assertEqual(names, ['tree/a.txt', 'tree/sub/b.bin', 'tree/sub/deep/c.bin'])
                self.assertEqual(batch.folder_count, 1)
                self.assertEqual(batch.count, 3)
                self.assertEqual(os.environ[folder_send.SNAPSHOT_ROOT_ENV], str(snapshot.resolve()))
                self.assertEqual(os.environ[folder_send.FOLDER_COUNT_ENV], '1')
                for entry in batch.entries:
                    self.assertTrue(entry.path.is_relative_to(snapshot))
                    self.assertEqual(b''.join(entry.chunks()), (Path(folder) / entry.name.decode()).read_bytes())
                child = probe.batch_files.Batch.from_paths([entry.path for entry in batch.entries])
                self.assertEqual([entry.name for entry in child.entries],
                                 [entry.name for entry in batch.entries])
                self.assertEqual([entry.size for entry in child.entries],
                                 [entry.size for entry in batch.entries])

    def test_preview_mtimes_include_nested_files(self):
        with tempfile.TemporaryDirectory() as folder:
            tree = self.make_tree(folder)
            stamp = 1700000000123 * 1_000_000
            os.utime(tree / 'sub' / 'b.bin', ns=(stamp, stamp))
            mapping = folder_send.preview_mtimes([tree])
            self.assertEqual(mapping['a.txt'], (tree / 'a.txt').stat().st_mtime_ns // 1_000_000)
            self.assertEqual(mapping['b.bin'], 1700000000123)
            self.assertNotIn('link.txt', mapping)

    def test_folder_offer_and_preview_use_relative_paths_safely(self):
        probe = load_probe()
        envelope = {folder_send.FOLDER_COUNT_ENV: '1'}
        with mock.patch.dict(os.environ, envelope, clear=False):
            send_modes.install_probe_hooks(probe)
            fields = parse_offer(probe, probe.offer(
                'tree/a.jpg', 123, 2, 'PC',
                filenames=['tree/a.jpg', 'tree/sub/b.png']))
            self.assertEqual(fields[1], b'4')
            self.assertEqual(fields[3], b'2')
            self.assertEqual(fields[5], b'1')
            self.assertEqual(fields[6], b'2')
            self.assertEqual(json.loads(fields[7].decode()),
                             {'.jpg': 1, '.png': 1})
            names, metadata = parse_preview(probe, probe.file_preview(
                ['tree/a.jpg', 'tree/sub/b.png']))
            self.assertEqual(names, 'a.jpg|b.png')
            self.assertEqual(metadata['date_added'], [-1, -1])

    def test_folder_count_wins_even_in_as_file_mode(self):
        probe = load_probe()
        with mock.patch.dict(os.environ, {folder_send.FOLDER_COUNT_ENV: '2'}, clear=False):
            send_modes.install_probe_hooks(probe, 'file')
            fields = parse_offer(probe, probe.offer(
                'x/a.jpg', 10, 1, 'PC', filenames=['x/a.jpg']))
        self.assertEqual(fields[1], b'4')
        self.assertEqual(fields[5], b'2')

    def test_manifest_frames_carry_relative_names(self):
        probe = load_probe()
        folder_send.install_probe_hooks(probe)
        send_modes.install_probe_hooks(probe)
        entries = [folder_send.FolderDiskFile.__new__(folder_send.FolderDiskFile)
                   for _ in range(101)]
        for index, entry in enumerate(entries):
            entry.name = f'tree/file_{index:03}.txt'.encode()
            entry.size, entry.path, entry.sha256 = 0, Path('/dev/null'), ''
            entry.identity = ()
        batch = folder_send.FolderBatch(entries, folder_count=1)
        frames = list(batch_sender._manifest_frames(probe, batch, 1))
        payloads = []
        payload = struct.pack('!H', batch.count)
        for file_id, entry in enumerate(batch.entries, 1):
            unit = struct.pack('!HQH', file_id, entry.size, len(entry.name)) + entry.name
            if len(payload) + len(unit) > 1400:
                payloads.append(payload)
                payload = struct.pack('!H', batch.count)
            payload += unit
        payloads.append(payload)
        self.assertEqual(len(frames), len(payloads))
        self.assertGreater(len(frames), 1)
        for frame, plain in zip(frames, payloads):
            self.assertEqual(frame[:6], struct.pack('!BBHH', 1, 0, 0, 1))
            self.assertEqual(frame[8:], plain)


class FolderOfferTests(unittest.TestCase):
    def test_offer_counts_use_tag6_for_folder_offers(self):
        counts = folder_receive.offer_counts({
            1: b'4', 3: b'0', 4: b'304335', 5: b'1', 6: b'101'})
        self.assertEqual(counts['count'], 101)
        self.assertEqual(counts['folders'], 1)
        self.assertEqual(counts['size'], 304335)
        self.assertEqual(counts['send_type'], 4)

    def test_tag3_still_works_for_plain_offers(self):
        counts = folder_receive.offer_counts({1: b'3', 3: b'7', 4: b'10', 5: b'0', 6: b'7'})
        self.assertEqual(counts['count'], 7)
        self.assertEqual(counts['folders'], 0)


class FolderReceiveTests(unittest.TestCase):
    def test_receives_nested_paths_across_transactions_and_publishes(self):
        probe = load_module('probe_folder_recv_test', PROBE)
        channels = load_module('channels_folder_recv_test', CHANNELS)
        key = bytes(range(32))
        first_content = b'hello'
        second_content = bytes(range(256)) * 7 + b'tail'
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
            return probe.dfile_decrypt_control(key, header, payload)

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
                send_control(1, 1, manifest_payload(2, [
                    (1, 'tree/a.txt', len(first_content)),
                ]))
                send_control(1, 1, manifest_payload(2, [
                    (2, 'tree/sub/empty.txt', 0),
                ]))
                acked = set()
                for _ in range(2):
                    plain = read_control(2, 1)
                    acked |= set(struct.unpack('!' + 'H' * (len(plain) // 2), plain))
                self.assertEqual(acked, {1, 2})
                for sequence, flags, chunk in chunk_flags(first_content):
                    right.sendall(batch_sender._data_chunk(
                        probe, key, chunk, sequence, flags, 1, 1))
                done = read_control(6, 1)
                self.assertEqual(set(struct.unpack('!' + 'H' * (len(done) // 2), done)), {1, 2})
                for _ in range(3):
                    send_control(7, 1, b'')
                send_control(1, 2, manifest_payload(1, [
                    (1, 'tree/sub/deep/b.bin', len(second_content)),
                ]))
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
            staging = Path(folder) / 'staging'
            final = Path(folder) / 'final'
            final.mkdir()
            result = {'preview_ack_sent': True}
            reader = batch_receiver.receive(
                probe, SimpleNamespace(decrypt_data_chunk=channels.decrypt_data_chunk),
                process, key, batch, staging, result, lambda: None)
            with self.assertRaises(StopIteration):
                for _ in range(200):
                    next(reader)
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertTrue(result['dfile_done_ack_verified'])
            self.assertEqual((staging / 'tree' / 'a.txt').read_bytes(), first_content)
            self.assertEqual((staging / 'tree' / 'sub' / 'empty.txt').read_bytes(), b'')
            self.assertEqual((staging / 'tree' / 'sub' / 'deep' / 'b.bin').read_bytes(), second_content)
            saved = folder_receive.publish_files(staging, final)
            self.assertEqual((final / 'tree' / 'a.txt').read_bytes(), first_content)
            self.assertEqual((final / 'tree' / 'sub' / 'empty.txt').read_bytes(), b'')
            self.assertEqual((final / 'tree' / 'sub' / 'deep' / 'b.bin').read_bytes(), second_content)
            self.assertEqual({Path(item['path']) for item in saved},
                             {final / 'tree' / 'a.txt', final / 'tree' / 'sub' / 'empty.txt',
                              final / 'tree' / 'sub' / 'deep' / 'b.bin'})
        process.stdin.close()
        process.stdout.close()
        left.close()
        right.close()

    def reject_manifest(self, entries, count=None):
        probe = load_module('probe_folder_reject_test', PROBE)
        channels = load_module('channels_folder_reject_test', CHANNELS)
        key = bytes(range(32))
        total = sum(size for _file_id, _name, size in entries)
        batch = probe.batch_files.IncomingBatch(count or len(entries), total)
        left, right = socket.socketpair()
        process = SimpleNamespace(stdin=left.makefile('wb'), stdout=left.makefile('rb'))
        right.sendall(probe.dfile_settings())
        payload = struct.pack('!H', len(entries))
        for file_id, name, size in entries:
            encoded = name.encode('utf-8')
            payload += struct.pack('!HQH', file_id, size, len(encoded)) + encoded
        right.sendall(probe.dfile_encrypt_control(key, probe.dfile_packet(1, 0, 1, payload)))
        with tempfile.TemporaryDirectory() as folder:
            staging = Path(folder) / 'staging'
            result = {'preview_ack_sent': True}
            reader = batch_receiver.receive(
                probe, SimpleNamespace(decrypt_data_chunk=channels.decrypt_data_chunk),
                process, key, batch, staging, result, lambda: None)
            with self.assertRaises(ValueError):
                for _ in range(20):
                    next(reader)
            self.assertFalse(staging.exists())
            self.assertEqual(list(Path(folder).rglob('*')), [])
        process.stdin.close()
        process.stdout.close()
        left.close()
        right.close()

    def test_receiver_rejects_traversal_and_absolute_paths(self):
        for name in ('../evil.txt', '/abs.txt', 'tree/../../x', 'tree\\x'):
            with self.subTest(name=name):
                self.reject_manifest([(1, name, 4)])

    def test_receiver_rejects_file_directory_conflicts(self):
        self.reject_manifest([(1, 'a', 1), (2, 'a/b', 1)])
        self.reject_manifest([(1, 'A/b', 1), (2, 'a', 1)])


class FolderPublishTests(unittest.TestCase):
    def test_publish_renames_the_whole_folder_on_collision(self):
        with tempfile.TemporaryDirectory() as folder:
            staging = Path(folder) / 'staging'
            final = Path(folder) / 'final'
            (staging / 'tree' / 'sub').mkdir(parents=True)
            (staging / 'tree' / 'a.txt').write_text('new')
            (staging / 'tree' / 'sub' / 'b.txt').write_text('nested')
            (final / 'tree').mkdir(parents=True)
            (final / 'tree' / 'a.txt').write_text('old')
            saved = folder_receive.publish_files(staging, final)
            self.assertEqual((final / 'tree' / 'a.txt').read_text(), 'old')
            self.assertEqual((final / 'tree (1)' / 'a.txt').read_text(), 'new')
            self.assertEqual((final / 'tree (1)' / 'sub' / 'b.txt').read_text(), 'nested')
            self.assertFalse((final / 'tree' / 'sub').exists())
            self.assertEqual(len(saved), 2)
            self.assertEqual({item['folder'] for item in saved}, {str(final / 'tree (1)')})
            self.assertFalse((staging / 'tree' / 'a.txt').exists())
            self.assertFalse((staging / 'tree' / 'sub' / 'b.txt').exists())

    def test_publish_renames_folder_past_existing_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            staging = Path(folder) / 'staging'
            final = Path(folder) / 'final'
            outside = Path(folder) / 'outside'
            (staging / 'tree').mkdir(parents=True)
            final.mkdir(); outside.mkdir()
            (staging / 'tree' / 'a.txt').write_text('data')
            os.symlink(outside, final / 'tree')
            saved = folder_receive.publish_files(staging, final)
            self.assertEqual((final / 'tree (1)' / 'a.txt').read_text(), 'data')
            self.assertTrue((final / 'tree').is_symlink())
            self.assertEqual(saved[0]['path'], str(final / 'tree (1)' / 'a.txt'))
            self.assertEqual(list(outside.iterdir()), [])

    def test_publish_keeps_flat_file_collision_names(self):
        with tempfile.TemporaryDirectory() as folder:
            staging = Path(folder) / 'staging'
            final = Path(folder) / 'final'
            staging.mkdir(); final.mkdir()
            (staging / 'notes.txt').write_text('new')
            (final / 'notes.txt').write_text('old')
            saved = folder_receive.publish_files(staging, final)
            self.assertEqual((final / 'notes.txt').read_text(), 'old')
            self.assertEqual((final / 'notes (1).txt').read_text(), 'new')
            self.assertNotIn('folder', saved[0])

    def stream_transfer(self, staging, final, entries, close_before_done=False):
        probe = load_module('probe_folder_stream_test', PROBE)
        channels = load_module('channels_folder_stream_test', CHANNELS)
        key = bytes(range(32))
        total = sum(len(content) for _name, content in entries)
        batch = probe.batch_files.IncomingBatch(len(entries), total)
        left, right = socket.socketpair()
        process = SimpleNamespace(stdin=left.makefile('wb'), stdout=left.makefile('rb'))
        right.sendall(probe.dfile_settings())
        manifest = struct.pack('!H', len(entries))
        for file_id, (name, content) in enumerate(entries, 1):
            encoded = name.encode('utf-8')
            manifest += struct.pack('!HQH', file_id, len(content), len(encoded)) + encoded
        right.sendall(probe.dfile_encrypt_control(key, probe.dfile_packet(1, 0, 1, manifest)))
        for file_id, (_name, content) in enumerate(entries, 1):
            chunks = [content[offset:offset + 1422] for offset in range(0, len(content), 1422)]
            for sequence, chunk in enumerate(chunks):
                end = sequence == len(chunks) - 1
                flags = 3 if end else (0 if sequence == 0 else 1)
                right.sendall(batch_sender._data_chunk(
                    probe, key, chunk, sequence, flags, file_id, 1))
        if close_before_done:
            right.shutdown(socket.SHUT_WR)
        else:
            right.sendall(probe.dfile_encrypt_control(key, probe.dfile_packet(7, 0, 1, b'')))
        result = {'preview_ack_sent': True}
        reader = batch_receiver.receive(
            probe, SimpleNamespace(decrypt_data_chunk=channels.decrypt_data_chunk),
            process, key, batch, staging, result, lambda: None,
            publish_files=lambda tree, _records: folder_receive.publish_files(tree, final))
        try:
            for _ in range(200):
                try:
                    next(reader)
                except StopIteration:
                    break
            else:
                self.fail('receiver did not finish')
        finally:
            for handle in (process.stdin, process.stdout):
                try:
                    handle.close()
                except OSError:
                    pass
            left.close()
            right.close()
        return result

    def test_folder_is_published_once_after_completion(self):
        with tempfile.TemporaryDirectory() as folder:
            staging = Path(folder) / 'staging'
            final = Path(folder) / 'final'
            (final / 'tree').mkdir(parents=True)
            (final / 'tree' / 'a.txt').write_text('old')
            result = self.stream_transfer(staging, final, [
                ('tree/a.txt', b'new'), ('tree/sub/b.txt', b'nested')])
            self.assertTrue(result['dfile_done_ack_verified'])
            self.assertEqual((final / 'tree' / 'a.txt').read_text(), 'old')
            self.assertEqual((final / 'tree (1)' / 'a.txt').read_bytes(), b'new')
            self.assertEqual((final / 'tree (1)' / 'sub' / 'b.txt').read_bytes(), b'nested')
            saved = result['saved_files']
            self.assertEqual(len(saved), 2)
            self.assertEqual({item['folder'] for item in saved}, {str(final / 'tree (1)')})
            self.assertFalse((staging / 'tree' / 'a.txt').exists())

    def test_failed_folder_transfer_leaves_destination_untouched(self):
        with tempfile.TemporaryDirectory() as folder:
            staging = Path(folder) / 'staging'
            final = Path(folder) / 'final'
            final.mkdir()
            with self.assertRaises(ValueError):
                self.stream_transfer(staging, final, [
                    ('tree/a.txt', b'new'), ('tree/sub/b.txt', b'nested')],
                    close_before_done=True)
            self.assertEqual(list(final.iterdir()), [])

    def test_publish_rejects_staging_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            staging = Path(folder) / 'staging'
            final = Path(folder) / 'final'
            (staging / 'tree').mkdir(parents=True)
            final.mkdir()
            target = Path(folder) / 'outside.txt'
            target.write_text('data')
            os.symlink(target, staging / 'tree' / 'link.txt')
            with self.assertRaises(ValueError):
                folder_receive.publish_files(staging, final)
            self.assertEqual(list(final.iterdir()), [])


class FolderWiringTests(unittest.TestCase):
    def test_runtime_installs_folder_hooks(self):
        import huawei_runtime
        import huawei_share_linux.runtime  # noqa: F401
        probe = huawei_runtime.protocol('huawei-receive-probe')
        self.assertTrue(getattr(probe, '_folder_offer_installed', False))
        self.assertIs(huawei_runtime.publish_files, folder_receive.publish_files)

    def test_receive_failure_logs_the_underlying_error(self):
        module = load_module('receive_probe_logging_test', RECEIVE_PROBE)
        folder_receive.install_probe_hook(module)
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(Exception):
            module.inspect_offer(SimpleNamespace(), b'', {}, lambda: None)
        self.assertIn('receive failed:', stderr.getvalue())


def load_probe():
    return load_module('probe_folder_send_test', PROBE)


if __name__ == '__main__':
    unittest.main()
