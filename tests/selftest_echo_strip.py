#!/usr/bin/env python3
"""Red/green selftest: a wait pattern must not match the command's own echo.

`send DEV 'echo DONE' --wait DONE` returned instantly on the echoed command
line, before the board had answered, so the reply was empty or truncated. Cost
two round trips during hardware testing. No hardware required. Exit 0 = GREEN.
"""
import os, sys
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))
sa = SourceFileLoader('sa', AGENT).load_module()

fails = []
def check(name, cond, detail=''):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f'  ({detail})' if not cond and detail else ''))
    if not cond: fails.append(name)

ef = getattr(sa, '_echo_free', None)
check('_echo_free exists', callable(ef))
if callable(ef):
    cases = [
        # (raw new text, command sent, what must survive, what must be gone)
        ("root@am62dxx-evm:~# echo DONE\nDONE\n", "echo DONE", "DONE", "echo DONE"),
        # the wrapped echo the board actually produces, split mid-command
        ("root@x:~# echo MARK\nER_END\nMARKER_END\n", "echo MARKER_END",
         "MARKER_END", None),
        # real output identical to a word inside the command must survive
        ("root@x:~# grep running /sys/state\nrunning\n", "grep running /sys/state",
         "running", None),
        # no echo at all (async output) must pass through untouched
        ("[  12.3] kernel: hello\n", "echo DONE", "kernel: hello", None),
        # empty command must not change anything
        ("anything\n", "", "anything", None),
    ]
    for raw, cmd, must_keep, must_drop in cases:
        out = ef(raw, cmd)
        ok = must_keep in out
        if must_drop is not None:
            ok = ok and must_drop not in out
        check(f'cmd={cmd[:22]!r} keeps {must_keep!r}' +
              (f', drops echo' if must_drop else ''), ok)

    # the whole point: the marker must not be found in the echo alone
    only_echo = ef("root@x:~# echo DONE\n", "echo DONE")
    check('a lone echo line yields nothing to match', 'DONE' not in only_echo)

    # a printk landing between the send and the echo must not shield the echo
    kecho = ef("[  123.456] remoteproc0: kicked\nroot@x:~# echo DONE\n", "echo DONE")
    check('a printk before the echo still lets the echo be dropped',
          'DONE' not in kecho and 'remoteproc0: kicked' in kecho)

    # the line editor repeats the last character after a wrap (raw bytes,
    # i.MX8MP 2026-11-10 and AM62D 2026-09-06)
    wcmd = 'dmesg | grep -i -E "firmware info|underflow" | head -3; echo ENDK'
    wraw = ('root@imx8mpevk:~# dmesg | grep -i -E "firmwar\rre info|underflow"'
            ' | head -3; echo ENDK\n')
    check('a CR wrap that repeats a character is still the echo',
          'ENDK' not in ef(wraw, wcmd))
    check('an LF wrap that repeats a character is still the echo',
          'DONE' not in ef('root@x:~# cat /sys/paramet\nters/period_us; echo DONE\n',
                           'cat /sys/parameters/period_us; echo DONE'))
    for pr in ('sen@op5-plus:~$ ', 'debian@BeagleBone:~$ ', 'U-Boot> '):
        check(f'a {pr.strip()!r} prompt is stripped from the echo',
              'DONE' not in ef(pr + 'uname -r; echo DONE\r\n', 'uname -r; echo DONE'))
    check('output after a $-prompt echo survives',
          ef('sen@h:~$ echo DONE\nDONE\n', 'echo DONE').strip() == 'DONE')
    check('a line that is not the echo is untouched',
          ef('price: $echo\nDONE\n', 'echo DONE') == 'price: $echo\nDONE\n')

sp = getattr(sa, '_echo_span', None)
check('_echo_span exists', callable(sp))
if callable(sp):
    check('_echo_span: incomplete echo is not an echo',
          sp(['root@x:~# echo DO'], 'echo DONE') == 0)
    check('_echo_span: text after the command on the same line is not an echo',
          sp(['root@x:~# echo DONE; extra'], 'echo DONE') == 0)
    check('_echo_span: wrapped echo spans two lines',
          sp(['root@x:~# echo MARK', 'ER_END', 'MARKER_END'], 'echo MARKER_END') == 2)

co = getattr(sa, '_clean_output', None)
check('_clean_output exists', callable(co))
if callable(co):
    out, rc = co(["[12:00:00.000] [  123.456] remoteproc0: kicked",
                  "[12:00:00.001] root@am62dxx-evm:~# uname -r",
                  "[12:00:00.002] 6.18.38",
                  "[12:00:00.003] SERIAL_EXITCODE:0"], "uname -r")
    check('_clean_output drops an echo that follows a printk',
          'uname -r' not in out and '6.18.38' in out and rc == 0)
    check('_clean_output keeps the printk that preceded the echo',
          'remoteproc0: kicked' in out)
    out, _ = co(['root@imx8mpevk:~# dmesg | grep -i -E "firmwar', 're info|underflow"'
                 ' | head -3; echo ENDK', '[  1.0] fw: firmware info', 'ENDK'],
                'dmesg | grep -i -E "firmware info|underflow" | head -3; echo ENDK')
    check('_clean_output drops a wrapped echo with a repeated character',
          out == '[  1.0] fw: firmware info\nENDK', repr(out))
    out, _ = co(["[12:00:00.000] [  1.0] a", "[12:00:00.001] [  1.1] b"], "uname -r")
    check('_clean_output keeps kernel lines when there is no echo',
          out == '[  1.0] a\n[  1.1] b')

src = open(AGENT).read()
b = src[src.index('def _wait_pattern('):]
b = b[:b.index('\ndef ', 1)]
check('_wait_pattern accepts the command it is waiting on', 'echo_of' in b)
check('_wait_pattern strips the echo before matching', '_echo_free(' in b)
# the call site lives in the send implementation, wherever that is
check('the send path passes the command through',
      src.count('echo_of=cmd') >= 1)

sys.exit(1 if fails else 0)
