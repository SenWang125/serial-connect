"""A process that serial-agent's liveness check accepts as a daemon."""
import subprocess, time
from pathlib import Path


def spawn_fake(timeout=10.0):
    """Start `serial-agent-fake` and return once /proc shows that name.

    Until bash execs, /proc/PID/cmdline is empty or the parent's, and
    serial-agent reports "no daemon running" for it.
    """
    p = subprocess.Popen(['bash', '-c', 'exec -a serial-agent-fake sleep 600'])
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if Path(f'/proc/{p.pid}/cmdline').read_bytes().startswith(b'serial-agent-fake'):
                return p
        except OSError:
            pass
        time.sleep(0.005)
    p.kill()
    raise RuntimeError(f'fake daemon {p.pid} did not exec within {timeout}s')
