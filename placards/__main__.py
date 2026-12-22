import os
import json
import glob
import tempfile
import logging
import asyncio
import argparse
import signal

from os.path import dirname, expanduser, join as pathjoin

import aiohttp
from aiohttp.client_exceptions import ClientError
from pyppeteer import launch
from pyppeteer.errors import PageError, BrowserError

from placards.__version__ import __version__
from placards import config
from placards.errors import ConfigError
from placards.platform import (
    get_addr, run_command, run_x11vnc, file_path, dir_path, bin_path,
    get_hostname, reboot, get_display, set_display, set_orientation,
)


LOGGER = logging.getLogger(__name__)
LOGGER.addHandler(logging.NullHandler())
STARTUP = [
    # Hide mouse cursor.
    'unclutter',

    # Disable screen blanking and screensaver.
    'xset s noblank',
    'xset s off',
    'xset -dpms',
    # The display command re-enables DPMS ("force off" does that), so
    # zero the timeouts to keep the screen from blanking on its own.
    'xset dpms 0 0 0',
]
PREFERENCES_PATH = 'Default/Preferences'
DEFAULT_STARTUP_PATH = '~/.placards/startup.json'
# NOTE: Commands the server may ask us to replay at boot.
STARTUP_COMMANDS = ('orientation',)
LOADING_HTML = pathjoin(dirname(__file__), 'html/index.html')
# NOTE: pyppeteer waits a fixed 30 s for Chrome's debug port; on a slow
# (cold) boot Chrome can take longer, and the client would exit leaving
# Chrome on a blank page. Retry, killing the leftover Chrome first.
CHROME_LAUNCH_TRIES = 5
CHROME_RETRY_DELAY = 5


def getLogLevelNames():
    if callable(getattr(logging, 'getLevelNamesMapping', None)):
        return logging.getLevelNamesMapping().keys()

    return [
        logging.getLevelName(x)
        for x in range(1, 101)
        if not logging.getLevelName(x).startswith('Level')
    ]


def kill_chrome(profile_dir):
    "Kill any Chrome left running on our profile (a failed launch)."
    flag = f'--user-data-dir={profile_dir}'.encode()
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            with open(f'/proc/{pid}/cmdline', 'rb') as f:
                args = f.read().split(b'\0')
        except OSError:
            continue
        if flag in args:
            try:
                os.kill(int(pid), signal.SIGKILL)
            except OSError:
                pass


async def chrome(chrome_bin, profile_dir, debug=False):
    "Launch Chrome, retrying when it is too slow to start."
    for attempt in range(1, CHROME_LAUNCH_TRIES + 1):
        try:
            return await _chrome(chrome_bin, profile_dir, debug)

        except BrowserError as e:
            if attempt == CHROME_LAUNCH_TRIES:
                raise
            LOGGER.warning(
                'Chrome launch failed (%s), retry %i of %i',
                str(e).strip(), attempt, CHROME_LAUNCH_TRIES - 1)
            kill_chrome(profile_dir)
            await asyncio.sleep(CHROME_RETRY_DELAY)


async def _chrome(chrome_bin, profile_dir, debug=False):
    "Launch Chrome browser and navigate to placards server."
    args = [
        '--start-maximized',
        '--start-fullscreen',
        '--no-default-browser-check',
        '--autoplay-policy=no-user-gesture-required',
        f'--user-agent="Placards Linux Client {__version__}"',
    ]
    if config.getbool('IGNORE_CERTIFICATE_ERRORS', False):
        args.append('--ignore-certificate-errors')
    if not debug:
        args.extend([
            '--noerrdialogs',
            '--disable-infobars',
            '--kiosk',
        ])
    browser = await launch(
        headless=False,
        args=args,
        ignoreDefaultArgs=["--enable-automation"],
        dumpio=debug,
        executablePath=chrome_bin,
        userDataDir=profile_dir,
        defaultViewport=None,
        autoClose=False,
    )
    page = (await browser.pages())[0]
    return browser, page


def edit_json_file(path, **kwargs):
    "Change keys in .json file and save."
    try:
        with open(path, 'r') as f:
            o = json.load(f)
        for key, value in kwargs.items():
            o[key] = value
        with tempfile.NamedTemporaryFile('wt',
                                         prefix=dirname(path),
                                         delete=False) as f:
            json.dump(o, f)
            os.remove(path)
            os.rename(f.name, path)

    except Exception:
        LOGGER.exception('Error modifying JSON file: %s', path)


def setup(profile_dir):
    "Set up directories, permission, environment."
    # Ensure profile directory exists.
    try:
        os.makedirs(profile_dir)

    except FileExistsError:
        pass

    # Run startup commands to prepare X.
    for command in STARTUP:
        LOGGER.debug('Running startup command', command)
        run_command(command)

    for fn in glob.glob('Singleton*', root_dir=profile_dir):
        try:
            os.remove(pathjoin(profile_dir, fn))

        except Exception:
            LOGGER.warning(
                'Could not delete Singleton file %s', fn, exc_info=True)

    # Clear away crash status from Chrome prefs.
    edit_json_file(
        pathjoin(profile_dir, PREFERENCES_PATH),
        exited_cleanly=True,
        exit_type='Normal',
    )


def _reboot(message):
    reboot()
    return True


def _vnc(message):
    port = run_x11vnc()
    return {'host': get_addr(), 'port': port}


def _info(message):
    return {
        'hostname': get_hostname(),
        'addr': get_addr(),
        'version': __version__,
        'type': 'Linux',
    }


def _display(message):
    state = message.get('state')
    if state is None:
        return get_display()

    set_display(state)
    if state == 'on':
        # NOTE: The touchscreen may reconnect when the panel wakes, which
        # drops its mapping; re-apply orientation and friends.
        apply_startup()

    return state


def _orientation(message):
    set_orientation(message.get('state'))
    return message['state']


def startup_path():
    return expanduser(config.get('STARTUP_PATH', DEFAULT_STARTUP_PATH))


def valid_commands(commands):
    "Startup commands must be a list of command objects."
    if not isinstance(commands, list):
        return False

    return all(isinstance(c, dict) for c in commands)


def load_startup():
    "Load the startup commands saved from the server."
    try:
        with open(startup_path(), 'r') as f:
            commands = json.load(f)

    except FileNotFoundError:
        return []

    except ValueError:
        LOGGER.exception('Invalid startup file: %s', startup_path())
        return []

    if not valid_commands(commands):
        LOGGER.error('Ignoring invalid startup file: %s', startup_path())
        return []

    return commands


def save_startup(commands):
    path = startup_path()
    os.makedirs(dirname(path), exist_ok=True)
    with open(f'{path}.tmp', 'w') as f:
        json.dump(commands, f)
    os.replace(f'{path}.tmp', path)


def _run_startup_command(message):
    if not isinstance(message, dict):
        return {'result': None, 'error': 'Not a command object'}

    if message.get('command') not in STARTUP_COMMANDS:
        error = f'Not a startup command: {message.get("command")}'
        return {'result': None, 'error': error}

    return message_handler(message)


def run_startup(commands):
    "Run startup commands, return their results."
    return [_run_startup_command(message) for message in commands]


def apply_startup():
    "Run the saved startup commands; never raises (boot must go on)."
    try:
        results = run_startup(load_startup())

    except Exception:
        LOGGER.exception('Startup commands failed')
        return

    for result in results:
        LOGGER.info('Startup command result: %s', result)


def _startup(message):
    commands = message.get('commands', [])
    if not valid_commands(commands):
        raise ValueError('commands must be a list of command objects')

    if commands == load_startup():
        return False

    save_startup(commands)
    return run_startup(commands)


HANDLERS = {
    'reboot': _reboot,
    'vnc': _vnc,
    'info': _info,
    'display': _display,
    'orientation': _orientation,
    'startup': _startup,
}


def message_handler(message):
    command = message.get('command')
    LOGGER.info('Received placards command: %s', command)

    handler = HANDLERS.get(command)
    if handler is None:
        return {'result': None, 'error': f'Unknown command: {command}'}

    try:
        result = handler(message)

    except Exception as e:
        LOGGER.exception('Command %s failed', command)
        return {'result': None, 'error': str(e)}

    return {'result': result, 'error': None}


class EnvDefault(argparse.Action):
    def __init__(self, env_var, required=True, default=None, **kwargs):
        if env_var and env_var in os.environ:
            default = os.environ[env_var]
        if required and default:
            required = False
        super().__init__(default=default, required=required, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)


async def main():
    "Main entry point."
    debug = config.getbool('DEBUG', False)
    log_level_name = config.get(
        'LOG_LEVEL',
        'INFO' if not debug else 'DEBUG'
    ).upper()
    log_file_path = config.get('LOG_FILE', None)
    log_level = getattr(logging, log_level_name)
    loading_url = f'file://{LOADING_HTML}'

    root = logging.getLogger()
    root.addHandler(logging.StreamHandler())
    if log_file_path:
        root.addHandler(
            logging.RotatingFileHandler(
                log_file_path, maxBytes=(10 * (1024 ** 2)), backupCount=3))
    root.setLevel(log_level)

    LOGGER.debug('Loading web client...')

    try:
        url = config.SERVER_URL
        chrome_bin = config.CHROME_BIN_PATH
        profile_dir = config.PROFILE_DIR

    except ConfigError as e:
        LOGGER.error('You must configure %s in config.ini!', e.args[0])
        return

    setup(profile_dir)

    # NOTE: Apply server settings (orientation etc.) before Chrome opens.
    apply_startup()

    browser, page = await chrome(chrome_bin, profile_dir, debug)
    page.setDefaultNavigationTimeout(0)

    # NOTE: Handle platform commands from web client.
    await page.exposeFunction('placardsServer', message_handler)
    LOGGER.info('placardsServer function exposed.')

    # NOTE: Reload page on HUP signal.
    loop = asyncio.get_event_loop()
    loop.add_signal_handler(
        signal.SIGHUP,
        lambda: asyncio.create_task(page.reload()),
    )

    # NOTE: Show loading page while waiting for server.
    while True:
        try:
            async with aiohttp.ClientSession() as s:
                await s.head(
                    url,
                    ssl=not config.getbool('IGNORE_CERTIFICATE_ERRORS', False)
                )
            break

        except ClientError:
            await page.goto(loading_url)
            LOGGER.warning('Error preloading url: %s', url, exc_info=True)
            await asyncio.sleep(5.0)

    await asyncio.sleep(3.0)

    # NOTE: Load web app.
    while True:
        try:
            # We need this page to load, so we will keep trying until it works.
            await page.goto(url, waitUntil='networkidle2')
            break

        except PageError:
            LOGGER.warning('Error loading url: %s', url)
            await asyncio.sleep(5.0)

    try:
        # Once the page is loaded, wait for it to close.
        while not page.isClosed():
            await asyncio.sleep(0.1)

    finally:
        await browser.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(prog='Placards Linux Client')
    parser.add_argument(
        '-d', '--debug', choices=['true', 'false'],
        action=EnvDefault, env_var='DEBUG', required=False,
    )
    parser.add_argument(
        '-i', '--ignore-certificate-errors',
        action=EnvDefault, env_var='IGNORE_CERTIFICATE_ERRORS', required=False)
    parser.add_argument('-l', '--log-file', type=file_path, required=False)
    parser.add_argument(
        '-v', '--log-level',
        choices=getLogLevelNames(),
        action=EnvDefault, env_var='LOG_LEVEL', required=False)
    parser.add_argument('-u', '--url', type=str, required=False)
    parser.add_argument(
        '-p', '--profile-dir',
        type=dir_path, action=EnvDefault, env_var='PROFILE_DIR',
        required=False,
    )
    parser.add_argument(
        '-c', '--chrome-bin-path',
        required=False, type=bin_path, action=EnvDefault,
        env_var='CHROME_BIN_PATH',
    )

    args = parser.parse_args()

    for arg in ('debug', 'log_file', 'log_level', 'url',
                'profile_dir', 'chrome_bin_path', 'ignore_certificate_errors'):
        if not getattr(args, arg):
            continue
        config.set(arg.upper(), getattr(args, arg))

    asyncio.run(main())
