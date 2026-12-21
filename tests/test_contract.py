import os
import tempfile
import unittest
from pathlib import Path

from huawei_share_linux.service import API_VERSION, ServiceConfig
from huawei_share_linux.trust import normalize_identifier


class ContractTests(unittest.TestCase):
    def test_api_version_is_positive(self):
        self.assertIsInstance(API_VERSION, int)
        self.assertGreater(API_VERSION, 0)

    def test_default_presence_is_safe(self):
        self.assertEqual(ServiceConfig().default_presence, 'trusted')

    def test_fingerprint_normalization(self):
        value = 'ab' * 32
        self.assertEqual(normalize_identifier(value), 'huawei-key:' + value)

    def test_file_paths_reject_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'target.txt'
            target.write_text('x')
            link = Path(folder) / 'link.txt'
            os.symlink(target, link)
            from huawei_share_linux.service import _paths
            self.assertEqual([p.name for p in _paths([str(target)])], ['target.txt'])
            with self.assertRaises(ValueError):
                _paths([str(link)])

    def test_file_paths_reject_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            from huawei_share_linux.service import _paths
            with self.assertRaisesRegex(ValueError, '不支持发送文件夹'):
                _paths([folder])

    def test_receive_transfer_reports_saved_files(self):
        from huawei_share_linux.service import HuaweiService
        service = HuaweiService(ServiceConfig())
        events = []
        service.set_event_sink(lambda name, payload: events.append((name, payload)))
        files = [{'path': '/tmp/photo.jpg', 'bytes': 3, 'sha256': 'ab'}]
        service._on_engine_event({'direction': 'receive', 'peer': 'Phone'}, 'received',
                                 {'count': 1, 'total': 3, 'files': files})
        self.assertEqual(events[0][0], 'TransferFinished')
        self.assertEqual(events[0][1]['files'], files)
        self.assertEqual(service.get_state()['last_transfer']['files'], files)


if __name__ == '__main__':
    unittest.main()
