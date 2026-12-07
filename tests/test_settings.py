import asyncio
import errno
import os
import tempfile
import unittest
from pathlib import Path

from huawei_share_linux.service import (DEFAULT_FOLDER, ServiceConfig, describe_folder_error,
                                        resolve_startup)
from huawei_share_linux.settings import Settings


class SettingsTests(unittest.TestCase):
    def test_receive_folder_survives_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            Settings(path).set_receive_folder('/tmp/photos')
            self.assertEqual(Settings(path).receive_folder, '/tmp/photos')

    def test_visibility_survives_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            Settings(path).set_visible(False)
            self.assertFalse(Settings(path).visible)

    def test_unreadable_file_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            path.write_text('{not json', encoding='utf-8')
            settings = Settings(path)
            self.assertEqual(settings.receive_folder, '')
            self.assertTrue(settings.visible)

    def test_settings_file_is_not_world_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            Settings(path).set_receive_folder('/tmp/photos')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class StartupPrecedenceTests(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.settings = Settings(Path(self._folder.name) / 'settings.json')
        self.settings.set_receive_folder('/saved/folder')
        self.settings.set_visible(False)

    def tearDown(self):
        self._folder.cleanup()

    def test_command_line_wins_over_saved_folder(self):
        folder, _presence = resolve_startup('/cli/folder', None, self.settings)
        self.assertEqual(folder, '/cli/folder')

    def test_saved_folder_is_used_without_command_line(self):
        folder, _presence = resolve_startup('', None, self.settings)
        self.assertEqual(folder, '/saved/folder')

    def test_default_folder_is_used_without_saved_folder(self):
        empty = Settings(Path(self._folder.name) / 'absent.json')
        folder, _presence = resolve_startup('', None, empty)
        self.assertEqual(folder, DEFAULT_FOLDER)

    def test_explicit_presence_wins_over_saved_visibility(self):
        _folder, presence = resolve_startup('', 'everyone', self.settings)
        self.assertEqual(presence, 'everyone')

    def test_saved_visibility_selects_hidden(self):
        _folder, presence = resolve_startup('', None, self.settings)
        self.assertEqual(presence, 'hidden')

    def test_default_presence_is_trusted_when_nothing_saved(self):
        empty = Settings(Path(self._folder.name) / 'absent.json')
        _folder, presence = resolve_startup('', None, empty)
        self.assertEqual(presence, 'trusted')


class FolderErrorTests(unittest.TestCase):
    def test_errno_maps_to_readable_reason(self):
        self.assertEqual(describe_folder_error(OSError(errno.EACCES, 'x')), '目录不可写')
        self.assertEqual(describe_folder_error(OSError(errno.EROFS, 'x')), '目录在只读文件系统上')

    def test_unknown_errno_keeps_the_original_text(self):
        self.assertEqual(describe_folder_error(OSError(errno.EIO, 'boom')), 'boom')


class ReceiveFolderTests(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.config = ServiceConfig(
            folder=Path(self._folder.name) / 'inbox',
            settings_file=str(Path(self._folder.name) / 'settings.json'))

    def tearDown(self):
        self._folder.cleanup()

    def test_set_receive_folder_creates_it_and_persists(self):
        from huawei_share_linux.service import HuaweiService
        service = HuaweiService(self.config)
        target = Path(self._folder.name) / 'chosen'
        self.assertTrue(asyncio.run(service.set_receive_folder(str(target))))
        self.assertTrue(target.is_dir())
        self.assertEqual(Settings(self.config.settings_file).receive_folder, str(target.resolve()))

    def _blocked_folder(self, name):
        blocked = Path(self._folder.name) / name
        blocked.mkdir()
        os.chmod(blocked, 0o555)
        self.addCleanup(self._restore, blocked)
        return blocked

    def _restore(self, blocked):
        try:
            os.chmod(blocked, 0o755)
        except OSError:
            pass

    def test_unusable_folder_is_reported_and_rejected(self):
        from huawei_share_linux.service import HuaweiService
        blocked = self._blocked_folder('blocked')
        service = HuaweiService(self.config)
        self.assertFalse(asyncio.run(service.set_receive_folder(str(blocked / 'inbox'))))
        self.assertTrue(service._folder_error)
        self.assertEqual(Settings(self.config.settings_file).receive_folder, '')

    def test_folder_failure_emits_a_failed_transfer(self):
        from huawei_share_linux.service import HuaweiService
        blocked = self._blocked_folder('blocked2')
        service = HuaweiService(self.config)
        events = []
        service.set_event_sink(lambda name, payload: events.append((name, payload)))
        service.folder = str(blocked / 'inbox')
        self.assertFalse(service._ensure_receive_folder())
        service._report_folder_failure()
        name, payload = events[-1]
        self.assertEqual(name, 'TransferFinished')
        self.assertFalse(payload['ok'])
        self.assertEqual(payload['direction'], 'receive')
        self.assertIn('接收目录不可用', payload['detail'])


if __name__ == '__main__':
    unittest.main()
