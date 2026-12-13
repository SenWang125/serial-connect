#!/usr/bin/env python3
"""Red/green selftest: a fake daemon counts as running as soon as it is returned.

boot_arm failed about 1 run in 11 with an empty `boot --arm` token. Popen
returns before bash execs, and until then /proc/PID/cmdline is empty or the
parent's, so serial-agent answered "no daemon running". Set SPAWN=raw to run
the same checks on a bare Popen. Exits 0 on GREEN, 1 on RED.
"""
import os, shutil, subprocess, sys, tempfile
from importlib.machinery import SourceFileLoader
from pathlib import Path
from fake_daemon import spawn_fake

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))
TD = Path(tempfile.mkdtemp(prefix='sa-fakedaemon-'))
os.environ['SERIAL_AGENT_BASE'] = str(TD)
sa = SourceFileLoader('sa', AGENT).load_module()

N = 100
spawn = spawn_fake
if os.environ.get('SPAWN') == 'raw':
    spawn = lambda: subprocess.Popen(['bash', '-c', 'exec -a serial-agent-fake sleep 600'])
dead = 0
try:
    dev = str(TD / 'fake')
    for _ in range(N):
        p = spawn()
        (sa.devdir(dev) / 'daemon.pid').write_text(f'{p.pid}\n')
        dead += not sa._daemon_running(dev)
        p.kill(); p.wait()
finally:
    shutil.rmtree(TD, ignore_errors=True)
print(f"  {'PASS' if not dead else 'FAIL'}  a fresh fake daemon is running at once "
      f"({dead}/{N} read as not running)")
sys.exit(1 if dead else 0)
