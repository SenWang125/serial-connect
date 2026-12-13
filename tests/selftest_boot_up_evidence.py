#!/usr/bin/env python3
"""Red/green selftest: boot reports "up" only on a prompt after the boot's last banner.

A boot capture returned outcome "up" with state BOOTING and prompt "SHELL" while
systemd was still starting (2026-12-13, AM62D). The daemon had read a "##" chunk
of U-Boot's "## Flattened Device Tree blob" line as a shell prompt, recorded a
SHELL event after the banner, and _boot_wait counted that event as the prompt.

Replays a boot through a fake daemon (a sleeping process named
serial-agent-fake whose state files the test writes). The built-in excerpt is
cut from that capture. Pass a capture file as the first argument to replay a
whole one instead. Exits 0 on GREEN, 1 on RED.
"""
import contextlib, io, json, os, re, shutil, subprocess, sys, tempfile, threading, time
from importlib.machinery import SourceFileLoader
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))

TD = Path(tempfile.mkdtemp(prefix='sa-bootup-'))
BASE = TD / 'state'
os.environ['SERIAL_AGENT_BASE'] = str(BASE)
sa = SourceFileLoader('sa', AGENT).load_module()

EXCERPT = r'''
Broadcast message from root@am62dxx-evm (Sun 2026-03-15 08:40:44 UTC):
The system will reboot now!
[  OK  ] Removed slice Slice /system/modprobe.
[   75.120000] reboot: Restarting system
U-Boot SPL 2026.01-ti-g17e4757f5926 (Nov 19 2026 - 15:52:10 +0000)
SYSFW ABI: 4.0 (firmware rev 0x000b '11.1.8--v11.01.08 (Fancy Rat)')
Trying to boot from MMC2
U-Boot SPL 2026.01-ti-g17e4757f5926 (Nov 19 2026 - 15:52:10 +0000)
Trying to boot from MMC2
U-Boot 2026.01-ti-g17e4757f5926 (Nov 19 2026 - 15:52:10 +0000)
Hit any key to stop autoboot:  0
22419968 bytes read in 931 ms (23 MiB/s)
Working FDT set to 88000000
## Flattened Device Tree blob at 88000000
   Booting using the fdt blob at 0x88000000
Starting kernel ...
[    0.000000] Booting Linux on physical CPU 0x0000000000 [0x410fd034]
[    0.000000] Linux version 6.18.38-sof (builder@host) (aarch64-linux-gnu-gcc (GCC) 16.2.0)
[    0.000000] Machine model: Texas Instruments AM62D2 EVM
[    2.100000] Run /sbin/init as init process
[  OK  ] Reached target Preparation for Local File Systems.
         Starting User Database Manager...
[  OK  ] Started User Database Manager.
'''.strip('\n').splitlines()

results, procs = [], []


def check(cond, msg, detail=''):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}"
          f"{'  (' + detail + ')' if detail and not cond else ''}")


def hms(t=None):
    t = time.time() if t is None else t
    return time.strftime('%H:%M:%S', time.localtime(t)) + f'.{int((t % 1) * 1000):03d}'


class Fake:
    """State directory of a live fake daemon; the test plays the daemon's writes."""
    n = 0

    def __init__(self):
        Fake.n += 1
        name = f'fake{Fake.n}'
        self.dev = str(TD / name)
        Path(self.dev).write_text('')
        self.d = BASE / name
        self.d.mkdir(parents=True)
        p = subprocess.Popen(['bash', '-c', 'exec -a serial-agent-fake sleep 600'])
        procs.append(p)
        self.pid = p.pid
        (self.d / 'daemon.pid').write_text(f'{p.pid}\n')
        (self.d / 'events.log').write_text(f'[{hms(time.time() - 60)}] BOOTING → SHELL  root@am62dxx-evm:~#\n')
        self.status('SHELL', tail='root@am62dxx-evm:~# ')
        self.lines('root@am62dxx-evm:~# reboot')

    def status(self, state, quiet_from=None, tail=''):
        s = {'state': state, 'quiet_from': quiet_from, 'pid': self.pid, 'device': self.dev,
             'node': self.dev, 'identity': '', 'last_output_ago': 0.0, 'tail': tail}
        (self.d / 'status.json').write_text(json.dumps(s))

    def lines(self, *ls):
        with open(self.d / 'stream.log', 'a') as f:
            for l in ls:
                f.write(f'[{hms()}] {l}\n')

    def event(self, a, b, detail=''):
        with open(self.d / 'events.log', 'a') as f:
            f.write(f'[{hms()}] {a} → {b}{"  " + detail if detail else ""}\n')

    def replay(self, lines):
        """The boot as the daemon records it, including its SHELL event on the "##" chunk."""
        self.event('SHELL', 'BOOTING')
        self.status('BOOTING')
        for l in lines:
            body = re.sub(r'^\[\d\d:\d\d:\d\d\.\d+\] ', '', l)
            if body.startswith('## '):
                self.event('BOOTING', 'SHELL', '##')
                self.status('SHELL', tail='##')
                time.sleep(0.05)
            self.lines(body)
            if body.startswith('## '):
                self.event('SHELL', 'BOOTING')
                self.status('BOOTING')


def boot_wait(f, mark, timeout=1.5):
    return sa._boot_wait(f.dev, mark, timeout)


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    old = sys.argv
    sys.argv = ['serial-agent', *argv]
    rc = 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            sa.main()
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    finally:
        sys.argv = old
    return rc, out.getvalue(), err.getvalue()


try:
    boot = EXCERPT
    if len(sys.argv) > 1:
        boot = Path(sys.argv[1]).read_text(errors='replace').splitlines()
        print(f'  replaying {sys.argv[1]} ({len(boot)} lines)')

    # The reported case, through the CLI: still booting, so not up.
    f = Fake()
    rc, tok, _ = run('boot', f.dev, '--arm')
    f.replay(boot)
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--timeout', '1.5', '--json',
                       '--capture-file', str(TD / 'cli.log'))
    try:
        j = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        j = {}
    check(j.get('outcome') != 'up' and rc != 0,
          'a boot still in systemd with no prompt is not up',
          f'rc={rc} outcome={j.get("outcome")} state={j.get("state")} prompt={j.get("prompt")}')

    # Positive control: the same boot reaching a login prompt is up.
    f = Fake()
    mark = sa._stream_mark(f.dev)
    f.replay(boot)
    f.lines('', 'Arago 2026.04 am62dxx-evm ttyS2', '')
    f.event('BOOTING', 'LOGIN')
    f.status('LOGIN', tail='am62dxx-evm login: ')
    outcome, _, info = boot_wait(f, mark)
    check(outcome == 'up', 'the same boot at a login prompt is up', f'{outcome} {info}')

    # A shell prompt reached by autologin is up.
    f = Fake()
    mark = sa._stream_mark(f.dev)
    f.replay(boot)
    f.event('BOOTING', 'SHELL', 'root@am62dxx-evm:~#')
    f.status('SHELL', tail='root@am62dxx-evm:~# ')
    outcome, _, info = boot_wait(f, mark)
    check(outcome == 'up', 'the same boot at a shell prompt is up', f'{outcome} {info}')

    # A prompt before a later banner belongs to the earlier boot.
    f = Fake()
    mark = sa._stream_mark(f.dev)
    f.replay(boot[:12])
    f.lines('am62dxx-evm login: ')
    f.event('BOOTING', 'LOGIN')
    f.event('LOGIN', 'BOOTING')
    f.replay(boot)
    outcome, _, info = boot_wait(f, mark)
    check(outcome != 'up', 'a prompt before the last banner does not count', f'{outcome} {info}')

    # A login prompt with kernel lines after it is still a login prompt.
    f = Fake()
    mark = sa._stream_mark(f.dev)
    f.replay(boot)
    f.lines('am62dxx-evm login: [   12.345678] remoteproc remoteproc0: powering up',
            '[   13.000000] remoteproc remoteproc0: remote processor is now up')
    outcome, _, info = boot_wait(f, mark)
    check(outcome == 'up', 'a login prompt behind printks is up', f'{outcome} {info}')
finally:
    for p in procs:
        p.kill(); p.wait()
    shutil.rmtree(TD, ignore_errors=True)

n_fail = results.count(False)
print(f'  {len(results) - n_fail}/{len(results)} passed')
sys.exit(1 if n_fail else 0)
