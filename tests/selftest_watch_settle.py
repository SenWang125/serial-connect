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

src = open(AGENT).read()
w = src[src.index('def cmd_watch('):]
w = w[:w.index('\ndef ', 1)]
check('cmd_watch consults _match_needs_settle', '_match_needs_settle(' in w)
check('a pending match is kept when the timeout expires', 'matched = pending' in w)

sys.exit(1 if fails else 0)
