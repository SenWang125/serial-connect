#!/usr/bin/env python3
"""Red/green selftest: send completes on the prompt that follows its own echo.

A prompt that reaches the console after the command is written but before its
echo (the shell prompt that ends a login) used to end send's wait: rc 0, empty
output, and the command's output arrived later. Runs the real daemon on a socat
pty pair and plays the board from the other end. Exits 0 on GREEN, 1 on RED.
"""
import contextlib, io, json, os, shutil, subprocess, sys, tempfile, threading, time
from importlib.machinery import SourceFileLoader
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))

TD = Path(tempfile.mkdtemp(prefix='sa-staleprompt-'))
BASE = TD / 'state'
env = dict(os.environ, SERIAL_AGENT_BASE=str(BASE))
os.environ['SERIAL_AGENT_BASE'] = str(BASE)
sa = SourceFileLoader('sa', AGENT).load_module()
PROMPT = b'root@am62dxx-evm:~# '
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


def board_after_command(bfd, steps):
    """Once a full command line reaches the board, write each (delay, bytes) step."""
    def go():
        got, end = b'', time.time() + 5
        while b'\n' not in got and time.time() < end:
            try:
                got += os.read(bfd, 4096)
            except BlockingIOError:
                time.sleep(0.01)
        for delay, data in steps:
            time.sleep(delay)
            os.write(bfd, data)
    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t


def send(dev, *argv):
    return subprocess.run([AGENT, 'send', str(dev), *argv], env=env,
                          capture_output=True, text=True, timeout=30)


def run_inproc(*argv):
    """serial-agent in this process, so a test can patch its functions. (rc, stdout)"""
    out, old = io.StringIO(), sys.argv
    sys.argv = ['serial-agent', *argv]
    rc = 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            sa.main()
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    finally:
        sys.argv = old
    return rc, out.getvalue()


def old_daemon_wait(with_echo):
    """A daemon that predates the tail field: prompt_seq moves, status has no 'tail'."""
    real = sa._daemon_running
    sa._daemon_running = lambda dev: True
    dev = '/dev/ttySELFTEST-oldtail'
    d = sa.devdir(dev)
    status = {'state': 'SHELL', 'prompt_seq': 3, 'prompt_text': 'root@x:~#'}
    (d / 'status.json').write_text(json.dumps(status))
    (d / 'stream.log').write_text('')

    def board():
        time.sleep(0.3)
        if with_echo:
            (d / 'stream.log').write_text('[10:00:00.000] root@x:~# echo hi\n[10:00:00.001] hi\n')
        (d / 'status.json').write_text(json.dumps({**status, 'prompt_seq': 4}))
    threading.Thread(target=board, daemon=True).start()
    try:
        return sa._wait_pattern(dev, r'[\$#>]\s*$', 1.5, baseline_offset=0,
                                echo_of='echo hi', need_echo=True)
    except TypeError as e:              # a serial-agent without need_echo
        return repr(e)
    finally:
        sa._daemon_running = real


try:
    check(old_daemon_wait(True) is True, 'a daemon without the tail field completes after the echo')
    check(old_daemon_wait(False) is False, 'a daemon without the tail field still needs the echo')

    dev, board = TD / 'sp_dev', TD / 'sp_board'
    sp = subprocess.Popen(['socat', f'pty,raw,echo=0,link={dev}', f'pty,raw,echo=0,link={board}'],
                          stderr=subprocess.DEVNULL)
    procs.append(sp)
    wait_for(lambda: dev.exists() and board.exists(), 3)
    bfd = os.open(os.path.realpath(board), os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)
    r = subprocess.run([AGENT, 'start', str(dev), '--idle-timeout', '0'], env=env,
                       capture_output=True, text=True, timeout=20)
    sf = BASE / dev.name / 'status.json'
    st = lambda: json.loads(sf.read_text()).get('state') if sf.exists() else None
    os.write(bfd, b'\r\nLast login: Sat Dec 13 10:00:00 UTC 2026\r\n' + PROMPT)
    check(wait_for(lambda: st() == 'SHELL', 5), 'daemon reads SHELL', f'state={st()}')

    # The stale prompt arrives, then the echo, output and prompt 0.8 s later.
    t = board_after_command(bfd, [(0.0, b'\r\n' + PROMPT),
                                  (0.8, b'echo hello\r\nhello\r\n' + PROMPT)])
    r = send(dev, 'echo hello', '--json', '--timeout', '4')
    t.join()
    out = json.loads(r.stdout).get('output', '') if r.stdout.strip().startswith('{') else ''
    check(r.returncode == 0 and out.strip() == 'hello',
          'a prompt ahead of the echo does not end the wait',
          f'rc={r.returncode} output={out!r} err={r.stderr.strip()[:160]!r}')

    # Same, with --exit-code: the exit status comes from the command, not the stale prompt.
    t = board_after_command(bfd, [(0.0, b'\r\n' + PROMPT),
                                  (0.8, b'echo hello; echo "SERIAL_EXITCODE:$?"\r\n'
                                        b'hello\r\nSERIAL_EXITCODE:0\r\n' + PROMPT)])
    r = send(dev, 'echo hello', '--json', '--exit-code', '--timeout', '4')
    t.join()
    j = json.loads(r.stdout) if r.stdout.strip().startswith('{') else {}
    check(r.returncode == 0 and j.get('output', '').strip() == 'hello' and j.get('exit_code') == 0,
          '--exit-code waits past a stale prompt',
          f'rc={r.returncode} json={j} err={r.stderr.strip()[:160]!r}')

    # Echo, output and the new prompt in one chunk after the stale prompt.
    t = board_after_command(bfd, [(0.0, b'\r\n' + PROMPT),
                                  (0.5, b'echo hello\r\nhello\r\n' + PROMPT)])
    r = send(dev, 'echo hello', '--json', '--timeout', '4')
    t.join()
    out = json.loads(r.stdout).get('output', '') if r.stdout.strip().startswith('{') else ''
    check(r.returncode == 0 and out.strip() == 'hello',
          'echo, output and prompt in one chunk complete the send',
          f'rc={r.returncode} output={out!r} err={r.stderr.strip()[:160]!r}')

    # The echo never comes: non-zero exit and a message naming the missing echo.
    t = board_after_command(bfd, [(0.0, b'\r\n' + PROMPT)])
    t0 = time.time()
    r = send(dev, 'echo hello', '--timeout', '2')
    t.join()
    check(r.returncode != 0 and 'echo' in r.stderr.lower(),
          'no echo within the timeout fails with a message',
          f'rc={r.returncode} in {time.time() - t0:.1f}s err={r.stderr.strip()[:160]!r}')
    check(r.returncode != 0 and time.time() - t0 >= 1.8,
          'no echo burns the timeout instead of matching the stale prompt',
          f'rc={r.returncode} in {time.time() - t0:.1f}s')

    # The whole reply lands before the wait starts (a slow host): the prompt
    # after the echo still counts.
    orig = sa._wait_pattern
    def late(*a, **k):
        time.sleep(0.4)
        return orig(*a, **k)
    sa._wait_pattern = late
    t = board_after_command(bfd, [(0.0, b'echo hello\r\nhello\r\n' + PROMPT)])
    rc, so = run_inproc('send', str(dev), 'echo hello', '--json', '--timeout', '3')
    sa._wait_pattern = orig
    t.join()
    out = json.loads(so).get('output', '') if so.strip().startswith('{') else ''
    check(rc == 0 and out.strip() == 'hello', 'a reply that lands before the wait starts completes',
          f'rc={rc} output={out!r}')

    # Control: an ordinary send with no stale prompt.
    t = board_after_command(bfd, [(0.1, b'echo hello\r\nhello\r\n' + PROMPT)])
    r = send(dev, 'echo hello', '--json', '--timeout', '4')
    t.join()
    out = json.loads(r.stdout).get('output', '') if r.stdout.strip().startswith('{') else ''
    check(r.returncode == 0 and out.strip() == 'hello', 'ordinary send still completes',
          f'rc={r.returncode} output={out!r} err={r.stderr.strip()[:160]!r}')

    # A password prompt does not echo: the shell prompt alone completes the send.
    os.write(bfd, b'\r\nam62dxx-evm login: root\r\nPassword: ')
    check(wait_for(lambda: st() == 'PASSWORD', 5), 'daemon reads PASSWORD', f'state={st()}')
    t = board_after_command(bfd, [(0.2, b'\r\n' + PROMPT)])
    r = send(dev, 'secret', '--json', '--no-login', '--timeout', '4')
    t.join()
    check(r.returncode == 0, 'a password sent at PASSWORD completes without an echo',
          f'rc={r.returncode} err={r.stderr.strip()[:160]!r}')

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
