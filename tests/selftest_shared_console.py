#!/usr/bin/env python3
"""A human on serial-connect and agents on serial-agent share one console.

No hardware. A socat pty pair stands in for the UART: the daemon opens one
end, a fake board answers on the other. serial-connect runs inside a pty the
way a person runs it, while serial-agent send and watch drive the same port.

The whole run happens inside a bubblewrap sandbox with an empty /dev, a
private /tmp and a private ~/var/serial-agent, so no real serial port, lock,
probe cache or running daemon on this host can be reached from it.

Asserts, each on bytes that move:
  1. keys typed into serial-connect reach the board
  2. the board's reply shows up in serial-connect
  3. serial-agent send (plain and --json) gets its reply while serial-connect
     is attached
  4. serial-agent watch --send gets its reply while serial-connect is attached
  5. agent traffic is visible live in serial-connect
  6. serial-connect exits on Ctrl-T q without going on to the port menu
  7. the daemon keeps the port after serial-connect exits
Exit 0 = GREEN.
"""
import json, os, pty, re, select, shutil, signal, subprocess, sys, tempfile, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE if (HERE / 'serial-connect').exists() else HERE.parent / 'bin'
AGENT = str(BIN / 'serial-agent')
CONNECT = str(BIN / 'serial-connect')
STEP = 8.0

fails = 0
def check(ok, name, detail=''):
    global fails
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f'  ({detail})' if detail and not ok else ''))
    if not ok:
        fails += 1


class FakeBoard(threading.Thread):
    """Echo each byte, run 'echo X' lines, print a shell prompt."""
    def __init__(self, path):
        super().__init__(daemon=True)
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
        self.rx = bytearray()
        self.stop = threading.Event()

    def run(self):
        line = bytearray()
        while not self.stop.is_set():
            r, _, _ = select.select([self.fd], [], [], 0.1)
            if not r:
                continue
            try:
                data = os.read(self.fd, 4096)
            except OSError:
                return
            self.rx += data
            if self.stop.is_set():
                return
            out = bytearray()
            for b in data:
                if b in (0x0d, 0x0a):
                    cmd = line.decode(errors='replace').strip()
                    line.clear()
                    out += b'\r\n'
                    if cmd.startswith('echo '):
                        out += cmd[5:].encode() + b'\r\n'
                    out += b'root@fake:~# '
                else:
                    line.append(b)
                    out.append(b)
            try:
                os.write(self.fd, bytes(out))
            except OSError:
                return


class Term:
    """serial-connect running in a pty, as a person runs it."""
    def __init__(self, argv, env):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execvpe(argv[0], argv, env)
        self.buf = bytearray()

    def pump(self, t=0.1):
        r, _, _ = select.select([self.fd], [], [], t)
        if r:
            try:
                self.buf += os.read(self.fd, 65536)
            except OSError:
                pass

    def expect(self, pat, timeout=STEP):
        end = time.monotonic() + timeout
        rx = re.compile(pat.encode() if isinstance(pat, str) else pat)
        while time.monotonic() < end:
            if rx.search(self.buf):
                return True
            self.pump()
        return bool(rx.search(self.buf))

    def type(self, s):
        for ch in s.encode():
            os.write(self.fd, bytes([ch]))
            time.sleep(0.01)

    def alive(self):
        if getattr(self, 'status', None) is not None:
            return False
        try:
            pid, st = os.waitpid(self.pid, os.WNOHANG)
        except ChildProcessError:
            self.status = -1
            return False
        if pid == 0:
            return True
        self.status = st
        return False


def send_output(r):
    try:
        return json.loads(r.stdout).get('output', '').strip()
    except ValueError:
        return None


def wait_for(pred, timeout=STEP):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


SANDBOX_MARK = 'SC_SHARED_CONSOLE_SANDBOX'


def sandboxed():
    """Re-run this file inside bubblewrap, away from every real serial port."""
    state = Path.home() / 'var' / 'serial-agent'
    state.mkdir(parents=True, exist_ok=True)
    argv = ['bwrap', '--die-with-parent', '--dev-bind', '/', '/', '--dev', '/dev',
            '--tmpfs', '/tmp', '--tmpfs', str(state),
            '--setenv', SANDBOX_MARK, '1', sys.executable, str(Path(__file__).resolve())]
    return subprocess.run(argv, timeout=180).returncode


def main():
    for tool in ('socat', 'tio', 'bwrap'):
        if not shutil.which(tool):
            print(f'RED: {tool} not installed, this test cannot run')
            return 2
    if os.environ.get(SANDBOX_MARK) != '1':
        return sandboxed()
    real = [p for p in ('/dev/ttyUSB0', '/dev/ttyACM0') if os.path.exists(p)]
    if real:
        print(f'RED: sandbox still shows {real}, refusing to run')
        return 2
    td = Path(tempfile.mkdtemp(prefix='sc-shared-'))
    name = f'ttySCRIG{os.getpid()}'
    dev_a, dev_b = td / name, td / f'{name}-board'
    base = Path.home() / 'var' / 'serial-agent'
    env = dict(os.environ, TERM='xterm', PATH=f'{BIN}:{os.environ["PATH"]}')
    for k in ('SERIAL_AGENT_BASE', 'SERIAL_AGENT_DIR', SANDBOX_MARK):
        env.pop(k, None)
    socat = subprocess.Popen(['socat', f'pty,raw,echo=0,link={dev_a}',
                              f'pty,raw,echo=0,link={dev_b}'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    term = board = None
    try:
        if not wait_for(lambda: dev_a.exists() and dev_b.exists(), 5):
            print('RED: socat pty pair did not appear')
            return 2
        board = FakeBoard(str(dev_b))
        board.start()
        r = subprocess.run([AGENT, 'start', str(dev_a), '--baud', '115200',
                            '--idle-timeout', '0'], env=env,
                           capture_output=True, text=True, timeout=15)
        sj = base / name / 'status.json'
        def held():
            try:
                s = json.loads(sj.read_text())
                return s.get('port_held') and s.get('relay')
            except (OSError, ValueError):
                return False
        if not wait_for(held, 10):
            print(f'RED: daemon did not take the port rc={r.returncode} {r.stderr[-300:]}')
            return 2
        dpid = int((base / name / 'daemon.pid').read_text())
        print(f'  daemon pid {dpid} holds {name}, relay {json.loads(sj.read_text())["relay"]}')

        # Baseline before any human attaches, so a later send failure is attributable.
        r = subprocess.run([AGENT, 'send', str(dev_a), 'echo BASE0', '--timeout', '5', '--json'],
                           env=env, capture_output=True, text=True, timeout=15)
        check(r.returncode == 0 and send_output(r) == 'BASE0',
              'baseline: serial-agent send works with no human attached',
              f'rc={r.returncode} out={r.stdout[-120:]!r} err={r.stderr[-160:]!r}')

        r = subprocess.run([AGENT, 'send', str(dev_a), 'echo PLAIN0', '--timeout', '5'],
                           env=env, capture_output=True, text=True, timeout=15)
        check(r.returncode == 0 and re.search(r'(?m)^PLAIN0$', r.stdout),
              'baseline: plain serial-agent send prints the reply',
              f'rc={r.returncode} out={r.stdout[-120:]!r}')

        term = Term([CONNECT, str(dev_a)], env)
        if term.expect(r'Baud \['):
            term.type('\r')
        check(term.expect(r'Connected to ', 10),
              'serial-connect attaches through the daemon',
              f'tail {bytes(term.buf[-300:])!r}')

        # 1 + 2: typed keys reach the board, reply is shown
        rx0 = len(board.rx)
        term.type('echo HUMAN1\r')
        check(wait_for(lambda: b'echo HUMAN1' in board.rx[rx0:]),
              'keys typed in serial-connect reach the board',
              f'board got {bytes(board.rx[rx0:])[:80]!r}')
        check(term.expect(r'\r\nHUMAN1\r\n'),
              'board reply is shown in serial-connect',
              f'tail {bytes(term.buf[-200:])!r}')

        # 3 + 5: serial-agent send while attached, seen live in serial-connect
        mark = len(term.buf)
        r = subprocess.run([AGENT, 'send', str(dev_a), 'echo AGENT2', '--timeout', '5', '--json'],
                           env=env, capture_output=True, text=True, timeout=15)
        check(r.returncode == 0 and send_output(r) == 'AGENT2',
              'serial-agent send gets its reply while serial-connect is attached',
              f'rc={r.returncode} out={r.stdout[-120:]!r} err={r.stderr[-120:]!r}')
        check(term.expect(r'AGENT2', 3) and b'AGENT2' in term.buf[mark:],
              'agent traffic is visible live in serial-connect')

        r = subprocess.run([AGENT, 'send', str(dev_a), 'echo PLAIN2', '--timeout', '5'],
                           env=env, capture_output=True, text=True, timeout=15)
        check(r.returncode == 0 and re.search(r'(?m)^PLAIN2$', r.stdout),
              'plain serial-agent send prints the reply while serial-connect is attached',
              f'rc={r.returncode} out={r.stdout[-120:]!r}')

        # 4: watch --send while attached
        r = subprocess.run([AGENT, 'watch', str(dev_a), '--send', 'echo AGENT3',
                            '--until', r'(?m)^AGENT3', '--timeout', '5'],
                           env=env, capture_output=True, text=True, timeout=15)
        check(r.returncode == 0,
              'serial-agent watch --send matches while serial-connect is attached',
              f'rc={r.returncode} out={r.stdout[-160:]!r}')

        # 1 again, after agent traffic: the human keeps the console
        rx0 = len(board.rx)
        term.type('echo HUMAN4\r')
        check(wait_for(lambda: b'echo HUMAN4' in board.rx[rx0:]) and term.expect(r'\r\nHUMAN4\r\n'),
              'serial-connect still types and sees after agent traffic')

        # 6: clean exit, daemon still holds the port
        mark = len(term.buf)
        term.type('\x14q')
        exited = wait_for(lambda: not term.alive(), 5)
        term.pump(0.2)
        menu = b'Select serial port' in term.buf[mark:] or b'No serial ports' in term.buf[mark:]
        check(exited and not menu,
              'serial-connect exits on Ctrl-T q without going on to the port menu',
              f'exited={exited} tail {bytes(term.buf[-160:])!r}')
        check(os.path.exists(f'/proc/{dpid}') and bool(held()),
              'daemon survives serial-connect exit and still holds the port')
    finally:
        if term and term.alive():
            os.kill(term.pid, signal.SIGTERM)
            time.sleep(0.3)
            try:
                os.kill(term.pid, signal.SIGKILL)
            except OSError:
                pass
        subprocess.run([AGENT, 'stop', str(dev_a), '--force'], env=env,
                       capture_output=True, timeout=15)
        if board:
            board.stop.set()
        socat.terminate()
        try:
            socat.wait(3)
        except subprocess.TimeoutExpired:
            socat.kill()
        shutil.rmtree(td, ignore_errors=True)
    print()
    if fails:
        print(f'RED  ({fails} failing)')
        return 1
    print('GREEN')
    return 0


if __name__ == '__main__':
    sys.exit(main())
