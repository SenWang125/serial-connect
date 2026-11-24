#!/usr/bin/env python3
"""Red/green selftest: discover, connect and list name each port's adapter.

The adapter name comes from the USB manufacturer and product strings, so a
board on an Arduino Bughopper reads "Arduino Bughopper" next to the chip name
FT231X. serial-common.sh builds it from udev's ID_VENDOR_ENC/ID_MODEL_ENC and
serial-agent from sysfs; both must give the same name for the same strings.
The chip column and the JSON "chip" field must not change.

Fixtures: a fake udevadm on PATH and a fake sysfs tree. No port is opened.
Exits 0 on GREEN, 1 on RED.
"""
import json, os, subprocess, sys, tempfile
from importlib.machinery import SourceFileLoader
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
def _find(name):
    return next(p for p in (os.path.join(HERE, name),
                            os.path.join(HERE, os.pardir, 'bin', name))
                if os.path.exists(p))
AGENT = _find('serial-agent')
COMMON = _find('serial-common.sh')

TD = Path(tempfile.mkdtemp(prefix='sa-adapter-'))
os.environ['SERIAL_AGENT_BASE'] = str(TD / 'state')
sa = SourceFileLoader('sa', AGENT).load_module()

results = []
def check(cond, msg, detail=''):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}"
          f"{'  (' + detail + ')' if detail and not cond else ''}")

# (manufacturer, product, udev ID_VENDOR_ENC, udev ID_MODEL_ENC, expected)
CASES = [
    ('Arduino', 'Bughopper', 'Arduino', 'Bughopper', 'Arduino Bughopper'),
    ('FTDI', 'Quad RS232-HS', 'FTDI', 'Quad\\x20RS232-HS', 'FTDI Quad RS232-HS'),
    ('FTDI', 'USB <-> Serial Converter', 'FTDI',
     'USB\\x20\\x3c-\\x3e\\x20Serial\\x20Converter', 'FTDI USB <-> Serial Converter'),
    ('Texas Instruments', 'XDS110 (03.00.00.43) Embed with CMSIS-DAP',
     'Texas\\x20Instruments',
     'XDS110\\x20\\x2803.00.00.43\\x29\\x20Embed\\x20with\\x20CMSIS-DAP',
     'Texas Instruments XDS110 Embed with CMSIS-DAP'),
    ('Raspberry Pi', 'Raspberry Pi Debug Probe', 'Raspberry\\x20Pi',
     'Raspberry\\x20Pi\\x20Debug\\x20Probe', 'Raspberry Pi Debug Probe'),
    ('', 'CP2102 USB to UART', '', 'CP2102\\x20USB\\x20to\\x20UART', 'CP2102 USB to UART'),
    ('', '', '', '', ''),
]

def bash(script, env=None):
    return subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                          timeout=20, env=env)

# 1. Python name builder
if not hasattr(sa, '_adapter_name'):
    check(False, 'serial-agent defines _adapter_name')
else:
    for man, prod, _, _, want in CASES:
        got = sa._adapter_name(man, prod)
        check(got == want, f'python  {man!r} + {prod!r} -> {want!r}', f'got {got!r}')

# 2. Shell name builder, same expectations from the udev-encoded strings
for _, _, venc, menc, want in CASES:
    r = bash(f'source "{COMMON}" >/dev/null 2>&1; '
             f'declare -F adapter_name >/dev/null || exit 3; '
             f'adapter_name \'{venc}\' \'{menc}\'')
    check(r.returncode == 0 and r.stdout == want,
          f'shell   {venc!r} + {menc!r} -> {want!r}',
          f'rc={r.returncode} got {r.stdout!r}')

# 3. Python: name read from a fake sysfs tree, '' when the tty has no USB parent
sys_root = TD / 'sys'
usb = sys_root / 'devices' / 'usb1' / '1-1'
iface = usb / '1-1:1.0'
iface.mkdir(parents=True)
for k, v in {'idVendor': '0403', 'idProduct': '6015', 'serial': 'DK0M4QR8',
             'manufacturer': 'Arduino', 'product': 'Bughopper'}.items():
    (usb / k).write_text(v + '\n')
tty = sys_root / 'class' / 'tty'
(tty / 'ttyUSB9').mkdir(parents=True)
(tty / 'ttyUSB9' / 'device').symlink_to(iface)
plat = sys_root / 'devices' / 'platform' / 'serial8250'
plat.mkdir(parents=True)
(tty / 'ttyS0').mkdir()
(tty / 'ttyS0' / 'device').symlink_to(plat)
sa.SYSFS_ROOT = str(sys_root)
if hasattr(sa, '_sysfs_adapter'):
    got = sa._sysfs_adapter('ttyUSB9')
    check(got == 'Arduino Bughopper', 'python  sysfs ttyUSB9 -> Arduino Bughopper', f'got {got!r}')
    got = sa._sysfs_adapter('ttyS0')
    check(got == '', 'python  sysfs non-USB tty -> empty', f'got {got!r}')
    got = sa._sysfs_adapter('ttyNONE')
    check(got == '', 'python  sysfs missing tty -> empty', f'got {got!r}')
else:
    check(False, 'serial-agent defines _sysfs_adapter')

# 4. Shell: enumerate_devices fills ADAPTERS and leaves CHIPS as before.
# /dev/null stands in for the port (a char device, never opened here).
bindir = TD / 'bin'
bindir.mkdir()
(bindir / 'udevadm').write_text('#!/bin/sh\ncat <<EOF\n'
    'ID_VENDOR_ID=0403\nID_MODEL_ID=6015\nID_SERIAL_SHORT=DK0M4QR8\n'
    'ID_USB_INTERFACE_NUM=00\nID_VENDOR_ENC=Arduino\nID_MODEL_ENC=Bughopper\nEOF\n')
(bindir / 'udevadm').chmod(0o755)
env = dict(os.environ, PATH=f'{bindir}:{os.environ["PATH"]}')
r = bash(f'source "{COMMON}" >/dev/null 2>&1; load_config >/dev/null 2>&1; '
         'ls() { echo /dev/null; }; enumerate_devices; '
         'printf "%s|%s|%s\\n" "${DEVS[0]}" "${CHIPS[0]}" "${ADAPTERS[0]-UNSET}"', env)
check(r.stdout.strip() == '/dev/null|FT231X|Arduino Bughopper',
      'shell   enumerate_devices: CHIPS=FT231X, ADAPTERS=Arduino Bughopper',
      f'rc={r.returncode} got {r.stdout.strip()!r} err {r.stderr.strip()[:200]!r}')

# 5. serial-discover --json carries "adapter" beside the unchanged "chip".
src = Path(_find('serial-discover')).read_text()
check('"adapter":"%s"' in src and '"chip":"%s"' in src,
      'serial-discover --json emits both "chip" and "adapter"')

# 6. serial-agent list shows an Adapter column and a JSON "adapter" field.
lst = Path(AGENT).read_text()
body = lst[lst.index('def cmd_list('):lst.index('def cmd_ops(')]
check('"Adapter"' in body and "'adapter'" in body,
      'serial-agent list has an Adapter column and JSON field')

print('GREEN' if all(results) else 'RED')
sys.exit(0 if all(results) else 1)
