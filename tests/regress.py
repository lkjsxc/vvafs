#!/usr/bin/env python3
"""Bugs an independent review found in the first version, each as the shortest sequence that showed it,
and cases that seeded bugs once slipped through.

stale    a cached copy of a node with older locations must not steer a settle or a sweep
trailer  a damaged location trailer in the SSD copy of a node costs a read of the HDD copy, no more
full     whatever fills the slow device, deleting makes room again
reads    reading files never blocks a later change, nor makes it wait for a settle
eio      one failed read, write or sync loses no acknowledged file, and nothing is written after a failed sync
record   the settled commit is still found when the SSD's record of it is lost
nodes    a group whose nodes do not fit in the ring is refused and harms nothing older
midway   a failed read or write while a settle is under way, with commits before and after it, loses nothing
hot      much-read files in the ring cost a full pool no delete and a large group no room
single   one small commit per process does not let the ring fill up
stream   many commits, some refused, while settles and sweeps are always half done
start    format or rescue killed at any write leaves a pool that opens, or one that can be started again
"""
import concurrent.futures, os, random, shutil, struct, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.environ.get('VVAFS', HERE + '/build/vvafs')
AREA, PAGE = 131072, 4096
def word(b, at): return struct.unpack_from('<Q', b, at)[0]
class Pool:
    def __init__(self, base, slow=32 << 20):
        self.base = base; self.fast, self.slow = base + '/fast', base + '/slow'
        self.blank(self.fast, 2 << 20); self.blank(self.slow, slow)
        room = (512 * 32 + 64 + 4095) // 4096 * 4096
        self.front = AREA + room + ((2 << 20) - AREA - room) // PAGE // 10 * PAGE; self.ring = ((2 << 20) - self.front) // PAGE * PAGE
        self.ok('format')
    def blank(self, path, size):
        with open(path, 'wb') as f: f.truncate(size)
    def run(self, *args, inject=()):
        with open(self.fast, 'r+b') as f, open(self.slow, 'r+b') as s:
            r = subprocess.run([*inject, TOOL, *args], stdin=f, stdout=s, stderr=subprocess.PIPE)
        return r.returncode, r.stderr.decode(errors='replace').strip()
    def ok(self, *args, **k):
        code, said = self.run(*args, **k)
        assert code == 0, f'{args}: {said[-300:]}'
        return said
    def lines(self, lines, verb='batch', **k):
        open(self.base + '/script', 'w').write('\n'.join(lines) + '\n')
        return self.run(verb, self.base + '/script', **k)
    def all(self, lines):
        code, said = self.lines(lines); assert code == 0, said[-300:]
    def file(self, name, size):
        path = f'{self.base}/{name}'; open(path, 'wb').write(random.Random(name).randbytes(size)); return path
    def same(self, path, source):
        self.ok('get', path, self.base + '/out')
        assert open(self.base + '/out', 'rb').read() == open(source, 'rb').read(), f'WRONG DATA in {path}'
    def record(self, which):
        with open(getattr(self, which), 'rb') as f: b = f.read(AREA)
        return max((b[i * PAGE:i * PAGE + 512] for i in range(32) if b[i * PAGE:i * PAGE + 6] == b'VVAFS '), key=lambda r: word(r, 64))
    def flip(self, which, at):
        with open(getattr(self, which), 'r+b') as f: f.seek(at); b = f.read(1); f.seek(at); f.write(bytes([b[0] ^ 1]))
    def lose_fast(self): self.blank(self.fast, 2 << 20); self.ok('rescue')

def stale(base):
    p = Pool(base); small = [p.file(f's{i}', 2000) for i in range(17)]; out = base + '/o'
    big, passing = p.file('big', 1650000), p.file('passing', 1048576 + 12000)
    p.all([f'put {small[i]} f{i:02d}' for i in range(14)] + ['mkdir d', f'put {small[16]} d/x', f'put {big} big']); p.ok('settle')
    p.all([f'get big {out}', f'get big {out}']); p.ok('get', 'f00', out)
    p.all(['mv d/x d/y', 'commit', 'settle', 'sweep'] + [f'put {passing} tmp', 'commit', 'rm tmp', 'commit'] * 4 + ['mv d/y d/x', 'commit'])
    p.ok('settle'); p.ok('sweep'); p.ok('check'); p.same('d/x', small[16])
    p.lose_fast(); p.ok('check'); p.same('d/x', small[16]); p.same('f12', small[12])
def trailer(base):
    p = Pool(base); x = p.file('x', 3000); p.ok('put', x, 'x'); p.ok('settle')
    r = p.record('fast'); length, fast = word(r, 120), word(r, 128); at = p.front + fast % p.ring
    kept = open(p.fast, 'rb').read()
    for byte in range(length):
        open(p.fast, 'wb').write(kept); p.flip('fast', at + byte)
        p.same('x', x)
    p.ok('settle'); p.ok('check')
    # Damaged locations must not travel into a later commit through a snapshot nobody touches.
    p = Pool(base); y = p.file('y', 3000); p.ok('put', x, 'x'); p.ok('snap', 's'); p.ok('put', y, 'x'); p.ok('settle')
    r = p.record('fast'); length, fast = word(r, 120), word(r, 128); at = p.front + fast % p.ring
    kept, below = open(p.fast, 'rb').read(), open(p.slow, 'rb').read()
    named = int.from_bytes(kept[at:at + 3], 'little'); assert 8 <= named < length, (named, length)
    for byte in range(named, length):
        open(p.fast, 'wb').write(kept); open(p.slow, 'wb').write(below); p.flip('fast', at + byte)
        p.ok('put', x, 'z'); p.ok('settle'); p.lose_fast(); p.ok('check'); p.same('@s/x', x); p.same('x', y)
def full(base):
    for shape in ('files', 'renames', 'snapshots'):
        p = Pool(base, 8 << 20); x, big = p.file('x', 2048), p.file('big', 1100000); bigs = made = 0
        while p.run('put', big, f'big{bigs}')[0] == 0: bigs += 1
        while True:
            code, said = p.lines([f'put {x} s{made + j:04d}' for j in range(25)])
            if code: assert 'no space' in said, said; break
            made += 25
        for i in range(60):
            if shape == 'renames': code, said = p.run('mv', *(('s0001', 'zz') if i % 2 == 0 else ('zz', 's0001')))
            elif shape == 'snapshots':
                code, said = p.run('snap', f'n{i}')
                if not code: code, said = p.run('rm', f's{i:04d}')
            else: break
            assert code == 0 or 'no space' in said, said
        if shape == 'snapshots':
            for line in p.ok('snaps').splitlines(): p.ok('unsnap', line.split()[-1])
        for i in range(bigs): p.ok('rm', f'big{i}')
        p.ok('settle'); p.ok('sweep'); p.ok('put', big, 'again'); p.ok('check'); p.same('again', big)
        for i in range(60, made): p.ok('rm', f's{i:04d}')
        p.lose_fast(); p.ok('check')
def reads(base):
    p = Pool(base); out = base + '/o'; small = p.file('sm', 100)
    big = [p.file(f'c{i}', 1048576 + k) for i, k in enumerate((0, 32768, 16384, 8192, 4096, 4096, 4096, 4096))]
    p.all([f'put {f} b{i}' for i, f in enumerate(big)]); p.ok('settle'); p.ok('put', small, 'first')
    for i in range(8): p.all([f'get b{i} {out}'] * 2)
    p.ok('put', small, 'new'); p.ok('mkdir', 'd'); p.ok('rm', 'b0'); p.ok('check')
    # The same inside one process, where the ring's head is not read back from the saved map.
    p.ok('settle')
    code, said = p.lines([f'put {small} again', 'commit'] + [f'get b{i} {out}' for i in range(1, 8) for _ in 'abc'] + [f'put {small} last', 'commit', 'info'])
    assert code == 0 and ' settles 0 ' in said, f'reading forced a settle: {said[-300:]}'
    p.ok('check'); p.same('last', small)
def eio(base):
    inject = lambda call, which, n: (HERE + '/build/inject', call, '/' + which, str(n))
    for which in ('fast', 'slow'):
        for call in ('fsync', 'write', 'read'):
            for n in range(1, 40):
                p = Pool(base); one, two, big = p.file('one', 60000), p.file('two', 60000), p.file('big', 1100000)
                p.ok('put', one, 'base')
                lines = [f'put {one} new', 'settle', f'get nothing {base}/o', f'put {two} other', f'put {big} big', 'rm base', f'put {big} big2', 'settle']
                code, said = p.lines(lines, 'each', inject=inject(call, which, n))
                if 'injected' not in said: break
                failed = {l.split(': ')[1] for l in said.splitlines() if l.startswith('failed: ')}
                if 'vvafs: ' in said and not failed: failed = set(lines)
                want = {}
                for line, name, source in ((lines[0], 'new', one), (lines[3], 'other', two), (lines[4], 'big', big), (lines[6], 'big2', big)):
                    if line not in failed: want[name] = source
                p.ok('check')
                for name, source in want.items(): p.same(name, source)
                # A failed `rm` may or may not have become durable; anything else must not touch `base`.
                if lines[5] in failed and p.run('get', 'base', base + '/o')[0] == 0: p.same('base', one)
                p.lose_fast(); p.ok('check')
            assert n > 1, f'{call} on {which} was never injected'
def record(base):
    p = Pool(base); big, small = p.file('big', 1900000), p.file('small', 60000)
    p.ok('put', big, 'big'); p.ok('put', small, 'base'); p.ok('settle')
    p.all([f'get big {base}/o'] * 3)
    slot = word(p.record('fast'), 64) % 16
    p.flip('fast', slot * PAGE + 100); p.flip('fast', (slot + 16) * PAGE + 100)
    p.ok('check'); p.same('base', small); p.ok('put', small, 'more'); p.ok('check'); p.same('big', big)
def nodes(base):
    p = Pool(base); x, data = p.file('x', 2000), p.file('data', 60000)
    p.ok('put', data, 'base')
    code, said = p.lines([f'put {x} n{i:04d}' for i in range(1200)])
    assert code == 1 and 'full of unsettled' in said, (code, said[-200:])
    p.ok('check'); p.same('base', data)
    assert p.run('get', 'n0000', base + '/o')[0] == 1, 'part of a refused group is visible'
    p.ok('put', data, 'after'); p.ok('settle'); p.ok('check'); p.same('after', data); p.same('base', data)
def midway(base):
    inject = lambda call, which, n: (HERE + '/build/inject', call, '/' + which, str(n))
    for which, call, step in (('fast', 'write', 9), ('slow', 'write', 5), ('fast', 'read', 5)):
        for n in range(1, 999, step):
            p = Pool(base, 12 << 20); files = [p.file(f'f{i}', 40000 + 9000 * (i % 5)) for i in range(40)]
            lines = [f'put {f} t{i % 9}' for i, f in enumerate(files)]
            code, said = p.lines(lines, 'each', inject=inject(call, which, n))
            if 'injected' not in said: break
            failed = [l for l in said.splitlines() if l.startswith('failed: ')]
            if code and not failed: failed = [f'failed: {line}:' for line in lines]  # it did not even open
            # A failed commit may or may not have become durable, so its file may hold either version.
            want = {}
            for i, f in enumerate(files):
                if any(line.startswith(f'failed: {lines[i]}:') for line in failed): want.setdefault(f't{i % 9}', []).append(f)
                else: want[f't{i % 9}'] = [None, f]
            def whole():
                p.ok('check')
                for name, sources in want.items():
                    if sources[0] is not None: continue
                    p.ok('get', name, base + '/o'); got = open(base + '/o', 'rb').read()
                    assert any(got == open(f, 'rb').read() for f in sources[1:]), f'WRONG DATA in {name}, {call} {n} on {which}'
            whole(); p.ok('sweep'); p.ok('put', files[0], 'more'); p.lose_fast(); whole()
        assert n > 1, f'{call} on {which} was never injected'
def hot(base):
    out = base + '/o'; p = Pool(base, 8 << 20); x = p.file('x', 1500); big = p.file('big', 1100000); mid = p.file('mid', 131072)
    p.all([f'put {x} x{i}' for i in range(300)] + [line for i in range(4) for line in ('commit', f'put {big} big{i}')]); p.ok('settle')
    def pack(source, name):
        n = 0
        while p.run('put', source, f'{name}{n}')[0] == 0: n += 1
        return n
    mids = pack(mid, 'mid'); p.ok('settle'); p.ok('sweep')
    for size in (900000, 500000, 300000, 150000, 70000, 30000, 9000, 3000): pack(p.file(f's{size}', size), f'h{size}-')
    p.ok('settle'); p.ok('sweep'); last = [f'get mid{i} {out}' for i in range(max(0, mids - 12), mids)]
    p.all([line for line in last for _ in 'abc'])
    for _ in range(8): p.all(last)
    for i in range(60): p.ok('rm', f'x{i}')
    p.ok('check')
    p = Pool(base); y = p.file('y', 2000); p.all([f'put {p.file(f"m{i}", 131072)} m{i}' for i in range(12)]); p.ok('settle')
    for _ in range(6): p.all([f'get m{i} {out}' for i in range(12)])
    for turn in range(4): p.all([f'put {y} g{turn}-{i}' for i in range(400)])
    p.ok('check')
def single(base):
    p = Pool(base); x = p.file('x', 7000); most = 0
    for i in range(400):
        p.ok('put', x, f'x{i % 50}'); said = p.ok('info')
        most = max(most, int(said.split('unsettled ')[1].split()[0]) / p.ring)
    assert most < 0.75, f'{most:.0%} of the ring was unsettled'
    p.ok('check')
def stream(base):
    for seed in range(3):
        r = random.Random(seed); p = Pool(base, 9 << 20)
        small = [p.file(f's{i}', 1500 + i) for i in range(500)]; files = [p.file(f'f{seed}-{i}', r.randrange(3000, 90000)) for i in range(60)]
        p.all(['mkdir d'] + [line for i, f in enumerate(small) for line in [f'put {f} d/{i}'] + ['commit'] * (i % 50 == 49)])
        want = {f'd/{i}': f for i, f in enumerate(small)}; paused = steps = 0
        for turn in range(4):
            lines = []
            for i in range(180):
                f = r.choice(files); name = f't{r.randrange(40)}'; lines.append(f'put {f} {name}'); want[name] = f
                if i % 3 == 0: lines.append(f'put {f} missing/x')
                if i % 5 == 0: k = r.randrange(500); lines.append(f'put {small[-1]} d/{k}'); want[f'd/{k}'] = small[-1]
            code, said = p.lines(lines + ['info'], 'each')
            assert said.count('failed: ') == 60, said[-300:]
            paused += int(said.split('pauses ')[1].split()[0]); steps += int(said.split('steps ')[1].split()[0])
            for lost in (False, True)[:1 + (turn == 3)]:
                if lost: p.ok('settle'); p.lose_fast()
                p.ok('check')
                p.all([f'get {name} {base}/o{i}' for i, name in enumerate(want)])
                for i, (name, f) in enumerate(want.items()): assert open(f'{base}/o{i}', 'rb').read() == open(f, 'rb').read(), f'WRONG DATA in {name}'
        assert paused >= 20 and steps >= 20, f'only {paused} paused sweeps and {steps} parts of settles'
def start(base):
    p = Pool(base); x = p.file('x', 60000); p.ok('put', x, 'x'); p.ok('settle'); below = open(p.slow, 'rb').read()
    for verb in ('format', 'rescue'):
        for n in range(1, 200):
            p.blank(p.fast, 2 << 20); p.blank(p.slow, 32 << 20)
            if verb == 'rescue': open(p.slow, 'wb').write(below)
            code, said = p.run(verb, inject=(HERE + '/build/trace', '-k', str(n), base + '/log'))
            if code == 0: break
            assert code == 137, said
            if p.run('info')[0]:
                if verb == 'format': p.blank(p.fast, 2 << 20); p.blank(p.slow, 32 << 20)
                p.ok(verb)
            p.ok('check')
            if verb == 'rescue': p.same('x', x)
            p.ok('put', x, 'more'); p.ok('settle'); p.ok('check'); p.same('more', x)
        assert 1 < n < 199, f'{verb}: {n}'

def one(name):
    base = tempfile.mkdtemp(prefix='vvafs-regress-')
    try: globals()[name](base); return ''
    except Exception as e: return str(e) if isinstance(e, AssertionError) and str(e) else repr(e)
    finally: shutil.rmtree(base)

def main():
    jobs = 4
    if '--jobs' in sys.argv: at = sys.argv.index('--jobs'); jobs = int(sys.argv[at + 1]); del sys.argv[at:at + 2]
    if not os.path.exists(HERE + '/build/inject'):     subprocess.run(['cc', '-O2', HERE + '/tests/inject.c', '-o', HERE + '/build/inject'], check=True)
    if not os.path.exists(HERE + '/build/trace'):     subprocess.run(['cc', '-O2', HERE + '/tests/trace.c', '-o', HERE + '/build/trace'], check=True)
    parts = [stale, trailer, full, reads, eio, record, nodes, midway, hot, single, stream, start]
    chosen = [f for f in parts if not sys.argv[1:] or f.__name__ in sys.argv[1:]]; bad = 0
    with concurrent.futures.ProcessPoolExecutor(jobs) as pool:
        for part, complaint in zip(chosen, pool.map(one, [part.__name__ for part in chosen])):
            print(f'FAILED {part.__name__}: {complaint}' if complaint else f'ok     {part.__name__}', flush=True); bad += bool(complaint)
    print(f'regress: {len(chosen)}/{len(parts)} run, {bad} failed, {"complete" if len(chosen) == len(parts) else "partial"}')
    return 1 if bad else 0
sys.exit(main())
