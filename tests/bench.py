#!/usr/bin/env python3
"""bench.py DIR [--big MB] [--small N] [--runs R]: vvafs against plain files on the same host filesystem.

Every write number ends durable: vvafs commits; plain files are fsynced one by one, then their folder.
Reads start after posix_fadvise(DONTNEED) on every file involved. Both images live on one device, so
these numbers show software cost, not what a real slow disk would do; seek counts are printed for that.
"""
import argparse, ctypes, os, random, re, shutil, statistics, subprocess, tempfile, time
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.environ.get('VVAFS', HERE + '/build/vvafs')
ap = argparse.ArgumentParser(); ap.add_argument('dir'); ap.add_argument('--big', type=int, default=512)
ap.add_argument('--small', type=int, default=5000); ap.add_argument('--group', type=int, default=100); ap.add_argument('--runs', type=int, default=3)
o = ap.parse_args()
D = tempfile.mkdtemp(prefix='vvafs-bench-', dir=o.dir)
F, S = D + '/fast', D + '/slow'
def cold(*paths):
    for p in paths:
        fd = os.open(p, os.O_RDONLY); os.fsync(fd); os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED); os.close(fd)
def v(*args):
    with open(F, 'r+b') as f, open(S, 'r+b') as s:
        t = time.perf_counter(); p = subprocess.run([TOOL, *args], stdin=f, stdout=s, stderr=subprocess.PIPE); t = time.perf_counter() - t
    if p.returncode: raise SystemExit(p.stderr.decode())
    return t, p.stderr.decode()
def script(name, lines):
    path = f'{D}/{name}'; open(path, 'w').write('\n'.join(lines) + '\n'); return path
def fresh():
    for p, n in ((F, 256 << 20), (S, 2 << 30)):
        if os.path.exists(p): os.unlink(p)
        open(p, 'wb').truncate(n)
    v('format')
def copy(src, dst):
    with open(src, 'rb', 0) as a, open(dst, 'wb', 0) as b:
        while True:
            x = a.read(65536)
            if not x: break
            b.write(x)
def sync(path):
    fd = os.open(path, os.O_RDONLY); os.fsync(fd); os.close(fd)
rows = {}
libc = ctypes.CDLL(None, use_errno=True)
def syncfs(path):
    fd = os.open(path, os.O_RDONLY)
    if libc.syncfs(fd): raise OSError(ctypes.get_errno(), 'syncfs')
    os.close(fd)
def note(name, ours, plain): rows.setdefault(name, []).append((ours, plain))
seeks = {}
try:
    r = random.Random(1); src = D + '/src'; os.mkdir(src)
    small = []
    for i in range(o.small):
        p = f'{src}/{i}'; open(p, 'wb').write(r.randbytes(int(r.choice((300, 1500, 4000, 9000, 40000)) * r.uniform(.5, 1.5)))); small.append(p)
    big = src + '/big'
    with open(big, 'wb') as f:
        for _ in range(o.big): f.write(os.urandom(1 << 20))
    bytes_small = sum(os.path.getsize(p) for p in small)
    for run in range(o.runs):
        fresh(); out = f'{D}/out{run}'; os.mkdir(out); plain = f'{D}/plain{run}'; os.mkdir(plain)
        lines = []
        for i, p in enumerate(small):
            lines.append(f'put {p} s{i}')
            if i % o.group == o.group - 1: lines.append('commit')
        ours, text = v('batch', script('w', lines + ['info']))
        seeks['small write'] = text.splitlines()[-4:]
        t = time.perf_counter()
        for i in range(0, len(small), o.group):
            names = []
            for j in range(i, min(i + o.group, len(small))): copy(small[j], f'{plain}/s{j}'); names.append(f'{plain}/s{j}')
            for n in names: sync(n)
            sync(plain)
        note('write %d small files (%.0f MB), durable every %d' % (o.small, bytes_small / 1e6, o.group), ours, time.perf_counter() - t)
        again = plain + '/again'; os.mkdir(again)
        t = time.perf_counter()
        for i in range(0, len(small), o.group):
            for j in range(i, min(i + o.group, len(small))): copy(small[j], f'{again}/s{j}')
            syncfs(again)
        note('  the same against one syncfs per group (syncs the whole host filesystem)', ours, time.perf_counter() - t)
        shutil.rmtree(again)
        order = list(range(o.small)); r.shuffle(order)
        cold(F, S, *[f'{plain}/s{j}' for j in order])
        ours, text = v('batch', script('r', [f'get s{j} {out}/x' for j in order] + ['info']))
        seeks['small read'] = text.splitlines()[-4:]
        t = time.perf_counter()
        for j in order: copy(f'{plain}/s{j}', f'{out}/x')
        note('read them back in random order, cold', ours, time.perf_counter() - t)
        t0, _ = v('settle')
        note('  settle to the slow image afterwards', t0, None)
        cold(F, S)
        ours, text = v('batch', script('b', [f'put {big} big', 'commit', 'info']))
        seeks['big write'] = text.splitlines()[-4:]
        t = time.perf_counter(); copy(big, plain + '/big'); sync(plain + '/big'); sync(plain)
        note(f'write one {o.big} MiB file, durable', ours, time.perf_counter() - t)
        cold(F, S, plain + '/big')
        ours, _ = v('get', 'big', out + '/big')
        t = time.perf_counter(); copy(plain + '/big', out + '/big2')
        note(f'read it back, cold', ours, time.perf_counter() - t)
        assert subprocess.run(['cmp', out + '/big', big]).returncode == 0
        tiny = small[0]
        lines = []
        for i in range(200): lines += [f'put {tiny} t', 'commit']
        ours, _ = v('batch', script('c', lines))
        t = time.perf_counter()
        for i in range(200): copy(tiny, plain + '/t.new'); sync(plain + '/t.new'); os.rename(plain + '/t.new', plain + '/t'); sync(plain)
        note('replace one small file 200 times, durable each time', ours, time.perf_counter() - t)
        t0, text = v('check'); note('check everything', t0, None)
        shutil.rmtree(plain); shutil.rmtree(out)
    print(f'{o.runs} runs, median seconds; load {os.getloadavg()[0]:.0f} on {os.cpu_count()} threads; host filesystem', subprocess.run(['stat', '-f', '-c', '%T', D], capture_output=True, text=True).stdout.strip())
    for name, times in rows.items():
        a = statistics.median(t[0] for t in times)
        b = statistics.median(t[1] for t in times) if times[0][1] is not None else None
        print(f'{name}: vvafs {a:.2f}' + (f', plain {b:.2f}, ratio {a / b:.2f}' if b else ''))
    for name, text in seeks.items(): print(name + ':', *text, sep='\n  ')
    print('bench: complete')
finally: shutil.rmtree(D)
