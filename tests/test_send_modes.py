import asyncio
import importlib.util
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from platform_linux import send_modes
from huawei_share_linux.service import ServiceConfig

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / 'vendor' / 'androp' / 'scripts' / 'huawei-transfer-probe.py'


def load_probe():
    spec = importlib.util.spec_from_file_location('huawei_transfer_probe_test', PROBE)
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


class GalleryClassificationTests(unittest.TestCase):
    def test_image_and_video_extensions(self):
        for suffix in ('jpg', 'JPG', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'heic',
                       'heif', 'dng', 'tif', 'tiff', 'avif', 'mp4', 'mov', 'mkv',
                       'avi', '3gp', 'm4v', 'webm', 'flv', 'wmv', 'mpg', 'mpeg', 'ts'):
            self.assertTrue(send_modes.is_gallery_name('file.' + suffix), suffix)

    def test_other_files_are_not_gallery(self):
        for name in ('a.pdf', 'a.zip', 'a.txt', 'a.docx', 'a.cr2', 'a.svg', 'README', ''):
            self.assertFalse(send_modes.is_gallery_name(name), name)

    def test_batch_classification(self):
        self.assertFalse(send_modes.is_gallery_batch([]))
        self.assertTrue(send_modes.is_gallery_batch(['a.jpg', 'b.PNG']))
        self.assertTrue(send_modes.is_gallery_batch(['a.heic', 'b.mov']))
        self.assertTrue(send_modes.is_gallery_batch(['clip.mp4']))
        self.assertFalse(send_modes.is_gallery_batch(['a.jpg', 'b.pdf']))
        self.assertFalse(send_modes.is_gallery_batch(['a.pdf', 'b.zip']))


class PreviewMetadataTests(unittest.TestCase):
    def test_real_timestamps_and_unknown_values(self):
        ms = 1700000000123
        metadata = json.loads(send_modes.build_preview_metadata(['a.jpg', 'b.txt'], {'a.jpg': ms}).decode('utf-8'))
        expected_time = datetime.fromtimestamp(ms / 1000).strftime('%Y:%m:%d %H:%M:%S')
        self.assertEqual(metadata['date_added'], [ms, -1])
        self.assertEqual(metadata['date_taken'], [ms, -1])
        self.assertEqual(metadata['detail_time'], [expected_time, ''])

    def test_invalid_values_fall_back_to_unknown(self):
        metadata = json.loads(send_modes.build_preview_metadata(
            ['a.jpg', 'b.jpg'], {'a.jpg': True, 'b.jpg': -5}).decode('utf-8'))
        self.assertEqual(metadata['date_added'], [-1, -1])
        self.assertEqual(metadata['date_taken'], [-1, -1])
        self.assertEqual(metadata['detail_time'], ['', ''])

    def test_wire_time_rejects_bad_input(self):
        self.assertEqual(send_modes.format_wire_time(None), '')
        self.assertEqual(send_modes.format_wire_time(True), '')
        self.assertEqual(send_modes.format_wire_time(-1), '')

    def test_load_preview_mtimes_filters_bad_entries(self):
        raw = json.dumps({'a.jpg': 123, 'b.jpg': -1, 'c.jpg': 'x', 'd.jpg': True})
        self.assertEqual(send_modes.load_preview_mtimes({'HUASHARE_PREVIEW_MTIMES': raw}), {'a.jpg': 123})
        self.assertEqual(send_modes.load_preview_mtimes({'HUASHARE_PREVIEW_MTIMES': '{bad'}), {})
        self.assertEqual(send_modes.load_preview_mtimes({}), {})


class ProbeHookTests(unittest.TestCase):
    def test_default_mode_sets_tag1_zero_and_keeps_other_fields(self):
        module = load_probe()
        send_modes.install_probe_hooks(module)
        fields = parse_offer(module, module.offer('a.jpg', 123, 2, 'PC', filenames=['a.jpg', 'b.png']))
        self.assertEqual(fields[1], b'0')
        self.assertEqual(fields[2], b'PC')
        self.assertEqual(fields[3], b'2')
        self.assertEqual(fields[4], b'123')
        self.assertEqual(json.loads(fields[7].decode('utf-8')), {'.jpg': 1, '.png': 1})
        self.assertEqual(fields[16], b'0')

    def test_default_mode_routes_mixed_and_video_batches(self):
        module = load_probe()
        send_modes.install_probe_hooks(module)
        self.assertEqual(parse_offer(module, module.offer(
            'clip.mp4', 10, 1, 'PC', filenames=['clip.mp4']))[1], b'0')
        self.assertEqual(parse_offer(module, module.offer(
            'a.heic', 10, 2, 'PC', filenames=['a.heic', 'b.mov']))[1], b'0')
        self.assertEqual(parse_offer(module, module.offer(
            'a.jpg', 10, 2, 'PC', filenames=['a.jpg', 'b.pdf']))[1], b'3')
        self.assertEqual(parse_offer(module, module.offer(
            'a.pdf', 10, 1, 'PC', filenames=['a.pdf']))[1], b'3')

    def test_file_mode_forces_tag1_three_even_for_photos(self):
        module = load_probe()
        send_modes.install_probe_hooks(module, 'file')
        self.assertEqual(parse_offer(module, module.offer(
            'a.jpg', 10, 1, 'PC', filenames=['a.jpg']))[1], b'3')

    def test_preview_uses_real_mtimes_from_env(self):
        module = load_probe()
        ms = 1700000000123
        env = {'HUASHARE_PREVIEW_MTIMES': json.dumps({'a.jpg': ms})}
        with mock.patch.dict(os.environ, env):
            send_modes.install_probe_hooks(module)
            names, metadata = parse_preview(module, module.file_preview(['a.jpg', 'b.txt']))
        self.assertEqual(names, 'a.jpg|b.txt')
        expected_time = datetime.fromtimestamp(ms / 1000).strftime('%Y:%m:%d %H:%M:%S')
        self.assertEqual(metadata, {
            'date_added': [ms, -1],
            'date_taken': [ms, -1],
            'detail_time': [expected_time, ''],
        })

    def test_preview_without_env_uses_unknown_values(self):
        module = load_probe()
        with mock.patch.dict(os.environ, {}, clear=True):
            send_modes.install_probe_hooks(module)
            names, metadata = parse_preview(module, module.file_preview(['a.jpg']))
        self.assertEqual(names, 'a.jpg')
        self.assertEqual(metadata, {'date_added': [-1], 'date_taken': [-1], 'detail_time': ['']})

    def test_preview_keeps_name_validation(self):
        module = load_probe()
        send_modes.install_probe_hooks(module)
        with self.assertRaises(ValueError):
            module.file_preview([])


class PreviewEnvironmentTests(unittest.TestCase):
    def test_send_files_exposes_source_mtime_to_child_and_restores_env(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'photo.jpg'
            path.write_bytes(b'x')
            stamp_ns = 1700000000123 * 1_000_000
            os.utime(path, ns=(stamp_ns, stamp_ns))
            seen = {}

            class Runtime:
                async def send(self, peer_id, paths, label, request_id):
                    seen['env'] = os.environ.get('HUASHARE_PREVIEW_MTIMES')
                    seen['args'] = (peer_id, paths, label, request_id)

            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop('HUASHARE_PREVIEW_MTIMES', None)
                asyncio.run(send_modes.send_files(Runtime(), 'peer', [path], 'PC', 'req'))
                self.assertNotIn('HUASHARE_PREVIEW_MTIMES', os.environ)
        self.assertEqual(json.loads(seen['env']), {'photo.jpg': 1700000000123})
        self.assertEqual(seen['args'][0], 'peer')

    def test_send_files_restores_previous_env_value(self):
        class Runtime:
            async def send(self, peer_id, paths, label, request_id):
                pass

        with mock.patch.dict(os.environ, {'HUASHARE_PREVIEW_MTIMES': 'old'}, clear=False):
            asyncio.run(send_modes.send_files(Runtime(), 'peer', [], 'PC', 'req'))
            self.assertEqual(os.environ.get('HUASHARE_PREVIEW_MTIMES'), 'old')

    def test_service_defaults_to_automatic_gallery(self):
        self.assertFalse(ServiceConfig().send_as_file)


if __name__ == '__main__':
    unittest.main()
