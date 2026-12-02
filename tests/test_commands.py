import os
import tempfile

from os.path import dirname, join as pathjoin
from unittest import TestCase
from unittest.mock import patch

os.environ['PLACARDS_CONFIG_PATH'] = pathjoin(dirname(__file__), 'config.ini')

from placards import config  # noqa: E402
from placards.__main__ import (  # noqa: E402
    apply_startup, load_startup, message_handler, startup_path,
)
from placards.platform import (  # noqa: E402
    parse_display, parse_output, parse_touch_devices,
)


XRANDR = '''Screen 0: minimum 320 x 200, current 1920 x 1080
HDMI-1 disconnected (normal left inverted right x axis y axis)
HDMI-2 connected 1920x1080+0+0 (normal left inverted right) 0mm x 0mm
DP-1 connected primary 1920x1080+0+0 (normal left inverted right) 0mm x 0mm
'''
XINPUT = '''⎡ Virtual core pointer\tid=2\t[master pointer  (3)]
\tReporting 2 classes:
\t\tClass originated from: 9. Type: XITouchClass
⎜   ↳ Virtual core XTEST pointer              \tid=4\t[slave  pointer  (2)]
\tReporting 1 classes:
\t\tClass originated from: 4. Type: XIButtonClass
⎜   ↳ ILITEK Multi-Touch                     \tid=9\t[slave  pointer  (2)]
\tReporting 3 classes:
\t\tClass originated from: 9. Type: XIButtonClass
\t\tClass originated from: 9. Type: XITouchClass
\t\tClass originated from: 9. Type: XITouchClass
⎣ Virtual core keyboard                   \tid=3\t[master keyboard (2)]
'''
ORIENTATION = {'command': 'orientation', 'state': 'left'}


class ParseTestCase(TestCase):
    def test_primary_output(self):
        self.assertEqual(parse_output(XRANDR), 'DP-1')

    def test_first_output(self):
        xrandr = XRANDR.replace(' primary', '')
        self.assertEqual(parse_output(xrandr), 'HDMI-2')

    def test_no_output(self):
        with self.assertRaises(ValueError):
            parse_output('HDMI-1 disconnected\n')

    def test_display(self):
        xset = 'DPMS (Energy Star):\n  DPMS is Enabled\n  Monitor is Off\n'
        self.assertEqual(parse_display(xset), 'off')

    def test_touch_devices(self):
        self.assertEqual(parse_touch_devices(XINPUT), ['9'])


class HandlerTestCase(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        config.set('STARTUP_PATH', pathjoin(self.tmp.name, 'startup.json'))

    def tearDown(self):
        self.tmp.cleanup()

    def test_unknown(self):
        r = message_handler({'command': 'bogus'})
        self.assertEqual(r['error'], 'Unknown command: bogus')

    @patch('placards.__main__.get_display', return_value='on')
    def test_display_query(self, get_display):
        r = message_handler({'command': 'display'})
        self.assertEqual(r, {'result': 'on', 'error': None})

    def test_invalid_display(self):
        r = message_handler({'command': 'display', 'state': 'dim'})
        self.assertEqual(r['error'], 'Invalid display state: dim')

    def test_invalid_orientation(self):
        r = message_handler({'command': 'orientation', 'state': 'up'})
        self.assertEqual(r['error'], 'Invalid orientation: up')

    @patch('placards.__main__.set_orientation')
    def test_startup(self, set_orientation):
        message = {'command': 'startup', 'commands': [ORIENTATION]}

        r = message_handler(message)
        self.assertEqual(r['result'], [{'result': 'left', 'error': None}])
        self.assertEqual(load_startup(), [ORIENTATION])

        # NOTE: Unchanged commands are not run again.
        r = message_handler(message)
        self.assertIs(r['result'], False)
        set_orientation.assert_called_once_with('left')

    @patch('placards.__main__.reboot')
    def test_startup_allowlist(self, reboot):
        message = {'command': 'startup', 'commands': [{'command': 'reboot'}]}
        r = message_handler(message)
        self.assertEqual(
            r['result'][0]['error'], 'Not a startup command: reboot')
        reboot.assert_not_called()


class StartupValidationTestCase(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        config.set('STARTUP_PATH', pathjoin(self.tmp.name, 'startup.json'))

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text):
        with open(startup_path(), 'w') as f:
            f.write(text)

    def test_refuses_bad_payloads(self):
        for commands in (None, {'command': 'orientation'}, ['orientation']):
            r = message_handler({'command': 'startup', 'commands': commands})
            self.assertIsNotNone(r['error'])

        self.assertEqual(load_startup(), [])

    def test_ignores_bad_files(self):
        for text in ('null', '{"a": 1}', '["orientation"]', 'not json'):
            self.write(text)
            self.assertEqual(load_startup(), [])

    @patch('placards.__main__.set_orientation', side_effect=RuntimeError)
    def test_boot_survives_failures(self, set_orientation):
        self.write('[{"command": "orientation", "state": "left"}]')
        apply_startup()
        set_orientation.assert_called_once_with('left')

    @patch('placards.__main__.set_orientation')
    @patch('placards.__main__.set_display')
    def test_display_on_reapplies(self, set_display, set_orientation):
        self.write('[{"command": "orientation", "state": "left"}]')
        message_handler({'command': 'display', 'state': 'on'})
        set_orientation.assert_called_once_with('left')
        message_handler({'command': 'display', 'state': 'off'})
        set_orientation.assert_called_once()
