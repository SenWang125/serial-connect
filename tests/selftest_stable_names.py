#!/usr/bin/env python3
"""Red/green selftest: a console is named by its adapter, and a client command
never succeeds against a console no daemon serves.

Covers: no daemon (state left behind by a dead one), a name that does not
exist, the wrong interface, a renumbered tty, the stable forms (SERIAL:ifNN,
/dev/serial/by-id link, LABEL:ifNN from serial-boards.conf) and the warning on
a bare ttyUSB number.

Fixture: a fake sysfs tree and /dev directory give regular files an adapter
identity, and a sleeping process named serial-agent-fake plays each live
daemon, so no port is opened. Exits 0 on GREEN, 1 on RED.
"""
import contextlib, io, json, os, shutil, subprocess, sys, tempfile
from importlib.machinery import SourceFileLoader
from pathlib import Path
from fake_daemon import spawn_fake

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))

TD = Path(tempfile.mkdtemp(prefix='sa-names-'))
BASE = TD / 'state'
os.environ['SERIAL_AGENT_BASE'] = str(BASE)
os.environ['BOARD_CFG'] = str(TD / 'boards.conf')
(TD / 'boards.conf').write_text('46241800161=AM62D-EVM\n')
sa = SourceFileLoader('sa', AGENT).load_module()
SYS, DEV = TD / 'sys', TD / 'dev'
sa.SYSFS_ROOT = str(SYS)
sa.DEV_ROOT = str(DEV)
DEV.mkdir()
BYID = DEV / 'serial' / 'by-id'
BYID.mkdir(parents=True)

SER = '46241800161'
results, procs = [], []


def check(cond, msg, detail=''):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}"
          f"{'  (' + detail + ')' if detail and not cond else ''}")


def plug(name, iface, serial=SER, devpath='7-1.2'):
    """Attach USB serial interface `iface` (e.g. '1.1') as tty `name`."""
    (DEV / name).write_text('')
    usb = SYS / 'devices' / 'usb7' / devpath
    port = usb / f'{devpath}:{iface}' / name
    port.mkdir(parents=True, exist_ok=True)
    (usb / 'idVendor').write_text('0403\n')
    (usb / 'idProduct').write_text('6011\n')
    (usb / 'serial').write_text(serial + '\n')
    link = SYS / 'class' / 'tty' / name
    link.mkdir(parents=True, exist_ok=True)
    if (link / 'device').is_symlink():
        (link / 'device').unlink()
    (link / 'device').symlink_to(port)
    by = BYID / f'usb-FTDI_USB__-__Serial_Converter_{serial}-if0{iface.split(".")[1]}-port0'
    if by.is_symlink():
        by.unlink()
    by.symlink_to(DEV / name)


def unplug_all():
    shutil.rmtree(SYS, ignore_errors=True)
    for p in DEV.iterdir():
        if p.is_file():
            p.unlink()
    for p in BYID.iterdir():
        p.unlink()


def ident(iface, serial=SER):
    return f'usb:0403:6011:serial={serial}:if={iface}'


def daemon_dir(key, ident_s, node, alive=True, state='QUIET', quiet_from='LOGIN',
               marker='MARK'):
    d = BASE / key
    d.mkdir(parents=True, exist_ok=True)
    if alive:
        p = spawn_fake()
        procs.append(p)
        pid = p.pid
    else:
        p = subprocess.Popen(['true']); p.wait(); pid = p.pid
    (d / 'daemon.pid').write_text(f'{pid}\n')
    (d / 'status.json').write_text(json.dumps({
        'state': state, 'quiet_from': quiet_from, 'pid': pid,
        'device': str(DEV / key), 'node': str(node), 'identity': ident_s,
        'last_output_ago': 100.0, 'last_prompt_ago': 100.0}))
    (d / 'adapter.id').write_text(ident_s + '\n')
    (d / 'stream.log').write_text(f'[10:00:00.000] {marker}-{key}\n')
    (d / 'buf.log').write_text(f'[10:00:00.000] {marker}-{key}\n')
    (d / 'events.log').write_text('[10:00:00.000] BOOTING → LOGIN\n')
    return d


def run(*argv, timeout=None):
    """main() in this process: (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    old = sys.argv
    sys.argv = ['serial-agent', *argv]
    rc = 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            sa.main()
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except Exception as e:                       # a crash is a failure, not a pass
        rc = 99
        err.write(f'EXCEPTION {type(e).__name__}: {e}')
    finally:
        sys.argv = old
    return rc, out.getvalue(), err.getvalue()


def reset():
    for p in procs:
        p.kill(); p.wait()
    procs.clear()
    shutil.rmtree(BASE, ignore_errors=True)
    unplug_all()


try:
    # ── 1. No daemon serves the name ─────────────────────────────────────────
    print('  no daemon: a dead daemon left status.json (QUIET<-LOGIN) and its stream')
    plug('ttyUSB10', '1.1')
    daemon_dir('ttyUSB10', ident('1.1'), DEV / 'ttyUSB10', alive=False)
    for cmd in (['read', str(DEV / 'ttyUSB10')],
                ['wait-state', str(DEV / 'ttyUSB10'), 'LOGIN', '--timeout', '1'],
                ['alive', str(DEV / 'ttyUSB10'), '--timeout', '1'],
                ['boot', str(DEV / 'ttyUSB10'), '--timeout', '1'],
                ['send', str(DEV / 'ttyUSB10'), 'true', '--no-login', '--timeout', '1'],
                ['watch', str(DEV / 'ttyUSB10'), '--until', 'x', '--timeout', '1']):
        rc, out, err = run(*cmd)
        check(rc != 0 and 'no daemon' in err.lower(),
              f'{cmd[0]}: exit non-zero naming the missing daemon',
              f'rc={rc} stdout={out.strip()[:80]!r} stderr={err.strip()[:120]!r}')
    reset()

    print('  a name that does not exist')
    for name in (str(BYID / 'usb-FTDI_USB__-__Serial_Converter_99999-if01-port0'),
                 f'{SER}:if07', 'NO-SUCH-BOARD:if01'):
        for cmd in ('read', 'boot', 'wait-state'):
            argv = [cmd, name] + (['LOGIN'] if cmd == 'wait-state' else []) + \
                   ([] if cmd == 'read' else ['--timeout', '1'])
            rc, out, err = run(*argv)
            check(rc != 0 and any(w in err.lower() for w in
                                  ('does not exist', 'not attached', 'no adapter', 'unknown')),
                  f'{cmd} {name.rsplit("/", 1)[-1]}: exit non-zero naming the missing device',
                  f'rc={rc} stderr={err.strip()[:140]!r}')

    # ── 2. Stable names ──────────────────────────────────────────────────────
    print('  stable names reach the daemon that serves the adapter')
    plug('ttyUSB8', '1.0'); plug('ttyUSB9', '1.1'); plug('ttyUSB10', '1.2')
    daemon_dir('ttyUSB9', ident('1.1'), DEV / 'ttyUSB9', marker='CONSOLE')
    for name in (f'{SER}:if01', str(BYID / f'usb-FTDI_USB__-__Serial_Converter_{SER}-if01-port0'),
                 'AM62D-EVM:if01', 'am62d-evm:if01'):
        rc, out, err = run('read', name, '--lines', '5')
        check(rc == 0 and 'CONSOLE-ttyUSB9' in out and 'warning' not in err.lower(),
              f'read {name.rsplit("/", 1)[-1]}: the if01 daemon, no warning',
              f'rc={rc} out={out.strip()[:80]!r} err={err.strip()[:120]!r}')
    rc, out, err = run('read', SER, '--lines', '5')
    check(rc == 0 and 'CONSOLE-ttyUSB9' in out,
          'bare adapter serial: the one interface with a daemon',
          f'rc={rc} err={err.strip()[:120]!r}')

    print('  the wrong interface')
    rc, out, err = run('read', f'{SER}:if02')
    check(rc != 0 and 'no daemon' in err.lower() and f'{SER}:if01' in err,
          'if02 has no daemon: non-zero, and the message names the served if01',
          f'rc={rc} err={err.strip()[:200]!r}')

    print('  bare ttyUSB number: still works, with a warning naming the stable form')
    rc, out, err = run('read', '9', '--lines', '5')
    check(rc == 0 and 'CONSOLE-ttyUSB9' in out, 'read 9 reads the ttyUSB9 daemon',
          f'rc={rc} err={err.strip()[:120]!r}')
    check('warning' in err.lower() and f'{SER}:if01' in err,
          'read 9 warns and names 46241800161:if01', f'err={err.strip()[:200]!r}')
    reset()

    # ── 3. Renumbered: the daemon started on ttyUSB10 follows if01 to ttyUSB9 ─
    print('  renumbered tty: the console moved from ttyUSB10 to ttyUSB9')
    plug('ttyUSB8', '1.0'); plug('ttyUSB9', '1.1'); plug('ttyUSB10', '1.2')
    daemon_dir('ttyUSB10', ident('1.1'), DEV / 'ttyUSB9', marker='FOLLOWED')
    rc, out, err = run('read', f'{SER}:if01', '--lines', '5')
    check(rc == 0 and 'FOLLOWED-ttyUSB10' in out,
          'SERIAL:if01 finds the daemon keyed ttyUSB10 that now reads ttyUSB9',
          f'rc={rc} err={err.strip()[:160]!r}')
    rc, out, err = run('read', str(BYID / f'usb-FTDI_USB__-__Serial_Converter_{SER}-if01-port0'))
    check(rc == 0 and 'FOLLOWED-ttyUSB10' in out, 'the by-id link finds it too',
          f'rc={rc} err={err.strip()[:160]!r}')
    reset()

    print('  renumbered tty, the incident: harness names 10, the console daemon runs on 9')
    plug('ttyUSB8', '1.0'); plug('ttyUSB9', '1.1'); plug('ttyUSB10', '1.2')
    daemon_dir('ttyUSB9', ident('1.1'), DEV / 'ttyUSB9', marker='CONSOLE')
    daemon_dir('ttyUSB10', ident('1.1'), DEV / 'ttyUSB10', alive=False, marker='STALE')
    for cmd in (['boot', '10', '--timeout', '1'], ['read', '10'],
                ['wait-state', '10', 'LOGIN', '--timeout', '1']):
        rc, out, err = run(*cmd)
        check(rc != 0 and 'no daemon' in err.lower() and f'{SER}:if01' in err,
              f'{cmd[0]} 10: non-zero, and names {SER}:if01 where the console daemon is',
              f'rc={rc} out={out.strip()[:60]!r} err={err.strip()[:200]!r}')
    rc, out, err = run('read', f'{SER}:if01', '--lines', '5')
    check(rc == 0 and 'CONSOLE-ttyUSB9' in out, 'the stable name reaches the live console',
          f'rc={rc} err={err.strip()[:160]!r}')
    reset()

    print('  two live daemons on one adapter')
    plug('ttyUSB9', '1.1')
    daemon_dir('ttyUSB9', ident('1.1'), DEV / 'ttyUSB9')
    daemon_dir('ttyUSB10', ident('1.1'), DEV / 'ttyUSB9')
    rc, out, err = run('read', f'{SER}:if01')
    check(rc != 0 and 'ttyUSB9' in err and 'ttyUSB10' in err,
          'refused, naming both daemons', f'rc={rc} err={err.strip()[:200]!r}')
    reset()

    print('  the by-id name that list prints')
    plug('ttyUSB9', '1.1')
    link = next(iter(BYID.iterdir()))
    ns = sa._resolve_device(link.name, 'start')
    check(ns == str(link), 'a by-id name without a daemon is that link', f'got {ns!r}')
    daemon_dir(link.name, ident('1.1'), link)
    for cmd in ('wake', 'alive', 'path'):
        try:
            ns = sa._resolve_device(link.name, cmd)
        except sa.DeviceError as e:
            ns = f'DeviceError: {e}'
        check(os.path.basename(ns) == link.name, f'{cmd} takes the by-id name of its daemon', f'got {ns[:160]!r}')
    link.unlink()
    ns = sa._resolve_device(link.name, 'wake')
    check(os.path.basename(ns) == link.name, 'also while the adapter is unplugged', f'got {ns!r}')
    reset()

    print('  start by stable name')
    plug('ttyUSB9', '1.1')
    ns = sa._resolve_device(f'{SER}:if01', 'start')
    check(ns == str(DEV / 'ttyUSB9'), 'start SERIAL:if01 opens the current node',
          f'got {ns!r}')
    daemon_dir('ttyUSB10', ident('1.1'), DEV / 'ttyUSB9')
    ns = sa._resolve_device(f'{SER}:if01', 'start')
    check(ns == str(DEV / 'ttyUSB10'),
          'start SERIAL:if01 while a daemon serves it under ttyUSB10: that daemon',
          f'got {ns!r}')
finally:
    for p in procs:
        p.kill(); p.wait()
    shutil.rmtree(TD, ignore_errors=True)

n_fail = results.count(False)
print(f'  {len(results) - n_fail}/{len(results)} passed')
sys.exit(1 if n_fail else 0)
