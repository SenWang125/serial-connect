#!/usr/bin/env python3
"""Red/green selftest: the temporary HTTP server behind upload --via-network.

It served the file's whole parent directory on 0.0.0.0, could block
shutdown on a client that never sent a request, and a timed-out wget was
left holding the console. No hardware required. Exit 0 = GREEN.
"""
import os, socket, sys, tempfile, threading, time, urllib.error, urllib.request
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = next(p for p in (os.path.join(HERE, 'serial-agent'),
                         os.path.join(HERE, os.pardir, 'bin', 'serial-agent'))
             if os.path.exists(p))
os.environ['SERIAL_AGENT_BASE'] = tempfile.mkdtemp(prefix='sa-upnet-')
sa = SourceFileLoader('sa', AGENT).load_module()

fails = []
def check(name, cond, detail=''):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f'  ({detail})' if not cond and detail else ''))
    if not cond:
        fails.append(name)

mk = getattr(sa, '_single_file_server', None)
check('_single_file_server exists', callable(mk))
if callable(mk):
    d = tempfile.mkdtemp(prefix='sa-upnet-files-')
    open(os.path.join(d, 'fw image.bin'), 'wb').write(b'PAYLOAD')
    open(os.path.join(d, 'secret.txt'), 'w').write('no')
    srv = mk(os.path.join(d, 'fw image.bin'), 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    def get(path):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{port}{path}', timeout=3) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, b''
    check('the file is served', get('/fw%20image.bin') == (200, b'PAYLOAD'))
    open(os.path.join(d, 'a+b,c=d@e.bin'), 'wb').write(b'P2')
    srv2 = mk(os.path.join(d, 'a+b,c=d@e.bin'), 0)
    threading.Thread(target=srv2.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{srv2.server_address[1]}/a+b,c=d@e.bin',
                                    timeout=3) as r:
            _g = (r.status, r.read())
    except urllib.error.HTTPError as e:
        _g = (e.code, b'')
    check('a name with + , = @ is served as wget requests it', _g == (200, b'P2'), repr(_g))
    srv2.shutdown(); srv2.server_close()
    check('a sibling file is not served', get('/secret.txt')[0] == 404)
    check('the directory listing is not served', get('/')[0] == 404)
    check('a path outside the directory is not served', get('/../../etc/passwd')[0] == 404)
    # a client that connects and never sends a request
    stall = socket.create_connection(('127.0.0.1', port))
    time.sleep(0.2)
    t = threading.Thread(target=lambda: (srv.shutdown(), srv.server_close()))
    t0 = time.time(); t.start(); t.join(3)
    check('shutdown does not wait for a stalled client', not t.is_alive(),
          f'{time.time() - t0:.1f}s')
    stall.close()

src = open(AGENT).read()
u = src[src.index('def _upload_via_network('):]
u = u[:u.index('\ndef ', 1)]
check('a timed-out wget is interrupted', "_write_input(args.device, b'\\x03')" in u)

sys.exit(1 if fails else 0)
