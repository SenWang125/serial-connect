#!/usr/bin/env python3
"""Red/green selftest: the daemon takes only an unterminated tail of prompt shape
as a prompt.

On AM62D (2026-12-13) a read boundary cut U-Boot's "## Flattened Device Tree
blob" line after "##", the daemon recorded BOOTING -> SHELL with prompt "##", and
a boot capture reported "up" while systemd was still starting. Replays a boot
through the real daemon on a socat pty, cutting each "## " line after "##" and
after "## " as that read did, and checks events.log. The built-in excerpt is cut
from that capture. Pass a capture file as the first argument to replay a whole
one. Exits 0 on GREEN, 1 on RED.
"""
import json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))

TD = Path(tempfile.mkdtemp(prefix='sa-prompttail-'))
BASE = TD / 'state'
env = dict(os.environ, SERIAL_AGENT_BASE=str(BASE))
results, procs = [], []

EXCERPT = r'''
U-Boot SPL 2026.01-ti-g17e4757f5926 (Nov 19 2026 - 15:52:10 +0000)
Trying to boot from MMC2
U-Boot 2026.01-ti-g17e4757f5926 (Nov 19 2026 - 15:52:10 +0000)
Hit any key to stop autoboot:  0
22419968 bytes read in 931 ms (23 MiB/s)
Working FDT set to 88000000
## Flattened Device Tree blob at 88000000
   Booting using the fdt blob at 0x88000000
## Loading kernel from FIT Image at 90000000 ...
Starting kernel ...
[    0.000000] Booting Linux on physical CPU 0x0000000000 [0x410fd034]
[    2.100000] Run /sbin/init as init process
[  OK  ] Started User Database Manager.
'''.strip('\n').splitlines()


def check(cond, msg, detail=''):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}"
          f"{'  (' + detail + ')' if detail and not cond else ''}")


def put(fd, data):
    """Write all of `data` to the non-blocking board end."""
    while data:
        try:
            data = data[os.write(fd, data):]
        except BlockingIOError:
            time.sleep(0.01)


def wait_for(pred, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


try:
    boot = EXCERPT
    if len(sys.argv) > 1:
        boot = [re.sub(r'^\[\d\d:\d\d:\d\d\.\d+\] ', '', l)
                for l in Path(sys.argv[1]).read_text(errors='replace').splitlines()]
        print(f'  replaying {sys.argv[1]} ({len(boot)} lines)')

    dev, board = TD / 'pt_dev', TD / 'pt_board'
    sp = subprocess.Popen(['socat', f'pty,raw,echo=0,link={dev}', f'pty,raw,echo=0,link={board}'],
                          stderr=subprocess.DEVNULL)
    procs.append(sp)
    wait_for(lambda: dev.exists() and board.exists(), 3)
    bfd = os.open(os.path.realpath(board), os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)
    subprocess.run([AGENT, 'start', str(dev), '--idle-timeout', '0'], env=env,
                   capture_output=True, text=True, timeout=20)
    d = BASE / dev.name
    status = lambda: json.loads((d / 'status.json').read_text()) if (d / 'status.json').exists() else {}
    events = lambda: (d / 'events.log').read_text() if (d / 'events.log').exists() else ''

    os.write(bfd, b'\r\nroot@am62dxx-evm:~# ')
    check(wait_for(lambda: status().get('state') == 'SHELL', 5), 'a user@host prompt reads SHELL',
          f'status={status().get("state")}')
    # The console reads BOOTING before U-Boot starts, as on the board (QUIET -> BOOTING).
    put(bfd, b'reboot\r\n[   75.120000] reboot: Restarting system\r\n')
    check(wait_for(lambda: status().get('state') == 'BOOTING', 3), 'the reboot reads BOOTING',
          f'state={status().get("state")}')
    ev0 = len(events())

    cuts = 0
    for l in boot:
        raw = l.encode(errors='replace')
        if raw.startswith(b'## '):
            for part in (raw[:2], raw[2:3], raw[3:] + b'\r\n'):   # "##", " ", rest
                put(bfd, part)
                time.sleep(0.15)                                  # one read each
            cuts += 1
        else:
            put(bfd, raw + b'\r\n')
    time.sleep(0.5)
    new = events()[ev0:]
    shell_ev = [e for e in new.splitlines() if '→ SHELL' in e]
    check(cuts > 0, f'the replay cut {cuts} "## " line(s) at the read boundary')
    check(not shell_ev, 'no SHELL event during the boot', f'events={shell_ev}')
    check(status().get('state') != 'SHELL', 'the boot does not end at SHELL',
          f'state={status().get("state")} prompt={status().get("prompt_text")!r}')

    # Terminated lines that end like a prompt are output, not a prompt.
    seq0 = status().get('prompt_seq')
    os.write(bfd, b'progress ##########\r\nquote <a@b.c>\r\n')
    time.sleep(0.4)
    check(status().get('prompt_seq') == seq0, 'terminated lines ending in # or > are not prompts',
          f'prompt_seq {seq0} -> {status().get("prompt_seq")}')

    # Prompt shapes still read as prompts.
    for prompt, want in ((b'\r\nam62dxx-evm login: ', 'LOGIN'), (b'\r\nPassword: ', 'PASSWORD'),
                         (b'\r\nroot@am62dxx-evm:~# ', 'SHELL'), (b'\r\n# ', 'SHELL'),
                         (b'\r\nsh-5.2$ ', 'SHELL'), (b'\r\n=> ', 'UBOOT')):
        os.write(bfd, b'\r\nsome output\r\n')
        time.sleep(0.2)
        os.write(bfd, prompt)
        check(wait_for(lambda: status().get('state') == want, 3),
              f'{prompt.strip().decode()!r} reads {want}', f'state={status().get("state")}')

    subprocess.run([AGENT, 'stop', str(dev)], env=env, capture_output=True, timeout=20)
    os.close(bfd)
finally:
    for pf in BASE.glob('*/daemon.pid'):
        try:
            pid = int(pf.read_text())
            if b'serial-agent start' in Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' '):
                os.kill(pid, 9)
        except (OSError, ValueError):
            pass
    for p in procs:
        p.kill(); p.wait()
    shutil.rmtree(TD, ignore_errors=True)

n_fail = results.count(False)
print(f'  {len(results) - n_fail}/{len(results)} passed')
sys.exit(1 if n_fail else 0)
