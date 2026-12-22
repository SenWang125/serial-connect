#!/usr/bin/env python3
"""serial-discover --json prints only JSON on stdout, including on the first run after a reboot. No hardware."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOL = next(p for p in (ROOT / "serial-discover", ROOT / "bin" / "serial-discover") if p.exists())


def main():
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        base, fake = d / "agent", d / "bin"
        stale = base / "ttyGONE0"
        stale.mkdir(parents=True)
        fake.mkdir()
        old = stale / "stream.log"
        old.write_text("x")
        os.utime(old, (time.time() - 3600,) * 2)
        # An empty device list keeps the probe off the real consoles.
        (fake / "ls").write_text("#!/bin/sh\nexit 0\n")
        (fake / "ls").chmod(0o755)
        user = f"selftest-{os.getpid()}"
        env = dict(os.environ, SERIAL_AGENT_DIR=str(base), USER=user, PATH=f"{fake}:{os.environ['PATH']}")
        try:
            p = subprocess.run([str(TOOL), "--json"], env=env, capture_output=True, text=True, timeout=60)
        finally:
            for ext in ("sig", "cache"):
                pathlib.Path(f"/tmp/serial-connect-{user}.{ext}").unlink(missing_ok=True)
        if stale.exists():
            print("FAIL precondition: the stale directory was not cleaned, so the test proves nothing")
            return 1
        try:
            doc = json.loads(p.stdout)
        except ValueError as e:
            print(f"FAIL stdout is not JSON ({e}): {p.stdout[:120]!r}")
            return 1
        if doc != [] or "Cleaned up 1" not in p.stderr:
            print(f"FAIL doc={doc!r} stderr={p.stderr[:200]!r}")
            return 1
    print("PASS --json is clean JSON while a stale daemon directory is removed")
    return 0


sys.exit(main())
