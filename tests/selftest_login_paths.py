#!/usr/bin/env python3
"""Red/green selftest: login and send decisions at a login prompt.

1. A login prompt followed by kernel printks kept the state at BOOTING, and
   `login` refused with "Unexpected state: BOOTING" for 20 minutes while getty
   sat at `BeagleBone login: [   80.557325] cc33xx: ERROR ...` (2026-09-24).
2. A shell command sent while auto-login was backing off was typed into getty
   anyway, adding another failed login (2026-09-22). Any plain send at a login
   prompt is now refused unless --no-login asks for raw input.
No hardware required. Exit 0 = GREEN.
"""
import argparse, contextlib, io, json, os, sys, tempfile
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))
os.environ['SERIAL_AGENT_BASE'] = tempfile.mkdtemp(prefix='sa-loginpaths-')
for k in ('SERIAL_LOGIN_USER', 'SERIAL_NO_LOGIN', 'SERIAL_LOGIN_PASSWORD'):
    os.environ.pop(k, None)
sa = SourceFileLoader('sa', AGENT).load_module()

fails = []
def check(name, cond, detail=''):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f'  ({detail})' if not cond and detail else ''))
    if not cond:
        fails.append(name)

DEV = '/dev/ttySELFTEST-loginpaths'
dd = sa.devdir(DEV)
sf, sl = dd / 'status.json', dd / 'stream.log'
sa._daemon_running = lambda d: True
sa._human_session_active = lambda d: False
sa._record_login_attempt = lambda *a, **k: None
sa._wait_state = lambda *a, **k: False
sent = []
def fake_do_send(device, command, wait=None, timeout=10, no_wrap=False):
    sent.append(command)
    sf.write_text(json.dumps({'state': 'SHELL', 'prompt_seq': 5}))
    return {'output': '', 'timed_out': False}
sa._do_send = fake_do_send

def login(tail):
    sent.clear()
    sf.write_text(json.dumps({'state': 'BOOTING', 'prompt_seq': 0}))
    sl.write_text(tail)
    args = argparse.Namespace(device=DEV, user='debian', password=None, timeout=1,
                              no_login=False)
    out, err = io.StringIO(), io.StringIO()
    rc = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            sa.cmd_login(args)
        except SystemExit as e:
            rc = e.code
    return rc, list(sent), out.getvalue() + err.getvalue()

print('1. a login prompt behind printks is still a login prompt')
rc, s, o = login('[12:16:01.000] Debian GNU/Linux 12 BeagleBone ttyS2\n'
                 '[12:16:01.100] BeagleBone login: [   80.557325] cc33xx: ERROR x\n'
                 '[12:16:20.000] [   99.1] cc33xx: read descriptors\n')
check('login types the user name', s[:1] == ['debian'], f'rc={rc} sent={s} {o!r}')
check('login exits 0', rc == 0, o)
rc, s, o = login('[12:16:01.100] BeagleBone login: \n'
                 '[12:16:20.000] [   99.1] cc33xx: read descriptors\n')
check('prompt line then printk lines', s[:1] == ['debian'], f'rc={rc} sent={s} {o!r}')
rc, s, o = login('[12:16:01.100] BeagleBone login: \n'
                 '[12:16:02.000] U-Boot SPL 2024.04\n'
                 '[12:16:03.000] [    1.0] Booting Linux\n')
check('a reboot after the prompt is not a login prompt', s == [] and rc != 0, f'rc={rc} sent={s}')
rc, s, o = login('[12:16:03.000] [    1.0] Booting Linux\n')
check('no prompt at all is still refused', s == [] and rc != 0, f'rc={rc} sent={s}')

rc, s, o = login('[12:16:01.100] BeagleBone login: \n'
                 '[12:16:20.000] [    0.000000] Booting Linux on physical CPU 0x0\n'
                 '[12:16:20.100] [    0.100000] Linux version 6.18\n')
check('a reset that prints only kernel lines is not a login prompt', s == [] and rc != 0,
      f'rc={rc} sent={s}')

rc, s, o = login('[12:16:01.100] am62 login: \n'
                 '[12:16:20.000] [   12.300000] foo [0.5] bar\n')
check('a bracketed number inside a printk body is not a timestamp', s[:1] == ['debian'],
      f'rc={rc} sent={s}')

print('2. a shell command is not typed into getty while login is backing off')
sf.write_text(json.dumps({'state': 'LOGIN', 'prompt_seq': 1}))
sl.write_text('')
(dd / 'input.fifo').unlink(missing_ok=True)
os.mkfifo(dd / 'input.fifo')
rfd = os.open(dd / 'input.fifo', os.O_RDONLY | os.O_NONBLOCK)
sa._maybe_auto_login = lambda args: None          # auto-login backed off
def send(cmd, no_login=False):
    args = argparse.Namespace(device=DEV, command=cmd, wait=None, timeout=1, json=False,
                              capture=False, exit_code=False, no_wrap=False,
                              no_login=no_login, login=False, user=None, password=None,
                              all=False)
    err = io.StringIO()
    rc = 0
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        try:
            sa.cmd_send(args)
        except SystemExit as e:
            rc = e.code
    try:
        data = os.read(rfd, 4096)
    except BlockingIOError:
        data = b''
    return rc, data, err.getvalue()
rc, data, err = send('echo WAKE')
check('shell text at LOGIN is refused', rc not in (0, None) and b'echo WAKE' not in data,
      f'rc={rc} data={data!r} {err!r}')
rc, data, err = send('dmesg')
check('a bare word at LOGIN is refused too (getty takes it as a user name)',
      rc == 1 and b'dmesg' not in data and 'use --login' in err, f'rc={rc} data={data!r} {err!r}')
os.environ['SERIAL_NO_LOGIN'] = '1'
rc, data, err = send('echo WAKE')
del os.environ['SERIAL_NO_LOGIN']
check('SERIAL_NO_LOGIN still types shell text at LOGIN', b'echo WAKE' in data, f'rc={rc} {err!r}')
# refused under --json: a JSON result, exit 1
_jargs = argparse.Namespace(device=DEV, command='echo WAKE', wait=None, timeout=1, json=True,
                            capture=False, exit_code=False, no_wrap=False, no_login=False,
                            login=False, user=None, password=None, all=False)
_out = io.StringIO()
_rc = 0
with contextlib.redirect_stdout(_out), contextlib.redirect_stderr(io.StringIO()):
    try:
        sa.cmd_send(_jargs)
    except SystemExit as e:
        _rc = e.code
try:
    _j = json.loads(_out.getvalue())
except ValueError:
    _j = {}
check('a refusal under --json prints a JSON result and exits 1',
      _j.get('refused') is True and _j.get('timed_out') is True and _rc == 1,
      f'rc={_rc} out={_out.getvalue()!r}')
# fan-out: the refused device stays in the results and fails the exit code
_jargs.all = True
_out = io.StringIO()
_rc = 0
with contextlib.redirect_stdout(_out), contextlib.redirect_stderr(io.StringIO()):
    try:
        sa.cmd_send(_jargs)
    except SystemExit as e:
        _rc = e.code
check('send --all keeps a refused device in its results',
      DEV in _out.getvalue() and _rc not in (0, None), f'rc={_rc} out={_out.getvalue()!r}')
try:
    os.read(rfd, 4096)
except BlockingIOError:
    pass
rc, data, err = send('echo WAKE', no_login=True)
check('--no-login still types shell text at LOGIN', b'echo WAKE' in data, f'rc={rc} {err!r}')
os.close(rfd)

print('GREEN' if not fails else f'RED: {len(fails)} failure(s)')
sys.exit(1 if fails else 0)
