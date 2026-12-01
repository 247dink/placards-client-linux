import re
import os
import shlex
import shutil
import socket
import logging
import subprocess


VNC_TIMEOUT = 30
PORT_PATTERN = re.compile(b'PORT=(\\d+)')
REBOOT = 'shutdown -r now'
# NOTE: DPMS must be enabled to force the display off. Timeouts stay at 0
# (see STARTUP), so it never blanks on its own; touch input wakes it.
DISPLAY_COMMANDS = {
    'on': ('xset dpms force on', 'xset s reset'),
    'off': ('xset +dpms', 'xset dpms force off'),
}
MONITOR_PATTERN = re.compile(r'Monitor is (\w+)')
ORIENTATIONS = ('normal', 'left', 'right', 'inverted')
PRIMARY_PATTERN = re.compile(r'^(\S+) connected primary', re.M)
CONNECTED_PATTERN = re.compile(r'^(\S+) connected', re.M)
DEVICE_PATTERN = re.compile(r'id=(\d+)')

LOGGER = logging.getLogger(__name__)
LOGGER.addHandler(logging.NullHandler())


def file_path(s):
    if os.path.isfile(s):
        return s
    else:
        raise FileNotFoundError(s)


def dir_path(s):
    if os.path.isdir(s):
        return s
    else:
        raise NotADirectoryError(s)


def bin_path(s):
    file_path(s)
    if os.access(s, os.X_OK):
        return s
    else:
        raise PermissionError(s)


def get_addr():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(0)
    try:
        s.connect(('8.8.8.8', 1))

    except Exception:
        pass

    return s.getsockname()[0]


def run_command(command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **kwargs):
    cmd = shlex.split(command)
    bin = shutil.which(cmd[0])
    if not bin:
        LOGGER.warning('Could not find program %s', cmd[0])
        return
    return subprocess.Popen(
        [bin, *cmd[1:]],
        stdout=stdout,
        stderr=stderr,
        **kwargs,
    )


def run_x11vnc():
    'Run x11vnc and retrieve port'
    p = run_command(
        f'x11vnc -q -timeout {VNC_TIMEOUT}', stdout=subprocess.PIPE)

    if not p or p.poll():
        raise subprocess.CalledProcessError('Process died')

    try:
        line = p.stdout.readline()
        LOGGER.error('Process out: %s', line)
        m = PORT_PATTERN.match(line)
        LOGGER.error('Match: %s', m)
        return int(m.groups()[0])

    except (AttributeError, IndexError) as e:
        raise ValueError('Could not determine x11vnc port: %s', e.args[0])


def get_hostname():
    return socket.gethostname()


def reboot():
    p = run_command(REBOOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = p.communicate()
    LOGGER.debug('Reboot out: %s, err: %s', out, err)
    if p.returncode != 0:
        raise subprocess.CalledProcessError(p.returncode, REBOOT, err)


def check_output(command):
    "Run command and wait for it. Return stdout, raise on failure."
    p = run_command(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p is None:
        raise FileNotFoundError(shlex.split(command)[0])

    out, err = p.communicate()
    LOGGER.debug('Command: %s, out: %s, err: %s', command, out, err)
    if p.returncode != 0:
        raise subprocess.CalledProcessError(p.returncode, command, err)

    return out.decode()


def set_display(state):
    "Turn the display on or off using DPMS."
    commands = DISPLAY_COMMANDS.get(state)
    if commands is None:
        raise ValueError(f'Invalid display state: {state}')

    for command in commands:
        check_output(command)


def parse_display(xset):
    "Return the display state ('on', 'off', ...) from xset q."
    m = MONITOR_PATTERN.search(xset)
    if m is None:
        raise ValueError('Could not read display state')

    return m[1].lower()


def get_display():
    return parse_display(check_output('xset q'))


def parse_output(xrandr):
    "Return the primary (or first) connected output from xrandr --query."
    primary = PRIMARY_PATTERN.search(xrandr)
    if primary:
        return primary[1]

    connected = CONNECTED_PATTERN.search(xrandr)
    if connected is None:
        raise ValueError('No connected display found')

    return connected[1]


def _line_device(line, device):
    "Return the device a line of xinput list --long output belongs to."
    if line.startswith('\t'):
        return device

    m = DEVICE_PATTERN.search(line)
    if m is None:
        return device

    if 'slave' not in line:
        return None

    return m[1]


def parse_touch_devices(xinput):
    "Return ids of touch devices from xinput list --long."
    devices = []
    device = None
    for line in xinput.splitlines():
        device = _line_device(line, device)
        if device is None:
            continue

        if 'XITouchClass' not in line:
            continue

        if device in devices:
            continue

        devices.append(device)

    return devices


def set_orientation(orientation):
    "Rotate the display and map touch input to match."
    if orientation not in ORIENTATIONS:
        raise ValueError(f'Invalid orientation: {orientation}')

    output = parse_output(check_output('xrandr --query'))
    check_output(f'xrandr --output {output} --rotate {orientation}')

    # NOTE: map-to-output accounts for rotation, so touch follows.
    devices = parse_touch_devices(check_output('xinput list --long'))
    for device in devices:
        check_output(f'xinput map-to-output {device} {output}')
