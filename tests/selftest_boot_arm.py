#!/usr/bin/env python3
"""Red/green selftest: a boot capture holds the boot that followed the mark, or
exits non-zero.

Covers: boot armed while the console already reads LOGIN, arm then read
(--arm / --since), stream.log rotation between arm and read (one and two
rotations, and the marked segment rotated out), a timeout with no boot banner,
an empty capture, a banner with no prompt, a hang (FROZEN), --until, a bad
token, and reboot --capture's slice across a rotation.

Two daemon kinds: a fake daemon (a sleeping process named serial-agent-fake
whose state files the test writes) for exact control of rotation and events,
and the real daemon on a socat pty pair end to end. Exits 0 on GREEN, 1 on RED.
"""
import contextlib, io, json, os, re, shutil, subprocess, sys, tempfile, threading, time
from importlib.machinery import SourceFileLoader
from pathlib import Path
from fake_daemon import spawn_fake

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))

TD = Path(tempfile.mkdtemp(prefix='sa-bootarm-'))
BASE = TD / 'state'
os.environ['SERIAL_AGENT_BASE'] = str(BASE)
sa = SourceFileLoader('sa', AGENT).load_module()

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


def hms(t=None):
    return time.strftime('%H:%M:%S', time.localtime(t)) + f'.{int(((t or time.time()) % 1) * 1000):03d}'


class Fake:
    """State directory of a live fake daemon; the test plays the daemon's writes."""

    def __init__(self, name, state='QUIET', quiet_from='LOGIN', tail=None):
        self.dev = str(TD / name)
        Path(self.dev).write_text('')
        self.d = BASE / name
        self.d.mkdir(parents=True)
        p = spawn_fake()
        procs.append(p)
        self.pid = p.pid
        (self.d / 'daemon.pid').write_text(f'{p.pid}\n')
        self.status(state, quiet_from, tail)
        self.lines('OLD-BOOT U-Boot SPL 2025.01', 'OLD-BOOT Linux version 6.1',
                   'Arago am62dxx-evm ttyS2')
        (self.d / 'events.log').write_text(f'[{hms(time.time() - 60)}] BOOTING → LOGIN\n')

    def status(self, state, quiet_from=None, tail=None):
        s = {'state': state, 'quiet_from': quiet_from, 'pid': self.pid,
             'device': self.dev, 'node': self.dev, 'identity': '',
             'last_output_ago': 0.0}
        if tail is not None:
            s['tail'] = tail
        (self.d / 'status.json').write_text(json.dumps(s))

    def lines(self, *ls):
        with open(self.d / 'stream.log', 'a') as f:
            for l in ls:
                f.write(f'[{hms()}] {l}\n')

    def event(self, a, b):
        with open(self.d / 'events.log', 'a') as f:
            f.write(f'[{hms()}] {a} → {b}\n')

    def rotate(self):
        segs = sorted(self.d.glob('stream.log.*'), key=lambda p: -int(p.name.rsplit('.', 1)[1]))
        for s in segs:
            s.rename(self.d / f'stream.log.{int(s.name.rsplit(".", 1)[1]) + 1}')
        (self.d / 'stream.log').rename(self.d / 'stream.log.1')

    def boot(self, prompt_by='event'):
        """A full boot: U-Boot, kernel, then a login prompt (no newline, as a real getty)."""
        self.lines('U-Boot SPL 2025.01-NEW (Dec 13 2026)', 'Trying to boot from MMC2',
                   'U-Boot 2025.01-NEW', 'Starting kernel ...')
        self.status('LOGIN')                 # a real daemon keeps LOGIN through U-Boot
        time.sleep(0.3)
        self.lines('[    0.000000] Booting Linux on physical CPU 0x0000000000 [0x410fd034]',
                   '[    0.000000] Linux version 6.18.63-NEW', '[    2.100000] Run /sbin/init')
        self.event('LOGIN', 'BOOTING')
        self.status('BOOTING')
        self.lines('Arago 2026.04 am62dxx-evm ttyS2')
        # A real daemon publishes the state and the unterminated prompt together.
        if prompt_by == 'event':
            self.event('BOOTING', 'LOGIN')
            self.status('LOGIN', tail='am62dxx-evm login: ')
        elif prompt_by == 'tail':
            self.status('LOGIN', tail='am62dxx-evm login: ')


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
    except Exception as e:
        rc = 99
        err.write(f'EXCEPTION {type(e).__name__}: {e}')
    finally:
        sys.argv = old
    return rc, out.getvalue(), err.getvalue()


def arm(f):
    """boot --arm on `f`; a missing token fails the run with the reason."""
    rc, tok, err = run('boot', f.dev, '--arm')
    tok = tok.strip()
    check(rc == 0 and re.fullmatch(r'\d+:\d+', tok), f'boot --arm on {Path(f.dev).name} prints a token',
          f'rc={rc} out={tok!r} err={err.strip()[:200]!r}')
    return tok


def later(delay, fn):
    t = threading.Timer(delay, fn)
    t.start()
    return t


def capfile(tag):
    return str(TD / f'{tag}.boot.log')


def captured(tag):
    try:
        return Path(capfile(tag)).read_text()
    except OSError:
        return ''


n = 0


def fresh(**kw):
    global n
    n += 1
    return Fake(f'fake{n}', **kw)


try:
    # ── Already at LOGIN when boot is called ─────────────────────────────────
    for how, st0 in (('event', 'LOGIN'), ('tail', 'LOGIN'), ('event', 'QUIET')):
        print(f'  boot called while the console reads {st0}, reset follows (prompt by {how})')
        f = fresh(state=st0, quiet_from='LOGIN' if st0 == 'QUIET' else None)
        t = later(0.8, lambda: f.boot(how))
        t0 = time.time()
        rc, out, err = run('boot', f.dev, '--timeout', '6', '--json',
                           '--capture-file', capfile(f'login-{how}-{st0}'))
        took = time.time() - t0
        t.join()
        cap = captured(f'login-{how}-{st0}')
        check(took >= 0.7, 'waited for the boot instead of returning at once',
              f'returned after {took:.2f}s rc={rc}')
        check(rc == 0 and 'U-Boot SPL 2025.01-NEW' in cap and 'Linux version 6.18.63-NEW' in cap,
              'exit 0 with the new boot captured', f'rc={rc} err={err.strip()[:160]!r}')
        check('OLD-BOOT' not in cap, 'nothing from before the call')

    # ── Arm, then read ───────────────────────────────────────────────────────
    print('  arm before the reset, read after it')
    f = fresh()
    tok = arm(f)
    f.lines('pre-reset shell noise')
    f.boot('event')
    time.sleep(0.2)
    rc, out, err = run('boot', f.dev, '--since', tok, '--timeout', '3', '--json',
                       '--capture-file', capfile('arm'))
    cap = captured('arm')
    check(rc == 0 and 'U-Boot SPL 2025.01-NEW' in cap, 'boot --since returns the boot',
          f'rc={rc} err={err.strip()[:160]!r}')
    check('OLD-BOOT' not in cap and 'pre-reset shell noise' in cap,
          'the slice starts exactly at the mark')
    try:
        j = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        j = {}
    check(j.get('outcome') == 'up', 'JSON outcome up', f'json={out.strip()[:160]!r}')

    print('  arm, then --since waits for a boot that has not happened yet')
    f = fresh()
    tok = arm(f)
    t = later(0.6, lambda: f.boot('event'))
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--timeout', '5',
                       '--capture-file', capfile('arm-wait'))
    t.join()
    check(rc == 0 and 'Linux version 6.18.63-NEW' in captured('arm-wait'),
          'returns once the boot reaches its prompt', f'rc={rc} err={err.strip()[:160]!r}')

    # ── Rotation between arm and read ────────────────────────────────────────
    print('  stream.log rotates between arm and read')
    f = fresh()
    tok = arm(f)
    f.lines('U-Boot SPL 2025.01-NEW (Dec 13 2026)', 'ROT-PART-1')
    f.rotate()
    f.lines('ROT-PART-2', '[    0.000000] Linux version 6.18.63-NEW')
    f.event('LOGIN', 'BOOTING'); f.event('BOOTING', 'LOGIN')
    f.status('LOGIN', tail='am62dxx-evm login: ')
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--timeout', '3',
                       '--capture-file', capfile('rot1'))
    cap = captured('rot1')
    check(rc == 0 and 'ROT-PART-1' in cap and 'ROT-PART-2' in cap,
          'one rotation: both segments in the capture', f'rc={rc} err={err.strip()[:160]!r}')
    check('OLD-BOOT' not in cap, 'one rotation: nothing from before the mark',
          f'cap starts {cap[:80]!r}')

    f = fresh()
    tok = arm(f)
    f.lines('U-Boot SPL 2025.01-NEW (Dec 13 2026)', 'ROT-A')
    f.rotate(); f.lines('ROT-B'); f.rotate()
    f.lines('[    0.000000] Linux version 6.18.63-NEW', 'ROT-C')
    f.event('LOGIN', 'BOOTING'); f.event('BOOTING', 'LOGIN')
    f.status('LOGIN', tail='am62dxx-evm login: ')
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--timeout', '3',
                       '--capture-file', capfile('rot2'))
    cap = captured('rot2')
    check(rc == 0 and all(m in cap for m in ('ROT-A', 'ROT-B', 'ROT-C')) and 'OLD-BOOT' not in cap,
          'two rotations: all three segments in order, nothing older',
          f'rc={rc} err={err.strip()[:160]!r}')
    check(cap.find('ROT-A') < cap.find('ROT-B') < cap.find('ROT-C'), 'two rotations: in order')

    f = fresh()
    tok = arm(f)
    f.lines('U-Boot SPL 2025.01-NEW (Dec 13 2026)')
    f.rotate()
    (f.d / 'stream.log.1').unlink()            # the marked segment aged out
    f.lines('[    0.000000] Linux version 6.18.63-NEW')
    f.event('BOOTING', 'LOGIN')
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--timeout', '2')
    check(rc != 0 and 'rotat' in (out + err).lower(),
          'marked segment rotated out: non-zero, says so', f'rc={rc} out={out.strip()[:160]!r} err={err.strip()[:160]!r}')

    # ── Captures that must not pass ──────────────────────────────────────────
    print('  no boot banner before the timeout')
    f = fresh(state='QUIET', quiet_from='LOGIN')
    tok = arm(f)
    f.lines('some shell output', 'more output')
    f.event('QUIET', 'LOGIN')
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--timeout', '1.5', '--json')
    try:
        j = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        j = {}
    check(rc != 0 and j.get('outcome') == 'nothing',
          'output but no banner: non-zero, outcome nothing', f'rc={rc} out={out.strip()[:200]!r}')

    f = fresh(state='QUIET', quiet_from='LOGIN')
    t0 = time.time()
    rc, out, err = run('boot', f.dev, '--timeout', '1.5', '--json')
    check(rc != 0 and time.time() - t0 >= 1.3,
          'plain boot at LOGIN with no reset: waits the timeout, then non-zero',
          f'rc={rc} after {time.time() - t0:.2f}s')

    print('  banner, then no prompt')
    f = fresh()
    tok = arm(f)
    f.lines('U-Boot SPL 2025.01-NEW (Dec 13 2026)', 'Starting kernel ...')
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--timeout', '1.5', '--json')
    try:
        j = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        j = {}
    check(rc != 0 and j.get('outcome') == 'timeout', 'non-zero, outcome timeout',
          f'rc={rc} out={out.strip()[:200]!r}')

    print('  banner, then the board hangs (FROZEN)')
    f = fresh()
    tok = arm(f)
    f.lines('U-Boot SPL 2025.01-NEW (Dec 13 2026)', '[    1.000000] Linux version 6.18.63-NEW')
    f.event('LOGIN', 'BOOTING'); f.event('BOOTING', 'FROZEN')
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--timeout', '3', '--json')
    try:
        j = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        j = {}
    check(rc != 0 and j.get('outcome') == 'frozen', 'non-zero, outcome frozen',
          f'rc={rc} out={out.strip()[:200]!r}')

    print('  --until a line after the banner')
    f = fresh()
    tok = arm(f)
    f.lines('U-Boot SPL 2025.01-NEW (Dec 13 2026)', '[    1.000000] Linux version 6.18.63-NEW',
            'Arago 2026.04 am62dxx-evm ttyS2')
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--until', r'ttyS\d+\s*$',
                       '--timeout', '3')
    check(rc == 0, '--until matched: exit 0', f'rc={rc} err={err.strip()[:160]!r}')
    f = fresh()
    tok = arm(f)
    f.lines('Arago 2026.04 am62dxx-evm ttyS2')          # before any banner
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--until', r'ttyS\d+\s*$',
                       '--timeout', '1.5')
    check(rc != 0, '--until before any banner does not count', f'rc={rc}')
    f = fresh()
    tok = arm(f)
    f.boot('tail')
    rc, out, err = run('boot', f.dev, '--since', tok.strip(), '--until', 'login:', '--timeout', '3')
    check(rc == 0, "--until 'login:' matches the prompt the daemon holds unterminated",
          f'rc={rc} err={err.strip()[:160]!r}')

    print('  bad token and bad flag combinations')
    f = fresh()
    for argv in (['--since', 'garbage'], ['--since', '12'], ['--arm', '--since', '1:2']):
        rc, out, err = run('boot', f.dev, *argv, '--timeout', '1')
        check(rc == 2, f'boot {" ".join(argv)}: exit 2', f'rc={rc} err={err.strip()[:120]!r}')

    # ── reboot --capture's slice uses the same mark ─────────────────────────
    print('  reboot --capture slice across a rotation')
    f = fresh()
    mark = sa._stream_mark(f.dev)
    f.lines('U-Boot SPL 2025.01-NEW (Dec 13 2026)', 'RB-1')
    f.rotate()
    f.lines('RB-2')
    f.status('LOGIN')
    res = None
    o = io.StringIO()
    with contextlib.redirect_stdout(o):
        res = sa._boot_capture(f.dev, mark, timeout=1, capture_file=capfile('rb'),
                               as_json=True, do_wait=False)
    cap = captured('rb')
    check('RB-1' in cap and 'RB-2' in cap and 'OLD-BOOT' not in cap,
          'slice from the mark across one rotation, nothing older', f'cap={cap[:120]!r}')

    # ── End to end on the real daemon ───────────────────────────────────────
    print('  real daemon on a pty: at a login prompt, arm, reset, read')
    dev, board = TD / 'e2e_dev', TD / 'e2e_board'
    sp = subprocess.Popen(['socat', f'pty,raw,echo=0,link={dev}', f'pty,raw,echo=0,link={board}'],
                          stderr=subprocess.DEVNULL)
    procs.append(sp)
    wait_for(lambda: dev.exists() and board.exists(), 3)
    bfd = os.open(os.path.realpath(board), os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)
    env = dict(os.environ)
    r = subprocess.run([AGENT, 'start', str(dev), '--idle-timeout', '0'], env=env,
                       capture_output=True, text=True, timeout=20)
    os.write(bfd, b'\r\nArago am62dxx-evm ttyS2\r\n\r\nam62dxx-evm login: ')
    st = lambda: (json.loads((BASE / dev.name / 'status.json').read_text()).get('state')
                  if (BASE / dev.name / 'status.json').exists() else None)
    check(wait_for(lambda: st() == 'LOGIN', 5), 'daemon reads LOGIN', f'state={st()}')
    r = subprocess.run([AGENT, 'boot', str(dev), '--arm'], env=env, capture_output=True,
                       text=True, timeout=20)
    tok = r.stdout.strip()
    check(r.returncode == 0 and re.fullmatch(r'\d+:\d+', tok), 'arm on the real daemon',
          f'rc={r.returncode} out={tok!r} err={r.stderr.strip()[:160]!r}')

    def reset_board():
        for chunk in (b'\r\nU-Boot SPL 2025.01-E2E (Dec 13 2026)\r\nStarting kernel ...\r\n',
                      b'[    0.000000] Linux version 6.18.63-E2E\r\n[    1.5] Run /sbin/init\r\n',
                      b'\r\nArago am62dxx-evm ttyS2\r\n\r\nam62dxx-evm login: '):
            os.write(bfd, chunk)
            time.sleep(0.3)
    t = later(0.5, reset_board)
    r = subprocess.run([AGENT, 'boot', str(dev), '--since', tok, '--until', 'login:',
                        '--timeout', '8', '--capture-file', capfile('e2e')], env=env,
                       capture_output=True, text=True, timeout=30)
    t.join()
    cap = captured('e2e')
    check(r.returncode == 0 and 'U-Boot SPL 2025.01-E2E' in cap and 'Linux version 6.18.63-E2E' in cap,
          "--since --until 'login:' on the real daemon", f'rc={r.returncode} out={r.stdout.strip()[-200:]!r} err={r.stderr.strip()[:200]!r}')
    # Reset once boot has taken its mark, which it announces on stderr.
    bp = subprocess.Popen([AGENT, 'boot', str(dev), '--timeout', '8', '--capture-file',
                           capfile('e2e2')], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True)
    first = bp.stderr.readline()
    if 'trigger the reset' in first:
        reset_board()
    out2, err2 = bp.communicate(timeout=30)
    check(bp.returncode == 0 and 'U-Boot SPL 2025.01-E2E' in captured('e2e2'),
          'plain boot at LOGIN on the real daemon waits for the reset',
          f'rc={bp.returncode} err={(first + err2).strip()[:200]!r}')
    subprocess.run([AGENT, 'stop', str(dev)], env=env, capture_output=True, timeout=20)
    os.close(bfd)
finally:
    for pf in BASE.glob('*/daemon.pid'):          # a daemon this test started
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
