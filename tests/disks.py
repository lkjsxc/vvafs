#!/usr/bin/env python3
"""disks.py FAST_DIR SLOW_DIR OUT_DIR PHASE...: measure vvafs on two real disks, through two ordinary files.

FAST_DIR and SLOW_DIR are new folders of this test's own, one on each disk. Images are preallocated and,
on btrfs, not copy-on-write, so that a block of the image stays at one place on the disk.
Phases, in the order they make sense:
  sustain  write small files without pause: does settling keep up?
  burst    one group larger than the whole ring: what happens when the fast image fills?
  aged     replace random files in a nearly full pool, so that the sweep hands out scattered space
  verify   check the pool that `aged` left; about one seek for each block, so it can take hours
  fill     a pool for `place` and `model`: small files spread between large ones
  model    time single reads and streams on the slow image, to test "8 ms and 180 MB/s"
  plain    write to the same places in the images without vvafs: what the disks themselves can do
  place    the same skewed reads through vvafs, a real LRU cache and no cache, on the real disks
  clean    delete both images
Every phase leaves OUT_DIR/PHASE.jsonl: device counters twice a second and each line the program printed.
Input files are read again every five seconds so that they stay in memory.
In read phases the page cache of both images is dropped twice a second. The device counters show whether
that worked. Everything runs at the lowest CPU and I/O priority and stops at --until, or when a watched
service slows down (--probe URL), or when I/O pressure on the host gets high, or when free space
falls below a --floor or a folder passes its limit. These are checked twice a second.
"""
import argparse, collections, json, os, random, re, shutil, signal, statistics, subprocess, sys, threading, time, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import witness
MiB, GiB, PAGE = 1 << 20, 1 << 30, 4096
ap = argparse.ArgumentParser(); ap.add_argument('fast'); ap.add_argument('slow'); ap.add_argument('out'); ap.add_argument('phase', nargs='+')
ap.add_argument('--tool', default=os.environ.get('VVAFS', HERE + '/../build/vvafs'))
ap.add_argument('--rival', nargs=2, action='append', default=[], metavar=('NAME', 'TOOL'), help='another build that reads the same pool, for `place`')
ap.add_argument('--fast-device', required=True, help='name under /sys/block'); ap.add_argument('--slow-device', required=True)
ap.add_argument('--until', type=float, required=True, help='Unix time at which everything stops')
ap.add_argument('--probe', help='a URL on this host whose answer time must not suffer')
ap.add_argument('--scale', type=float, default=1.0); ap.add_argument('--files', type=int, default=16000); ap.add_argument('--seeds', type=int, default=3)
ap.add_argument('--spread', type=int, default=80, help='GiB of large files between the small ones')
ap.add_argument('--inputs', help='folder for the files to store; SLOW_DIR if not given')
ap.add_argument('--floor', nargs=2, action='append', required=True, metavar=('PATH', 'GIB'), help='stop when the filesystem of PATH has less free space; repeat for each one')
ap.add_argument('--fast-limit', type=float, default=8, help='GiB that FAST_DIR may hold'); ap.add_argument('--slow-limit', type=float, default=200)
o = ap.parse_args(); o.inputs = o.inputs or o.slow
# name: fast MiB, slow GiB
PAIRS = {'big': (4096, 64), 'aged': (1024, 24), 'place': (o.files * 20500 * 21 // 100 // MiB + 2, o.spread + 4)}
stop = threading.Event(); why = []

def halt(reason):
    if not why: why.append(reason); print('STOPPING:', reason, flush=True)
    stop.set()

def held(folder):
    return sum(os.lstat(os.path.join(d, f)).st_blocks * 512 for d, _, files in os.walk(folder) for f in files)

def room(more_fast=0, more_slow=0):
    """Stop when free space or a folder's limit is reached. An unreadable path also stops the run."""
    try:
        for path, least in o.floor:
            v = os.statvfs(path); free = v.f_bavail * v.f_frsize / GiB
            more = sum(m for m, d in ((more_fast, o.fast), (more_slow, o.slow)) if os.stat(d).st_dev == os.stat(path).st_dev) / GiB
            if free - more < float(least): halt(f'{free:.0f} GiB free at {path}, {more:.0f} more wanted, floor {least}')
        for folder, more, most in ((o.fast, more_fast, o.fast_limit), (o.slow, more_slow, o.slow_limit)):
            if held(folder) + more > most * GiB: halt(f'{folder} would pass {most} GiB')
    except (OSError, ValueError) as e: halt(f'free space unknown: {e}')

def device(name):
    f = open(f'/sys/block/{name}/stat').read().split()
    return [int(f[i]) for i in (0, 2, 3, 4, 6, 7, 9)]   # reads, sectors, ms; writes, sectors, ms; busy ms

def pressure():
    return float(open('/proc/pressure/io').read().split('full avg10=')[1].split()[0])

class Watch:
    """Samples counters, drops the page cache if asked, and stops the run when someone else suffers."""
    probes = collections.deque(maxlen=6); base = None; bad = 0
    def __init__(self, phase, images, drop=False):
        self.log = open(f'{o.out}/{phase}.jsonl', 'a'); self.images, self.drop, self.child, self.done = images, drop, None, threading.Event()
        self.lock = threading.Lock(); self.fds = [os.open(p, os.O_RDONLY) for p in images]
    def __enter__(self):
        self.thread = threading.Thread(target=self.loop, daemon=True); self.thread.start(); return self
    def __exit__(self, *_): self.done.set(); self.thread.join(); self.log.close(); [os.close(f) for f in self.fds]
    def write(self, **row):
        with self.lock: self.log.write(json.dumps({'t': round(time.time(), 3), **row}) + '\n'); self.log.flush()
    def warm(self):
        """Keep the input files in the page cache: they may lie on the slow disk, and reading them must not be timed."""
        folder = f'{o.inputs}/vvafs-disks'
        for name in os.listdir(folder) if os.path.isdir(folder) else ():
            try:
                with open(f'{folder}/{name}', 'rb', 0) as f:
                    while f.read(MiB): pass
            except OSError: pass
    def loop(self):
        n = 0
        while not self.done.wait(0.5):
            n += 1
            row = {'fast': device(o.fast_device), 'slow': device(o.slow_device), 'pressure': pressure()}
            child = self.child
            if child:
                try:
                    row['at'] = [int(open(f'/proc/{child}/fdinfo/{i}').read().split()[1]) for i in (0, 1)]
                    row['rss_kib'] = int(open(f'/proc/{child}/status').read().split('VmHWM:')[1].split()[0])
                except (OSError, IndexError): pass
            if n % 10 == 0 and not self.drop: self.warm()
            if self.drop:
                for f in self.fds: os.posix_fadvise(f, 0, 0, os.POSIX_FADV_DONTNEED)
            if o.probe and n % 10 == 0:
                t = time.perf_counter()
                try: urllib.request.urlopen(o.probe, timeout=5).read()
                except Exception: pass
                Watch.probes.append(time.perf_counter() - t); row['probe'] = round(Watch.probes[-1], 4)
                if len(Watch.probes) == 6 and statistics.median(Watch.probes) > 0.25: halt('the watched service is slow')
            Watch.bad = Watch.bad + 1 if row['pressure'] > 25 else 0
            if Watch.bad > 60: halt('I/O pressure stayed above 25% for 30 s')
            room()
            if time.time() > o.until: halt('time is up')
            self.write(**row)
            if stop.is_set() and self.child:
                try: os.kill(self.child, signal.SIGTERM)
                except OSError: pass

def paths(pair): return f'{o.fast}/fast-{pair}', f'{o.slow}/slow-{pair}'

def images(pair):
    """Preallocated images, blank where a pool keeps its records and its cache map."""
    made = []
    for path, size in zip(paths(pair), (PAIRS[pair][0] * MiB, PAIRS[pair][1] * GiB)):
        new = not os.path.exists(path)
        if new: room(size if path == paths(pair)[0] else 0, size if path == paths(pair)[1] else 0)
        if stop.is_set(): raise SystemExit(1)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        if new:
            subprocess.run(['chattr', '+C', path], check=False)
            os.posix_fallocate(fd, 0, size)
        assert os.fstat(fd).st_size == size, 'an image of another size is in the way'
        os.pwrite(fd, bytes(131072 + 4096), 0); os.fsync(fd); os.close(fd); made.append(path)
        extents = subprocess.run(['filefrag', path], capture_output=True, text=True).stdout.strip().split(': ')[-1] if shutil.which('filefrag') else 'extents unknown'
        print(f'{os.path.basename(path)}: {size / GiB:.2f} GiB, {extents}', flush=True)
    return made

def run(watch, pair, *args, tool=None):
    """One vvafs process. Returns (time, line) pairs, with the start first."""
    fast, slow = paths(pair)
    with open(fast, 'r+b', 0) as f, open(slow, 'r+b', 0) as s:
        lines = [(time.time(), 'start')]
        p = subprocess.Popen([tool or o.tool, *args], stdin=f, stdout=s, stderr=subprocess.PIPE, text=True)
        watch.child = p.pid
        for line in p.stderr: lines.append((time.time(), line.strip())); watch.write(said=line.strip())
        code = p.wait(); watch.child = None; lines.append((time.time(), 'end'))
    if stop.is_set(): raise SystemExit(1)
    if code: raise SystemExit(f'vvafs {args[0]} failed: {lines[-3:]}')
    return lines

def cold(pair):
    for p in paths(pair):
        fd = os.open(p, os.O_RDONLY); os.fsync(fd); os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED); os.close(fd)

def inputs(total, low=2100, high=900000):
    """Random files of log-uniform size in memory; the same ones are stored under many names."""
    d = f'{o.inputs}/vvafs-disks'; shutil.rmtree(d, ignore_errors=True); os.mkdir(d)
    r, made = random.Random(3), []
    while sum(n for _, n in made) < total:
        n = int(low * (high / low) ** r.random()); p = f'{d}/{len(made)}'; open(p, 'wb').write(os.urandom(n)); made.append((p, n))
    subprocess.run(['sync', '-f', d], check=True); return made

def script(lines):
    p = f'{o.inputs}/vvafs-disks/script'; open(p, 'w').write('\n'.join(lines) + '\n'); return p

def grouped(files, total, group, name):
    lines, have, i, waiting = [], 0, 0, 0
    while have < total:
        p, n = files[i % len(files)]; lines.append(f'put {p} {name(i)}'); have += n; waiting += n; i += 1
        if waiting >= group: lines.append('commit'); waiting = 0
    return lines + ['commit'], have, i

def between(a, b): return [y - x for x, y in zip(a, b)]

def commits(lines, data):
    """Commit times: how long each took, and which of them contained a settle."""
    t = [a for a, line in lines if line == 'start' or line.startswith('commit')]
    gaps = sorted(between(t, t[1:])); whole = t[-1] - t[0]
    return f'{data / 1e6:.0f} MB in {whole:.0f} s = {data / 1e6 / whole:.0f} MB/s; {len(gaps)} commits, seconds each: median {statistics.median(gaps):.2f}, 90% {gaps[len(gaps) * 9 // 10]:.2f}, worst {gaps[-1]:.2f}'

def used(before, after):
    r, rs, rm, w, ws, wm, busy = between(before, after)
    return f'{r} reads {rs * 512 / 1e6:.0f} MB, {w} writes {ws * 512 / 1e6:.0f} MB, busy {busy / 1000:.0f} s'

def sustain():
    images('big'); files = inputs(GiB); total = int(24 * GiB * o.scale)
    with Watch('sustain', paths('big')) as w:
        run(w, 'big', 'format')
        lines, data, _ = grouped(files, total, 32 * MiB, lambda i: f'f{i}')
        a = device(o.slow_device); said = run(w, 'big', 'batch', script(lines + ['info'])); b = device(o.slow_device)
        print('sustain:', commits(said, data)); print('  slow device:', used(a, b)); print('  ' + '\n  '.join(l for _, l in said[-5:-1]))
        t = time.time(); run(w, 'big', 'settle'); print(f'  last settle {time.time() - t:.1f} s', flush=True)

def burst():
    images('big'); files = inputs(GiB); ring = PAIRS['big'][0] * MiB
    with Watch('burst', paths('big')) as w:
        run(w, 'big', 'format')
        lines, data, _ = grouped(files, int(1.5 * ring), 1 << 60, lambda i: f'f{i}')
        said = run(w, 'big', 'batch', script(lines + ['info'])); print('burst, one group of 1.5 rings:', commits(said, data)); print('  ' + '\n  '.join(l for _, l in said[-5:-1]))
        t = time.time(); run(w, 'big', 'settle'); print(f'  settle afterwards {time.time() - t:.1f} s', flush=True)

def aged():
    images('aged'); files = inputs(GiB); r = random.Random(5)
    with Watch('aged', paths('aged')) as w:
        run(w, 'aged', 'format')
        lines, data, count = grouped(files, 17 * GiB, 32 * MiB, lambda i: f'f{i}')
        said = run(w, 'aged', 'batch', script(lines + ['settle', 'info'])); print('aged, first fill:', commits(said, data), flush=True)
        for turn in range(3):
            lines, data, _ = grouped(r.sample(files, len(files)), int(12 * GiB * o.scale), 32 * MiB, lambda i: f'f{r.randrange(count)}')
            a = device(o.slow_device); said = run(w, 'aged', 'batch', script(lines + ['info'])); b = device(o.slow_device)
            print(f'aged, replacing random files, turn {turn + 1}:', commits(said, data)); print('  slow device:', used(a, b)); print('  ' + '\n  '.join(l for _, l in said[-5:-1]), flush=True)

def verify():
    with Watch('verify', paths('aged')) as w:
        t = time.time(); said = run(w, 'aged', 'check'); print(f'verify: {time.time() - t:.0f} s: ' + '; '.join(line for _, line in said[1:-1]), flush=True)

def fill():
    images('place'); d = f'{o.inputs}/vvafs-disks'; inputs(1); r = random.Random(7)
    sizes = [r.randrange(4096, 36000) for _ in range(o.files)]; json.dump(sizes, open(o.out + '/sizes.json', 'w'))
    big = d + '/large'; open(big, 'wb').write(os.urandom(GiB))
    with Watch('fill', paths('place')) as w:
        run(w, 'place', 'format'); took = []
        for part in range(o.spread):
            mine = range(o.files * part // o.spread, o.files * (part + 1) // o.spread); lines = []
            for n, i in enumerate(mine):
                open(f'{d}/i{i}', 'wb').write(r.randbytes(sizes[i])); lines.append(f'put {d}/i{i} n{i}')
                if n % 50 == 49: lines.append('commit')
            run(w, 'place', 'batch', script(lines + ['settle']))
            t = time.time(); run(w, 'place', 'put', big, f'large{part}'); took.append(time.time() - t)
            for i in mine: os.unlink(f'{d}/i{i}')
        took.sort(); print(f'fill: {o.spread} files of 1 GiB straight to the slow device, durable: median {GiB / 1e6 / statistics.median(took):.0f} MB/s, slowest {GiB / 1e6 / took[-1]:.0f} MB/s', flush=True)

def where():
    """The slow place and length of every small file, from the independent decoder."""
    pool = witness.Pool(None, paths('place')[1]); head = next(p for k, v, p in pool.entries(pool.root) if k == b'h')
    names, data = {}, {}
    for key, value, p in pool.entries(head):
        number = int.from_bytes(key[:8], 'big')
        if key[8] == 1: names[key[9:].decode()] = witness.word(value, 0)
        elif key[8] == 3 and number not in data: data[number] = (p[3], p[1])
    return [data[names[f'n{i}']] for i in range(o.files)]

def model():
    path = paths('place')[1]; end = max(a + n for a, n in where()); r = random.Random(11); fd = os.open(path, os.O_RDONLY)
    cold('place')
    with Watch('model', [path], drop=True) as w:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
        for span in [s for s in (1, 8, 32) if s * GiB < end] + [end / GiB]:
            for size in (4096, 20480, 65536):
                times = []
                for _ in range(300):
                    at = r.randrange(131072, int(span * GiB) - size) // PAGE * PAGE
                    t = time.perf_counter(); os.pread(fd, size, at); times.append(time.perf_counter() - t)
                    if stop.is_set(): raise SystemExit(1)
                times.sort(); print(f'model: {size // 1024} KiB at random within {span:.0f} GiB: mean {statistics.mean(times) * 1e3:.1f} ms, median {times[150] * 1e3:.1f}, 10% {times[30] * 1e3:.1f}, 90% {times[270] * 1e3:.1f}', flush=True)
                w.write(model=[span, size, times])
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
        for at in (0, end // 2, max(0, end - 2 * GiB)):
            t = time.perf_counter()
            for i in range(0, min(2 * GiB, end - at), MiB): os.pread(fd, MiB, at + i)
            print(f'model: 2 GiB in one stream at {at / GiB:.0f} GiB: {2 * GiB / 1e6 / (time.perf_counter() - t):.0f} MB/s', flush=True)

def plain():
    data = os.urandom(MiB)
    images('big')
    for path in paths('big'):
        size = min(os.path.getsize(path), 8 * GiB) // GiB; fd = os.open(path, os.O_RDWR); rates = []
        with Watch('plain', [path]):
            for part in range(size):
                t = time.perf_counter()
                for i in range(1024): os.pwrite(fd, data, part * GiB + i * MiB)
                os.fsync(fd); rates.append(GiB / 1e6 / (time.perf_counter() - t))
                if stop.is_set(): raise SystemExit(1)
        os.close(fd); print(f'plain: {size} times 1 GiB and one sync, {os.path.basename(path)}: ' + ', '.join(f'{x:.0f}' for x in rates) + ' MB/s', flush=True)

def place():
    d = f'{o.inputs}/vvafs-disks'; os.makedirs(d, exist_ok=True); fast, slow = paths('place'); places = where(); n = o.files
    out = '/dev/shm/vvafs-disks-o'; cache = f'{o.fast}/lru'
    for seed in range(o.seeds):
        r = random.Random(100 + seed); rank = list(range(n)); r.shuffle(rank)
        reads = r.choices(rank, [1 / (i + 1) ** 0.9 for i in range(n)], k=5 * n); half = len(reads) // 2
        parts = [reads[:half], list(range(n)), reads[half:]]
        def ours(tool=None):
            # A fresh ring: clear the fast image, then restart the pool from the slow one.
            with open(fast, 'r+b') as f: f.write(bytes(131072 + 4096)); f.flush(); os.fsync(f.fileno())
            run(w, 'place', 'rescue', tool=tool); cold('place')
            lines = ['info']
            for part in parts: lines += [f'get n{i} {out}' for i in part] + ['info']
            said = run(w, 'place', 'batch', script(lines), tool=tool)
            marks = [(t, line.split()) for t, line in said if line.startswith('slow reads')]
            return [m[0] for m in marks], [int(m[1][2]) for m in marks], [int(m[1][3]) for m in marks], int(marks[-1][1][-1])
        def cached(room):
            cold('place'); lru, held, free = collections.OrderedDict(), 0, []
            s = os.open(slow, os.O_RDONLY); c = os.open(cache, os.O_RDWR | os.O_CREAT, 0o600); top = 0
            t, count, size = [time.time()], [0], [0]
            for part in parts:
                k = b = 0
                for i in part:
                    at, length = places[i]
                    if i in lru: lru.move_to_end(i); data = os.pread(c, length, lru[i])
                    else:
                        data = os.pread(s, length, at); k += 1; b += length
                        if room:
                            if free: spot = free.pop()
                            else: spot = top; top += 36864
                            os.pwrite(c, data, spot); lru[i] = spot; held += (length + 4095) // PAGE * PAGE
                            while held > room: j, spot = lru.popitem(last=False); held -= (places[j][1] + 4095) // PAGE * PAGE; free.append(spot)
                    with open(out, 'wb', 0) as f: f.write(data)
                    if stop.is_set(): raise SystemExit(1)
                t.append(time.time()); count.append(count[-1] + k); size.append(size[-1] + b)
            os.close(s); os.close(c); return t, count, size, count[-1]
        with Watch('place', [fast, slow], drop=True) as w:
            seen = witness.Pool(fast, slow); ring = seen.ring + seen.small
            arms = [('vvafs', ours), ('LRU', lambda: cached(ring))] + [(name, lambda tool=tool: ours(tool)) for name, tool in o.rival]
            arms = arms[seed % len(arms):] + arms[:seed % len(arms)]
            if seed == 0: arms.append(('no fast device', lambda: cached(0)))
            for name, arm in arms:
                w.write(arm=name, seed=seed); a = device(o.slow_device); t, count, size, seeks = arm(); b = device(o.slow_device)
                modelled = seeks * 0.008 + size[-1] / 180e6
                print(f'place seed {seed}, {name}: {t[-1] - t[0]:.0f} s (before the scan {t[1] - t[0]:.0f}, scan {t[2] - t[1]:.0f}, after {t[3] - t[2]:.0f}); {count[-1]} slow reads {size[-1] / 1e6:.0f} MB, {seeks} seeks; modelled {modelled:.0f} s\n  slow device: {used(a, b)}', flush=True)
        os.path.exists(cache) and os.unlink(cache)
    os.unlink(out)

def clean():
    for pair in PAIRS:
        for p in paths(pair):
            if os.path.exists(p): os.unlink(p)
    shutil.rmtree(f'{o.inputs}/vvafs-disks', ignore_errors=True); print('clean: images deleted')

os.makedirs(o.out, exist_ok=True); os.nice(19); subprocess.run(['ionice', '-c3', '-p', str(os.getpid())], check=False)
signal.signal(signal.SIGTERM, lambda *_: halt('terminated')); signal.signal(signal.SIGHUP, lambda *_: halt('the caller went away'))
ok = []; room()
if stop.is_set(): sys.exit(1)
try:
    for phase in o.phase:
        print(f'== {phase}, {time.strftime("%H:%M:%S")}, load {os.getloadavg()[0]:.0f} on {os.cpu_count()} threads', flush=True)
        {'sustain': sustain, 'burst': burst, 'aged': aged, 'verify': verify, 'fill': fill, 'model': model, 'plain': plain, 'place': place, 'clean': clean}[phase](); ok.append(phase)
        if stop.is_set(): break
finally:
    shutil.rmtree(f'{o.inputs}/vvafs-disks', ignore_errors=True)
    print(f'disks: {"complete" if ok == o.phase else "partial"}, phases done: {" ".join(ok) or "none"}' + (f'; {why[0]}' if why else ''), flush=True)
sys.exit(ok != o.phase)
