#!/usr/bin/env python3
"""Red/green selftest: when watch waits for more bytes before accepting a match.

`watch --until '#\\s*$'` matched the '#' that starts a comment line when a read
ended right after it, and returned a truncated reply (2026-08-27, AM62D).
A match that ends on an unfinished line now waits WATCH_SETTLE for more bytes,
unless that line is a recognisable prompt, so prompt waits keep their latency.
No hardware required. Exit 0 = GREEN. The pty case is Test 9b of
`serial-agent test`.
"""
import os, re, sys
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))
sa = SourceFileLoader('sa', AGENT).load_module()

fails = []
def check(name, cond):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        fails.append(name)

f = getattr(sa, '_match_needs_settle', None)
check('_match_needs_settle exists', callable(f))
if callable(f):
    def needs(text, pat):
        return f(text, re.search(pat, text))
    check('a lone # after a newline waits', needs('then refuses\r\n#', r'#\s*$'))
    check('a user@host prompt is accepted at once', not needs('out\r\nroot@am62dxx-evm:~# ', r'#\s*$'))
    check('a $ prompt is accepted at once', not needs('out\r\nsen@op5-plus:~$ ', r'\$\s*$'))
    check('a U-Boot prompt is accepted at once', not needs('out\r\n=> ', r'=>\s*$'))
    check('a login prompt is accepted at once', not needs('Debian\r\nbox login: ', r'login:\s*$'))
    check('a finished line is accepted at once', not needs('DONE\r\n', r'DONE'))
    check('a match inside the buffer is accepted at once', not needs('DONE here\r\nmore', r'DONE'))
    check('a token cut at a read boundary waits', needs('noise\r\nPONGTOK', r'PONGTOK'))
    for pr in ('/ # ', 'uart:~$ ', '[root@x ~]# ', 'sh-5.2# ', 'bash-5.1$ ', '>>> '):
        check(f'prompt {pr!r} is accepted at once', not needs('out\r\n' + pr, r'[#$>]\s*$'))

src = open(AGENT).read()
w = src[src.index('def cmd_watch('):]
w = w[:w.index('\ndef ', 1)]
check('cmd_watch consults _match_needs_settle', '_match_needs_settle(' in w)
check('a pending match is kept when the timeout expires', 'matched = pending' in w)
check('a line rewritten without a pause is accepted after a bound', 'WATCH_SETTLE_MAX' in w)
check('status writes are serialised', '_status_lock' in src)

# SIGHUP (setbaud) re-enters _write_status from the handler on the main thread
import subprocess, textwrap
_dead = textwrap.dedent('''
    import os, sys, signal, tempfile, json
    from pathlib import Path
    os.environ['SERIAL_AGENT_BASE'] = tempfile.mkdtemp(prefix='sa-sighup-')
    from importlib.machinery import SourceFileLoader
    m = SourceFileLoader('m', sys.argv[1]).load_module()
    class D(m.Daemon):
        def __getattr__(self, n): return None
    d = D.__new__(D)
    d.status_file = Path(tempfile.mkdtemp()) / 'status.json'
    d.buf_lines = []; d._given_tcp = None; d.tcp = None
    signal.signal(signal.SIGHUP, lambda *_: d._write_status())
    _now = m.now; fired = [0]
    def now():
        if not fired[0]:
            fired[0] = 1; os.kill(os.getpid(), signal.SIGHUP)
        return _now()
    m.now = now
    d._write_status()
    json.loads(d.status_file.read_text())
    print('OK')
''')
try:
    _r = subprocess.run([sys.executable, '-c', _dead, AGENT], capture_output=True,
                        text=True, timeout=10)
    _ok = _r.returncode == 0 and 'OK' in _r.stdout
    _why = (_r.stdout + _r.stderr)[-300:]
except subprocess.TimeoutExpired:
    _ok, _why = False, 'hung'
check('a status write re-entered from a signal handler does not deadlock', _ok)
if not _ok:
    print('   ', _why)

sys.exit(1 if fails else 0)
