#!/usr/bin/env python3
"""Red/green selftest: a prompt preceded by an ESC 7 save-cursor names the right user.

The AM62D Arago login profile probes the terminal size before the first prompt, so
the console sends ESC 7, ESC [r, ESC [999;999H, ESC [6n and then root@am62dxx-evm:~#.
ESC 7 (DECSC) is a private Fp escape (ESC 0x30-0x3F) that RE_ANSI did not strip, so
console_user became '7root' and the next login after a reboot typed 7root and stopped
at PASSWORD. Exit 0 = GREEN. No hardware required.
"""
import os, sys, tempfile
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.environ.get('SERIAL_AGENT_UNDER_TEST') or os.path.join(HERE, os.pardir, 'bin', 'serial-agent')
os.environ['SERIAL_AGENT_BASE'] = tempfile.mkdtemp(prefix='sa-escuser-')
os.environ.pop('SERIAL_LOGIN_USER', None)
sa = SourceFileLoader('sa_escuser', AGENT).load_module()
fails = []


def check(name, cond, detail=''):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f'   {detail}' if not cond and detail else ''))
    if not cond:
        fails.append(name)


# Console bytes of the first prompt after login, ttyUSB5 boot capture 2026-12-21 14:08:44 UTC.
PROMPT = '\r\n\x1b7\x1b[r\x1b[999;999H\x1b[6nroot@am62dxx-evm:~# '
check('ESC 7 and ESC 8 are stripped', sa._strip_ansi('a\x1b7b\x1b8c') == 'abc', repr(sa._strip_ansi('a\x1b7b\x1b8c')))
check('ESC = and ESC > are stripped', sa._strip_ansi('\x1b=x\x1b>') == 'x', repr(sa._strip_ansi('\x1b=x\x1b>')))
check('CSI sequences are still stripped', sa._strip_ansi('\x1b[0;32mOK\x1b[0m') == 'OK')
d = sa.Daemon('/dev/ttySELFTEST-escuser', None, 115200, 500, 0)
d.state = d._prev_state = 'LOGIN'
d._update_state(PROMPT)
check('the resize-probe prompt reads as SHELL', d.state == 'SHELL', d.state)
check("console_user is 'root', not '7root'", d.console_user == 'root', repr(d.console_user))
check('prompt_text has no stray byte', d.prompt_text == 'root@am62dxx-evm:~#', repr(d.prompt_text))
print('RED' if fails else 'GREEN', f'({len(fails)} failed)')
sys.exit(1 if fails else 0)
