#!/usr/bin/env python3
"""Red/green selftest: a daemon stays bound to the USB adapter it started on.

When its adapter goes away and the kernel hands the same ttyUSBn to another
adapter, the daemon must not open that node (no read, no probe CR). When the
same adapter comes back, it must reattach. A serial-numbered adapter that
comes back under another node name is followed there.

Fixture: socat pty pairs play the boards and a fake sysfs tree gives each pty
an adapter identity, so no hardware is opened. Exits 0 on GREEN, 1 on RED.
"""
import os, shutil, subprocess, sys, tempfile, threading, time
from importlib.machinery import SourceFileLoader
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))

TD = Path(tempfile.mkdtemp(prefix='sa-ident-'))
os.environ['SERIAL_AGENT_BASE'] = str(TD / 'state')
sa = SourceFileLoader('sa', AGENT).load_module()
SYS = TD / 'sys'
sa.SYSFS_ROOT = str(SYS)
sa.DEV_ROOT = '/dev/pts'

results = []

def check(cond, msg, detail=''):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}{'  (' + detail + ')' if detail and not cond else ''}")

def wait_for(pred, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()

procs = []

def pty_pair(tag):
    """Return (socat proc, daemon-side pts path, board-side fd)."""
    dev, board = TD / f'{tag}_dev', TD / f'{tag}_board'
    p = subprocess.Popen(['socat', f'pty,raw,echo=0,link={dev}',
                          f'pty,raw,echo=0,link={board}'], stderr=subprocess.DEVNULL)
    procs.append(p)
    if not wait_for(lambda: dev.exists() and board.exists(), 3):
        raise RuntimeError(f'socat pair {tag} did not appear')
    fd = os.open(os.path.realpath(board), os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)
    return p, os.path.realpath(dev), fd

def add_sysfs(pts, devpath, iface, serial=''):
    """Give pts node `pts` the sysfs identity of a USB serial interface."""
    name = os.path.basename(pts)
    usb = SYS / 'devices' / 'usb7' / devpath
    port = usb / f'{devpath}:{iface}' / f'ttyUSB{name}'
    port.mkdir(parents=True, exist_ok=True)
    (usb / 'idVendor').write_text('0403\n')
    (usb / 'idProduct').write_text('6011\n')
    if serial:
        (usb / 'serial').write_text(serial + '\n')
    (SYS / 'class' / 'tty').mkdir(parents=True, exist_ok=True)
    link = SYS / 'class' / 'tty' / name
    link.mkdir(exist_ok=True)
    dlink = link / 'device'
    if dlink.is_symlink():
        dlink.unlink()
    dlink.symlink_to(port)

def del_sysfs(pts):
    shutil.rmtree(SYS / 'class' / 'tty' / os.path.basename(pts), ignore_errors=True)

def drain(fd):
    out = b''
    while True:
        try:
            b = os.read(fd, 4096)
        except BlockingIOError:
            return out
        except OSError:
            return out
        if not b:
            return out
        out += b

def point(link, target):
    if link.is_symlink() or link.exists():
        link.unlink()
    if target:
        link.symlink_to(target)

def buf_has(d, s):
    return any(s in l for l in d.buf_lines) or s in d._partial

# ── Functional: kernel name reused by another adapter ──────────────────────
KNAME = TD / 'ttyUSBK'       # plays /dev/ttyUSB10
print('  daemon on a kernel name that comes back attached to another adapter')
pa, pts_a, fd_a = pty_pair('a')
add_sysfs(pts_a, '7-1.4', '1.2')
point(KNAME, pts_a)
d = sa.Daemon(str(KNAME), None, 115200, 500, 0)
scenario_err = []

def scenario():
    try:
        check(wait_for(lambda: d._fd is not None, 3), 'attaches to its adapter at start')
        os.write(fd_a, b'\r\nA-MARK-1\r\n')
        check(wait_for(lambda: buf_has(d, 'A-MARK-1'), 3), 'reads its own board')

        # Adapter A unplugged: pty and sysfs entry vanish, name dangles.
        pa.terminate(); pa.wait(); os.close(fd_a)
        del_sysfs(pts_a); point(KNAME, None)
        check(wait_for(lambda: d._fd is None, 3), 'lets go of the vanished node')
        check(wait_for(lambda: d.state == 'GONE', 4),
              'state GONE while its adapter is absent', f'state={d.state}')

        # Another adapter enumerates and the kernel reuses the name.
        pb, pts_b, fd_b = pty_pair('b')
        add_sysfs(pts_b, '7-1.9', '1.2')
        point(KNAME, pts_b)
        time.sleep(sa.DEVICE_ABSENT_POLL * 2 + 0.5)
        os.write(fd_b, b'\r\nB-SECRET\r\n')
        time.sleep(0.5)
        # pts numbers are reused, so compare the open fd, not the node name.
        check(d._fd is None, 'does not open the other adapter behind the same name',
              f'node={d._node}')
        check(not buf_has(d, 'B-SECRET'), "never reads the other board's output")
        check(drain(fd_b) == b'', 'never writes to the other board')
        check(d.state == 'ID-CHANGED', 'state ID-CHANGED while the name belongs to another adapter',
              f'state={d.state}')
        pb.terminate(); pb.wait(); os.close(fd_b); del_sysfs(pts_b)

        # Same adapter comes back (board reset, USB reset).
        pc, pts_c, fd_c = pty_pair('c')
        add_sysfs(pts_c, '7-1.4', '1.2')
        point(KNAME, pts_c)
        check(wait_for(lambda: d._fd is not None and d._node == pts_c,
                       sa.DEVICE_ABSENT_POLL * 3 + 1),
              'reattaches when the same adapter returns', f'node={d._node}')
        os.write(fd_c, b'\r\nA-MARK-2\r\n')
        check(wait_for(lambda: buf_has(d, 'A-MARK-2'), 3), 'reads its board after reattach')
        pc.terminate(); pc.wait(); os.close(fd_c)
    except Exception as e:      # report, never hang the daemon thread
        scenario_err.append(repr(e))
    finally:
        d._stop.set()

t = threading.Thread(target=scenario, daemon=True)
t.start()
watchdog = threading.Timer(60, d._stop.set); watchdog.start()
try:
    d.run()
finally:
    watchdog.cancel()
t.join(5)
check(not scenario_err, 'scenario ran to completion', '; '.join(scenario_err))

# ── Unit: serial-numbered adapter that moves to another node ──────────────
print('  serial-numbered adapter re-enumerated under another node name')
pm, pts_m, fd_m = pty_pair('m')
add_sysfs(pts_m, '7-1.2', '1.1', serial='46241800161')
d2 = sa.Daemon(pts_m, None, 115200, 500, 0)
ident = getattr(d2, '_ident', '')
check(bool(ident), 'identity captured at start', repr(ident))
pn, pts_n, fd_n = pty_pair('n')
add_sysfs(pts_n, '7-1.3', '1.1', serial='46241800161')      # moved to another port
del_sysfs(pts_m)
try:
    got = d2._resolve_node()
except Exception as e:
    got = repr(e)
check(got == pts_n, 'follows the serial to its new node', f'got {got}')
pm.terminate(); pn.terminate()

# ── Unit: start by a /dev/serial/by-path style link ───────────────────────
print('  start by a stable link')
byp = TD / 'pci-0000:c7:00.4-usb-0:1.4:1.2-port0'
point(byp, pts_n)
add_sysfs(pts_n, '7-1.4', '1.2')
d3 = sa.Daemon(str(byp), None, 115200, 500, 0)
check(getattr(d3, '_ident', '') == sa._tty_identity(pts_n) if hasattr(sa, '_tty_identity') else False,
      'link resolves to the identity of its target')

# ── Unit: history read from another adapter is not preloaded ─────────────
print('  restart on a name whose old history came from another adapter')
hdev = str(TD / 'ttyUSBH')
point(Path(hdev), pts_n)
hdir = sa.devdir(hdev)
(hdir / 'buf.log').write_text('OLD-BOARD-LINE\n')
(hdir / 'adapter.id').write_text('usb:0403:6011:path=7-9:if=1.2\n')
dh = sa.Daemon(hdev, None, 115200, 500, 0)
check(not any('OLD-BOARD-LINE' in l for l in dh.buf_lines),
      "another adapter's history is not preloaded")
dh2 = sa.Daemon(hdev, None, 115200, 500, 0)
check(any('OLD-BOARD-LINE' in l for l in dh2.buf_lines),
      "the same adapter's history is preloaded")

# ── Unit: real adapters, sysfs read only ───────────────────────────────────
real = sorted(Path('/dev').glob('ttyUSB*')) + sorted(Path('/dev').glob('ttyACM*'))
if real and hasattr(sa, '_tty_identity'):
    sa.SYSFS_ROOT = '/sys'
    ids = [sa._tty_identity(str(n)) for n in real]
    check(all(ids) and len(set(ids)) == len(ids),
          f'{len(real)} attached USB serial nodes have distinct identities',
          ', '.join(ids))

for p in procs:
    try: p.terminate()
    except OSError: pass
shutil.rmtree(TD, ignore_errors=True)
ok = all(results)
print('GREEN' if ok else f'RED: {results.count(False)} check(s) failed')
sys.exit(0 if ok else 1)
