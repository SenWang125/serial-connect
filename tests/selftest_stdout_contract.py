#!/usr/bin/env python3
"""Red/green selftest: stdout carries only the command's result.

An auto-login inside `send --json` / `watch` printed `ALREADY state=SHELL` and
`Logged in as root: ...` on stdout ahead of the JSON object, so every
`| json.load` consumer crashed although the command itself ran (2026-11-10,
i.MX8MP). Also covers the login failure wording, short device names, and the
stdout line that hid an upload error behind `2>&1 | tail -1`.
No hardware required. Exit 0 = GREEN.
"""
import argparse, contextlib, io, json, os, subprocess, sys, tempfile
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))
base = tempfile.mkdtemp(prefix='sa-stdout-')
os.environ['SERIAL_AGENT_BASE'] = base
for k in ('SERIAL_LOGIN_USER', 'SERIAL_NO_LOGIN', 'SERIAL_LOGIN_PASSWORD'):
    os.environ.pop(k, None)
sa = SourceFileLoader('sa', AGENT).load_module()

fails = []
def check(name, cond, detail=''):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f'  ({detail})' if not cond and detail else ''))
    if not cond:
        fails.append(name)

DEV = '/dev/ttySELFTEST-stdout'
sf = sa.devdir(DEV) / 'status.json'
sa._human_session_active = lambda d: False
sa._daemon_running = lambda d: True
sa._record_login_attempt = lambda *a, **k: None
sa.LOGIN_SETTLE = 0.1

def run_login(final_state):
    sf.write_text(json.dumps({'state': 'QUIET', 'quiet_from': 'LOGIN', 'prompt_seq': 1}))
    def fake_do_send(device, command, wait=None, timeout=10, no_wrap=False):
        sf.write_text(json.dumps({'state': final_state, 'prompt_seq': 2}))
        return {'output': '', 'timed_out': False}
    sa._do_send = fake_do_send
    args = argparse.Namespace(device=DEV, no_login=False, login=False, user='root',
                              password=None, timeout=10)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        sa._maybe_auto_login(args)
    return out.getvalue(), err.getvalue()

print('1. auto-login writes nothing to stdout')
o, e = run_login('SHELL')
check('stdout empty after a successful auto-login', o == '', repr(o))
check('the login progress is still reported on stderr', 'root' in e, repr(e))
o, e = run_login('LOGIN')
check('stdout empty after a failed auto-login', o == '', repr(o))

print('2. a failed login does not say "Logged in"')
check('failure wording', 'Logged in as root: state=LOGIN' not in o + e, repr(o + e))

print('3. short device names resolve to /dev/tty*')
for short, full in (('ACM0', '/dev/ttyACM0'), ('USB1', '/dev/ttyUSB1'),
                    ('3', '/dev/ttyUSB3'), ('ttyS2', '/dev/ttyS2')):
    r = subprocess.run([sys.executable, AGENT, 'read', short], capture_output=True,
                       text=True, timeout=20, env=os.environ)
    check(f'{short} -> {full}', full in (r.stdout + r.stderr), (r.stdout + r.stderr)[:200])

print('4. upload progress line precedes the error under 2>&1')
with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False) as f:
    f.write('x\n')
r = subprocess.run(f'{sys.executable} {AGENT} upload /dev/ttyNOPE9 {f.name} /tmp/x.txt 2>&1',
                   shell=True, capture_output=True, text=True, timeout=20, env=os.environ)
lines = [l for l in r.stdout.splitlines() if l.strip()]
check('last line is not the progress line', bool(lines) and not lines[-1].startswith('Uploading'),
      repr(lines))
os.unlink(f.name)

print('GREEN' if not fails else f'RED: {len(fails)} failure(s)')
sys.exit(1 if fails else 0)
