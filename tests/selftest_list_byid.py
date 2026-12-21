#!/usr/bin/env python3
"""Red/green selftest: list --json names a by-id daemon's real device, and
discover finds serial-discover installed beside serial-agent when PATH lacks it.

Fixture: a state dir with one daemon started from a /dev/serial/by-id path and
one from a tty, each played by a sleeping serial-agent-fake. Exits 0 on GREEN.
"""
import contextlib, io, json, os, shutil, stat, sys, tempfile, types
from importlib.machinery import SourceFileLoader
from pathlib import Path
from fake_daemon import spawn_fake

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))

TD = Path(tempfile.mkdtemp(prefix='sa-listbyid-'))
BASE = TD / 'state'
os.environ['SERIAL_AGENT_BASE'] = str(BASE)
os.environ['BOARD_CFG'] = str(TD / 'boards.conf')
(TD / 'boards.conf').write_text('')
sa = SourceFileLoader('sa', AGENT).load_module()
results, procs = [], []


def check(ok, what):
    results.append(bool(ok))
    print(f'  [{"ok" if ok else "FAIL"}] {what}')


def daemon(name, device, node):
    d = BASE / name
    d.mkdir(parents=True)
    p = spawn_fake(); procs.append(p)
    (d / 'daemon.pid').write_text(str(p.pid))
    (d / 'status.json').write_text(json.dumps(
        {'state': 'SHELL', 'via': 'relay', 'device': device, 'node': node}))


BYID = 'usb-FTDI_FT232R_USB_UART_X1-if00-port0'
try:
    daemon(BYID, f'/dev/serial/by-id/{BYID}', '/dev/ttyUSB12')
    daemon('ttyUSB1', '/dev/ttyUSB1', '/dev/ttyUSB1')
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        sa.cmd_list(types.SimpleNamespace(json=True, verbose=False))
    rows = {r.get('name'): r for r in json.loads(out.getvalue())}
    b = rows.get(BYID, {})
    check(b.get('device') == f'/dev/serial/by-id/{BYID}',
          f'a by-id daemon lists its real device path (got {b.get("device")!r})')
    check(b.get('node') == '/dev/ttyUSB12', f'a by-id daemon lists its tty node (got {b.get("node")!r})')
    t = rows.get('ttyUSB1', {})
    check(t.get('device') == '/dev/ttyUSB1' and t.get('node') == '/dev/ttyUSB1',
          f'a tty daemon is unchanged (got {t!r})')
    check(all(os.path.basename(r['device']) == n for n, r in rows.items()),
          'basename(device) is still the name every command takes')

    # discover with serial-discover only beside serial-agent, not on PATH
    bindir = TD / 'bin'; bindir.mkdir()
    fake_sd = bindir / 'serial-discover'
    fake_sd.write_text('#!/bin/sh\necho "[]"\n')
    fake_sd.chmod(fake_sd.stat().st_mode | stat.S_IXUSR)
    sa._SCRIPT_DIR = bindir
    os.environ['PATH'] = '/nonexistent'
    check(sa._sibling_tool('serial-discover') == str(fake_sd)
          if hasattr(sa, '_sibling_tool') else False,
          'serial-discover is found beside serial-agent without PATH')
finally:
    for p in procs:
        p.kill(); p.wait()
    shutil.rmtree(TD, ignore_errors=True)

print('GREEN' if all(results) else 'RED')
sys.exit(0 if all(results) else 1)
