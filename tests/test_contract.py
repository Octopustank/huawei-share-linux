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


if __name__ == '__main__':
    unittest.main()
