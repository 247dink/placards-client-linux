import asyncio
import subprocess
import sys
import unittest
from unittest import mock

from pyppeteer.errors import BrowserError

from placards import __main__ as main


class KillChromeTestCase(unittest.TestCase):
    def test_kills_only_our_profile(self):
        sleeper = [sys.executable, '-c', 'import time; time.sleep(60)']
        ours = subprocess.Popen(
            sleeper + ['--user-data-dir=/tmp/placards-test-profile/'])
        other = subprocess.Popen(
            sleeper + ['--user-data-dir=/tmp/other-profile/'])
        try:
            self.assertIsNone(ours.poll())
            main.kill_chrome('/tmp/placards-test-profile/')
            self.assertEqual(-9, ours.wait(timeout=5))
            self.assertIsNone(other.poll())
        finally:
            for p in (ours, other):
                p.kill()
                p.wait()


class ChromeRetryTestCase(unittest.TestCase):
    def test_retries_then_succeeds(self):
        launch = mock.AsyncMock(side_effect=[
            BrowserError('Browser closed unexpectedly:'), ('browser', 'page')])
        with mock.patch.object(main, '_chrome', launch), \
                mock.patch.object(main, 'kill_chrome') as kill, \
                mock.patch.object(main, 'CHROME_RETRY_DELAY', 0):
            result = asyncio.run(main.chrome('chrome', '/tmp/p/'))
        self.assertEqual(('browser', 'page'), result)
        self.assertEqual(2, launch.call_count)
        kill.assert_called_once_with('/tmp/p/')

    def test_gives_up(self):
        launch = mock.AsyncMock(side_effect=BrowserError('closed'))
        with mock.patch.object(main, '_chrome', launch), \
                mock.patch.object(main, 'kill_chrome'), \
                mock.patch.object(main, 'CHROME_RETRY_DELAY', 0):
            with self.assertRaises(BrowserError):
                asyncio.run(main.chrome('chrome', '/tmp/p/'))
        self.assertEqual(main.CHROME_LAUNCH_TRIES, launch.call_count)
