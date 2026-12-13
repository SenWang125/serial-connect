#!/usr/bin/env python3
"""Red/green selftest: install.sh --no-restart replaces the tools by rename and
leaves running daemons alone.

A client that starts while cp rewrites serial-agent in place can read a torn
file. A rename gives every reader either the old file or the new one, so the
installed file must get a new inode. Fixture: a scratch HOME and install
directory, a sudo that always fails, and a sleeping process named
serial-agent-fake as the running daemon. Exits 0 on GREEN, 1 on RED.
"""
import json, os, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
TD = Path(tempfile.mkdtemp(prefix='sa-install-'))
results = []


def check(cond, msg, detail=''):
    results.append(bool(cond))
    print(f"  {'PASS' if cond else 'FAIL'}  {msg}{'  (' + detail + ')' if detail and not cond else ''}")


home, inst, fbin = TD / 'home', TD / 'inst', TD / 'bin'
for d in (home, inst, fbin):
    d.mkdir()
(fbin / 'sudo').write_text('#!/bin/sh\nexit 1\n')
(fbin / 'sudo').chmod(0o755)
(inst / 'serial-agent').write_text('#!/bin/sh\necho old\n')
old_ino = (inst / 'serial-agent').stat().st_ino
lbin = home / '.local' / 'bin'
lbin.mkdir(parents=True)
(lbin / 'serial-agent').symlink_to(inst / 'serial-agent')
link_ino = (lbin / 'serial-agent').lstat().st_ino

fake = subprocess.Popen(['bash', '-c', 'exec -a serial-agent-fake sleep 600'])
dev = TD / 'ttyFAKE'
dev.write_text('')
sd = home / 'var' / 'serial-agent' / 'ttyFAKE'
sd.mkdir(parents=True)
(sd / 'daemon.pid').write_text(f'{fake.pid}\n')
(sd / 'status.json').write_text(json.dumps({'device': str(dev), 'state': 'SHELL', 'pid': fake.pid}))

env = dict(os.environ, HOME=str(home), PATH=f'{fbin}:{lbin}:/usr/bin:/bin')
env.pop('SERIAL_AGENT_BASE', None)
env.pop('SERIAL_AGENT_DIR', None)
try:
    r = subprocess.run(['bash', str(REPO / 'install.sh'), '--local', '--no-restart', str(inst)],
                       env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       timeout=120)
    check(r.returncode == 0, 'install.sh --local --no-restart exits 0',
          f'rc={r.returncode} {(r.stdout + r.stderr)[-300:]!r}')
    new = inst / 'serial-agent'
    check(new.read_bytes() == (REPO / 'bin' / 'serial-agent').read_bytes(),
          'serial-agent installed')
    check(new.stat().st_ino != old_ino, 'replaced by rename (new inode), not rewritten in place')
    check(not list(inst.glob('.*.new*')) and not list(inst.glob('*.new*')),
          'no temporary file left behind', str(list(inst.iterdir())))
    check((lbin / 'serial-agent').lstat().st_ino == link_ino,
          'a link that already points at the install is left in place, never missing')
    check(fake.poll() is None, 'the running daemon was not stopped')
    check('Restarting running daemons' not in r.stdout, 'no daemon restart attempted',
          r.stdout[-200:])
finally:
    fake.kill(); fake.wait()
    for p in Path('/proc').iterdir():           # a daemon an old install.sh started on the fake
        if p.name.isdigit():
            try:
                if str(TD).encode() in (p / 'cmdline').read_bytes():
                    os.kill(int(p.name), 9)
            except OSError:
                pass
    shutil.rmtree(TD, ignore_errors=True)

n_fail = results.count(False)
print(f'  {len(results) - n_fail}/{len(results)} passed')
sys.exit(1 if n_fail else 0)
