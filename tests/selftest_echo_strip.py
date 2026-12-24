#!/usr/bin/env python3
"""Red/green selftest: a wait pattern must not match the command's own echo.

`send DEV 'echo DONE' --wait DONE` returned instantly on the echoed command
line, before the board had answered, so the reply was empty or truncated. Cost
two round trips during hardware testing. No hardware required. Exit 0 = GREEN.
"""
import re, os, sys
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

# a console line with no kernel timestamp (systemd status) ahead of the echo
if callable(ef):
    kecho = ef("[  OK  ] Started getty.\nroot@x:~# echo DONE\n", "echo DONE")
    check('an untimestamped console line before the echo still lets it be dropped',
          'DONE' not in kecho and 'Started getty' in kecho)
if callable(co):
    out, _ = co(["[  OK  ] Started getty.", "root@x:~# uname -r", "6.18.38"], "uname -r")
    check('_clean_output drops an echo behind an untimestamped console line',
          out == '[  OK  ] Started getty.\n6.18.38', repr(out))
    out, _ = co(["hello", "uname -r", "6.18.38"], "uname -r")
    check('_clean_output does not take a bare later line for the echo',
          out == 'hello\nuname -r\n6.18.38', repr(out))

# send --wait reads stream.log in polls; a wrapped echo can land in two polls
import json as _json, tempfile as _tf, threading as _th, time as _time
from pathlib import Path as _P
_base = _P(_tf.mkdtemp(prefix='sa-straddle-'))
sa.AGENT_BASE = _base
sa._daemon_running = lambda d: True
_dev = '/dev/ttySTRADDLE0'
_dd = sa.devdir(_dev)
(_dd / 'status.json').write_text(_json.dumps({'state': 'SHELL', 'prompt_seq': 1}))
_sl = _dd / 'stream.log'
def _straddle(lines_with_delay, pattern, timeout):
    _sl.write_text('')
    def feed():
        for delay, line in lines_with_delay:
            _time.sleep(delay)
            with open(_sl, 'a') as fh:
                fh.write(line)
    t = _th.Thread(target=feed); t.start()
    r = sa._wait_pattern(_dev, pattern, timeout, baseline_offset=0,
                         echo_of='echo MARKER_END')
    t.join()
    return r
check('send --wait does not match the second half of a wrapped echo',
      _straddle([(0.0, 'root@x:~# echo MAR\n'), (0.3, 'KER_END\n')], 'KER_END', 1.2) is False)
check('send --wait still matches the real output after a split echo',
      _straddle([(0.0, 'root@x:~# echo MAR\n'), (0.3, 'KER_END\n'), (0.3, 'MARKER_END\n')],
                'KER_END', 2.0) is True)

check('send --wait does not match a split echo behind a printk',
      _straddle([(0.0, '[    1.000000] usb 1-1: new\nroot@x:~# echo MAR\n'),
                 (0.3, 'KER_END\n')], 'KER_END', 1.2) is False)
check('send --wait ^-anchored pattern still matches a later poll',
      _straddle([(0.0, 'root@x:~# echo MARKER_END\n'), (0.3, 'noise\n'), (0.3, 'XDONE\n')],
                '^XDONE', 2.0) is True)
if callable(ef):
    check('a later line with a sigil near its start is not taken for the echo',
          ef('hdr\na#cat f\nx\n', 'cat f') == 'hdr\na#cat f\nx\n')

# a command that prints nothing leaves the prompt first; `\n` still has to see its line start (2026-12-23, BeagleY U-Boot)
es = getattr(sa, '_echo_search', None)
check('_echo_search exists', callable(es))
if callable(es):
    def hit(pat, text, cmd):
        return bool(es(re.compile(pat), text, cmd)[1])
    check('\\n-anchored prompt matches after a silent command',
          hit(r'\n=> ', 'env import -t ${loadaddr}\r\n=> ', 'env import -t ${loadaddr}'))
    check('^-anchored prompt still matches after a silent command',
          hit(r'^=> ', 'env import\r\n=> ', 'env import'))
    check('an incomplete echo gives no line start',
          not hit(r'\n=> ', '=> env imp', 'env import'))
    check('the echoed command itself is still not matched',
          not hit(r'\n.*DONE', 'root@x:~# echo DONE\r\n', 'echo DONE'))
    check('the added line start alone is not a match', not hit(r'\n', 'env import\r\n', 'env import'))
    check('no command, no added line start', not hit(r'\n=> ', '=> ', ''))
check('send --wait: \\n-anchored prompt matches after a silent command',
      _straddle([(0.0, 'root@x:~# echo MARKER_END\n'), (0.2, '=> \n')], r'\n=> ', 1.5) is True)

src = open(AGENT).read()
b = src[src.index('def _wait_pattern('):]
b = b[:b.index('\ndef ', 1)]
check('_wait_pattern accepts the command it is waiting on', 'echo_of' in b)
check('_wait_pattern strips the echo before matching', '_echo_search(' in b)
# the call site lives in the send implementation, wherever that is
check('the send path passes the command through',
      src.count('echo_of=cmd') >= 1)

sys.exit(1 if fails else 0)
