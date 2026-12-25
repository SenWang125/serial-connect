#!/usr/bin/env python3
"""Red/green selftest: `serial-agent wake DEV` presses Enter only on a console
that went quiet with no live prompt state, prints the state read afterwards,
and exits 0 only when that state is live.

Fixture: the agent module with its status read, input write and state wait
replaced, so no daemon or port is used. Exits 0 on GREEN, 1 on RED.
"""
import contextlib, io, json, os, sys, tempfile, threading, time, types
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))
os.environ['SERIAL_AGENT_BASE'] = tempfile.mkdtemp(prefix='sa-wake-')
sa = SourceFileLoader('sa', AGENT).load_module()
sa._human_session_active = lambda dev: False
REAL = {n: getattr(sa, n) for n in ('_read_status', '_wait_state')}
results = []


def check(ok, what):
    results.append(bool(ok))
    print(f'  [{"ok" if ok else "FAIL"}] {what}')


def run(before, after):
    """Run wake with the daemon reporting `before`, then `after` once Enter is pressed."""
    seen = {'writes': [], 'st': dict(before)}
    sa._read_status = lambda dev: dict(seen['st'])
    def write(dev, data):
        seen['writes'].append(data); seen['st'] = dict(after); return True
    sa._write_input = write
    sa._wait_state = lambda *a, **k: True
    out, rc = io.StringIO(), 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            sa.cmd_wake(types.SimpleNamespace(device='ttyT1'))
        except SystemExit as e:
            rc = e.code or 0
    return seen['writes'], json.loads(out.getvalue() or '{}'), rc


if not hasattr(sa, 'cmd_wake'):
    check(False, 'serial-agent has a wake command')
else:
    w, st, rc = run({'state': 'QUIET', 'quiet_from': 'BOOTING'}, {'state': 'SHELL'})
    check(w == [b'\r'] and st.get('state') == 'SHELL' and rc == 0,
          f'QUIET after BOOTING: Enter pressed, SHELL reported, exit 0 (writes={w} st={st} rc={rc})')
    w, st, rc = run({'state': 'FROZEN'}, {'state': 'LOGIN'})
    check(w == [b'\r'] and st.get('state') == 'LOGIN' and rc == 0, f'FROZEN wakes to LOGIN, exit 0 (rc={rc})')
    w, st, rc = run({'state': 'SHELL'}, {'state': 'SHELL'})
    check(w == [] and rc == 0, f'a live SHELL gets no keystroke (writes={w})')
    w, st, rc = run({'state': 'QUIET', 'quiet_from': 'LOGIN'}, {'state': 'LOGIN'})
    check(w == [] and rc == 0, f'QUIET after LOGIN is live and gets no keystroke (writes={w})')
    w, st, rc = run({'state': 'QUIET', 'quiet_from': 'BOOTING'}, {'state': 'QUIET', 'quiet_from': 'BOOTING'})
    check(rc == 1, f'a console that does not answer Enter exits 1 (rc={rc})')
    sa._human_session_active = lambda dev: True
    w, st, rc = run({'state': 'QUIET', 'quiet_from': 'BOOTING'}, {'state': 'SHELL'})
    check(w == [] and rc == 1, f'no keystroke while a person has the console open (writes={w} rc={rc})')
    sa._human_session_active = lambda dev: False
    w, st, rc = run({}, {})
    check(rc == 1 and st.get('state') == 'NO_DAEMON', f'no daemon exits 1 with NO_DAEMON (st={st} rc={rc})')

    # the daemon logs a state change before it writes status.json, seen 2026-12-25 on a loaded host
    for name, f in REAL.items():
        setattr(sa, name, f)
    sa._daemon_running = lambda dev: True
    d = sa.devdir('ttyT2'); d.mkdir(parents=True, exist_ok=True)
    def put(st):
        (d / 'status.tmp').write_text(json.dumps(st)); os.replace(d / 'status.tmp', d / 'status.json')
    put({'state': 'FROZEN', 'quiet_from': 'BOOTING'}); (d / 'events.log').write_text('')
    def answer():
        time.sleep(0.5)
        with open(d / 'events.log', 'a') as f:
            f.write('[13:15:59.846] FROZEN \u2192 LOGIN\n')
        time.sleep(0.4); put({'state': 'LOGIN', 'quiet_from': 'BOOTING'})
    def press(dev, data):
        threading.Thread(target=answer).start(); return True
    sa._write_input = press
    rc, out = 0, io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            sa.cmd_wake(types.SimpleNamespace(device='ttyT2'))
        except SystemExit as e:
            rc = e.code or 0
    st = json.loads(out.getvalue())
    check(rc == 0 and st['state'] == 'LOGIN',
          f'a status written after the logged change is waited for (rc={rc} state={st["state"]})')

print('GREEN' if all(results) else 'RED')
sys.exit(0 if all(results) else 1)
