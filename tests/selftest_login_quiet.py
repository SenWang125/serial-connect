#!/usr/bin/env python3
"""Red/green selftest: login and send --login wake a console that went QUIET
without a prompt state, a plain send there is refused, and login returns as
soon as the board answers the user name.

A getty prompt followed by a kernel line leaves the daemon in BOOTING, and after
the silence timeout in QUIET with quiet_from BOOTING. login refused it ("need
LOGIN or PASSWORD") and send --login typed the command in as the user name.
Runs the real daemon on a socat pty pair, with a short silence timeout, against
a fake getty and shell. Exits 0 on GREEN, 1 on RED.
"""
import json, os, select, shutil, subprocess, sys, tempfile, threading, time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))

TD = Path(tempfile.mkdtemp(prefix='sa-loginquiet-'))
BASE = TD / 'state'
env = dict(os.environ, SERIAL_AGENT_BASE=str(BASE), SERIAL_DEAD_AFTER='0.5')
env.pop('SERIAL_NO_LOGIN', None)
LOGIN = b'\r\nam62dxx-evm login: '
PRINTK = b'\r\n[   12.345678] remoteproc remoteproc0: powering up 7e000000.c7x\r\n'
PROMPT = b'root@am62dxx-evm:~# '
# The fake board answers at once, so a login is bounded by the agent's own waits.
LOGIN_MAX_S = 4.0
results, procs = [], []


def check(cond, msg, detail=''):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}"
          f"{'  (' + detail + ')' if detail and not cond else ''}")


def wait_for(pred, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


class Board(threading.Thread):
    """A getty that echoes the user name, hides the password, then a shell."""
    def __init__(self, path):
        super().__init__(daemon=True)
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)
        self.mode = 'login'
        self.lines = []                 # (mode, line) as received
        self.stop = threading.Event()

    def at_login(self):
        self.mode = 'login'
        os.write(self.fd, LOGIN)
        time.sleep(0.1)
        os.write(self.fd, PRINTK)

    def run(self):
        line = bytearray()
        while not self.stop.is_set():
            if not select.select([self.fd], [], [], 0.1)[0]:
                continue
            try:
                data = os.read(self.fd, 4096)
            except OSError:
                continue
            out = bytearray()
            for b in data:
                if b not in (0x0d, 0x0a):
                    line.append(b)
                    if self.mode != 'password':
                        out.append(b)
                    continue
                text = line.decode(errors='replace')
                line.clear()
                self.lines.append((self.mode, text))
                if self.mode == 'login':
                    out += LOGIN if not text.strip() else b'\r\nPassword: '
                    if text.strip():
                        self.mode = 'password'
                elif self.mode == 'boot':
                    continue
                elif self.mode == 'password':
                    out += b'\r\nLast login: Sat Dec 13 10:00:00 UTC 2026\r\n' + PROMPT
                    self.mode = 'shell'
                else:
                    out += b'\r\n'
                    if text.startswith('echo '):
                        out += text[5:].encode() + b'\r\n'
                    out += PROMPT
            if out:
                os.write(self.fd, bytes(out))


def agent(*argv, timeout=40):
    return subprocess.run([AGENT, *argv], env=env, capture_output=True, text=True,
                          timeout=timeout)


try:
    dev, bpath = TD / 'lq_dev', TD / 'lq_board'
    sp = subprocess.Popen(['socat', f'pty,raw,echo=0,link={dev}', f'pty,raw,echo=0,link={bpath}'],
                          stderr=subprocess.DEVNULL)
    procs.append(sp)
    wait_for(lambda: dev.exists() and bpath.exists(), 3)
    board = Board(os.path.realpath(bpath))
    board.start()
    agent('start', str(dev), '--idle-timeout', '0', timeout=20)
    sf = BASE / dev.name / 'status.json'
    status = lambda: json.loads(sf.read_text()) if sf.exists() else {}
    # The console a QUIET state went silent at.
    live = lambda: (status().get('quiet_from') if status().get('state') == 'QUIET'
                    else status().get('state'))

    def quiet_without_prompt():
        s = status()
        return s.get('state') == 'QUIET' and s.get('quiet_from') not in ('LOGIN', 'PASSWORD', 'SHELL')

    def refuse_case(what):
        for cmd in ('echo hi', 'dmesg'):
            n0 = len(board.lines)
            r = agent('send', str(dev), cmd, '--timeout', '3')
            time.sleep(0.3)
            got = board.lines[n0:]
            check(r.returncode == 1 and 'console is at a login prompt, use --login' in r.stderr
                  and not got, f'plain send {cmd!r} at {what} is refused, nothing typed',
                  f'rc={r.returncode} err={r.stderr.strip()[-160:]!r} board={got}')

    def login_case(what):
        n0 = len(board.lines)
        t0 = time.time()
        r = agent('login', str(dev), '--user', 'root')
        took = time.time() - t0
        print(f'  login from {what} took {took:.1f}s')
        check(took < LOGIN_MAX_S, f'login from {what} returns within {LOGIN_MAX_S}s',
              f'took {took:.1f}s')
        got = board.lines[n0:]
        check(r.returncode == 0 and live() == 'SHELL',
              f'login from {what} reaches a shell',
              f'rc={r.returncode} err={r.stderr.strip()[-160:]!r} board={got}')
        check(got[:2] == [('login', ''), ('login', 'root')],
              f'login from {what} presses Enter before the user name', f'board={got}')

    # A daemon that has never seen a prompt calls this silence FROZEN.
    board.at_login()
    check(wait_for(lambda: status().get('state') == 'FROZEN', 8),
          'fresh daemon at login: then a kernel line reads FROZEN',
          f'status={ {k: status().get(k) for k in ("state", "quiet_from")} }')
    refuse_case('FROZEN')
    login_case('FROZEN')

    # Once a prompt has been seen, the same silence is QUIET.
    board.at_login()
    check(wait_for(quiet_without_prompt, 8), 'console at login: reads QUIET from a non-prompt state',
          f'status={ {k: status().get(k) for k in ("state", "quiet_from")} }')
    refuse_case('QUIET')
    login_case('QUIET')

    board.at_login()
    check(wait_for(quiet_without_prompt, 8), 'console back at login reads QUIET again',
          f'status={ {k: status().get(k) for k in ("state", "quiet_from")} }')
    n0 = len(board.lines)
    r = agent('send', str(dev), 'echo hi', '--login', '--json', '--timeout', '10')
    got = board.lines[n0:]
    out = json.loads(r.stdout).get('output', '') if r.stdout.strip().startswith('{') else ''
    check(('login', 'echo hi') not in got, 'send --login never types the command as a user name',
          f'board={got}')
    check(r.returncode == 0 and out.strip() == 'hi' and ('shell', 'echo hi') in got,
          'send --login from QUIET logs in and runs the command',
          f'rc={r.returncode} output={out!r} err={r.stderr.strip()[-160:]!r} board={got}')

    # A getty prompt, a kernel line, then a non-kernel banner still printing when
    # login starts: BOOTING, then QUIET from BOOTING once it stops. login waited
    # for LOGIN until its timeout and gave up ("need LOGIN or PASSWORD").
    BANNER_S = 1.6
    def banner():
        board.mode = 'login'
        os.write(board.fd, LOGIN); time.sleep(0.05); os.write(board.fd, PRINTK)
        for i in range(8):
            time.sleep(BANNER_S / 8)
            os.write(board.fd, b'NOTICE: banner line %d\r\n' % i)
    bt = threading.Thread(target=banner, daemon=True)
    bt.start()
    check(wait_for(lambda: status().get('state') == 'BOOTING', 3),
          'a banner after the login prompt reads BOOTING', f'status={status()}')
    s0 = status().get('state')
    n0 = len(board.lines)
    t0 = time.time()
    r = agent('login', str(dev), '--user', 'root', '--timeout', '8')
    took = time.time() - t0
    bt.join()
    got = board.lines[n0:]
    print(f'  login started at {s0} during a banner took {took:.1f}s')
    check(s0 == 'BOOTING', 'login starts while the banner still prints (BOOTING)', f'state={s0}')
    check(r.returncode == 0 and live() == 'SHELL',
          'login started during a banner after the login prompt reaches a shell',
          f'rc={r.returncode} err={r.stderr.strip()[-200:]!r} board={got}')
    check(took < BANNER_S + LOGIN_MAX_S, f'it returns within {BANNER_S + LOGIN_MAX_S:.1f}s',
          f'took {took:.1f}s')

    # A boot that goes silent before getty starts: Enter is ignored, login keeps
    # waiting and logs in when the prompt comes.
    board.mode = 'boot'
    os.write(board.fd, PRINTK)
    check(wait_for(lambda: status().get('state') == 'BOOTING', 3), 'kernel lines read BOOTING', f'status={status()}')
    GETTY_S = 2.0
    def getty_late():
        time.sleep(GETTY_S)
        board.mode = 'login'
        os.write(board.fd, LOGIN)
    gt = threading.Thread(target=getty_late, daemon=True)
    gt.start()
    t0 = time.time()
    r = agent('login', str(dev), '--user', 'root', '--timeout', '10')
    took = time.time() - t0
    gt.join()
    print(f'  login through a silent boot took {took:.1f}s')
    check(r.returncode == 0 and live() == 'SHELL', 'login through a silent pause before getty reaches a shell',
          f'rc={r.returncode} err={r.stderr.strip()[-200:]!r}')
    check(took < GETTY_S + LOGIN_MAX_S, f'it returns within {GETTY_S + LOGIN_MAX_S:.1f}s', f'took {took:.1f}s')

    # A plain login prompt: the user name's echo follows "login: ", not a shell
    # prompt, so send must not wait for a shell-style echo there.
    board.mode = 'login'
    os.write(board.fd, LOGIN)
    check(wait_for(lambda: 'LOGIN' in (status().get('state'), status().get('quiet_from')), 5),
          'console reads LOGIN', f'status={status()}')
    t0 = time.time()
    r = agent('login', str(dev), '--user', 'root')
    took = time.time() - t0
    print(f'  login at a plain login prompt took {took:.1f}s')
    check(took < LOGIN_MAX_S, f'login at a plain login prompt returns within {LOGIN_MAX_S}s',
          f'took {took:.1f}s')
    check(r.returncode == 0 and 'did not echo' not in r.stderr,
          'login at a plain login prompt sends the user name without an echo failure',
          f'rc={r.returncode} err={r.stderr.strip()[-200:]!r}')

    agent('stop', str(dev), timeout=20)
    board.stop.set()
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
