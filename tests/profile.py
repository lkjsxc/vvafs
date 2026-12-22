#!/usr/bin/env python3
"""profile.py DIR: DIR holds `vprof` (built with --profile), `big` and a batch file `small`."""
import glob, os, subprocess, sys, tempfile, time
d = os.path.abspath(sys.argv[1])
tool = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + '/tool/valvalia'
def go(tag, *steps):
    w = tempfile.mkdtemp(prefix=tag + '.', dir=d)
    for n, s in (('f', 128 << 20), ('s', 1 << 30)): open(f'{w}/{n}', 'wb').truncate(s)
    for i, args in enumerate([['format']] + list(steps)):
        cwd = f'{w}/{i}'; os.mkdir(cwd)
        with open(w + '/f', 'r+b') as f, open(w + '/s', 'r+b') as s:
            t = time.time(); p = subprocess.run([d + '/vprof'] + args, stdin=f, stdout=s, stderr=subprocess.PIPE, cwd=cwd)
        if i == 0: continue
        print('==', tag, args[0], round(time.time() - t, 2), 's', p.stderr.decode()[-80:].replace('\n', ' '))
        for x in glob.glob(cwd + '/*samples*') + glob.glob(d + '/*samples*'):
            print(subprocess.run([tool, 'profile', x], capture_output=True, text=True).stdout[:2400])
            os.unlink(x)
go('big', ['put', d + '/big', 'big'], ['get', 'big', d + '/out'])
go('small', ['batch', d + '/small'])
