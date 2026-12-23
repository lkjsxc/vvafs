#!/usr/bin/env python3
"""Crash and corruption tests for vvafs, over a recorded trace of the real program.

crash:  after every write and sync, build the images a power cut could leave: synced writes are
        kept, any later write may be kept, lost or torn at 512-byte sectors. Each image must open
        to a commit no older than the last acknowledged one, hold exactly that commit's files, and
        then accept, settle and sweep more work. After an event on the slow device, the slow image
        alone must also give back a whole commit, no older than the last one settled.
twice:  after every sixth event, kill the process, let a second one work on what the host still shows, then cut the power.
kill:   really kill the process as it enters every write.
flip:   change bits in the final images. Every answer must be the right bytes or a refusal. One bit
        in a record, or anywhere on the SSD of a settled pool, must not cost even a refusal.
mix:    swap in older images of one device. A fast image from since the last settle carries nothing
        that shows its age, so it may open, but only as a whole earlier commit. Any older image of
        either device must be refused when the pool is opened, before a file is asked for.

Prints one summary line per part; exits 1 on any violation, or if a part did not cover its plan.
"""
import argparse, concurrent.futures, os, random, shutil, struct, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.environ.get('VVAFS', HERE + '/build/vvafs')
TRACE = HERE + '/build/trace'
SECTOR = 512
FAST, SLOW = 2 << 20, 7 << 20
STREAM = 60


def content(seed, size):
    return random.Random(seed).randbytes(size)


def workload(base):
    """Commit groups as (command lines, change to the model). None marks lines without a commit."""
    files = {}
    def host(size):
        path = f'{base}/in{len(files)}'
        files[path] = content(len(files), size)
        open(path, 'wb').write(files[path])
        return path
    a, b, c, d, big, e = (host(n) for n in (100, 5000, 70000, 200000, 1300000, 2048))
    small = [host(700 + 311 * i) for i in range(12)]
    leaves = [host(1900 + i) for i in range(70)]
    groups = [
        ([f'put {a} a'], None), (['mkdir d', f'put {b} d/b', f'put {c} d/c'], None),
        (['snap one'], None), ([f'put {c} a', 'rm d/b'], None),
        ('settle',), ([f'put {big} big'], None), (['mv d/c moved', f'put {e} d/e'], None),
        (f'get big {base}/scratch',), (f'get big {base}/scratch',), (f'get @one/d/c {base}/scratch',),
        ([f'put {p} d/s{i}' for i, p in enumerate(small)], None), (['snap two', f'put {d} a'], None),
        ([f'put {d} big'], None), ('settle',), (['unsnap one', 'rm moved'], None), ('sweep',),
        ([f'put {big} again'], None), (f'get a {base}/scratch',), (['rm d/s3', 'mv d/s4 d/s5', 'mkdir d/n'], None),
        ([f'put {c} d/n/c', f'put {a} a'], None),
    ]
    # Commits that arrive while a settle and a sweep are under way, in a slow image that gets full.
    groups.append((['rm big', 'mkdir l'] + [f'put {p} l/{i}' for i, p in enumerate(leaves)], None))
    for i in range(STREAM):
        p = host(40000 + 9000 * (i % 5))
        groups.append(([f'put {p} t{i % 12}'], None))
        if i == STREAM // 3:
            # Read copies in the ring, then read a large file from the slow device until it takes their
            # place: those read before are written again. A commit never does that, so the stream alone would not.
            groups.append(('settle',))
            groups += [(f'get {name} {base}/scratch',) for name in [f'l/{k}' for k in range(20)] + [f't{k}' for k in range(4)] + ['again'] * 3]
        if i == STREAM // 2: groups.append((['snap three', 'rm again'], None))
    return files, groups


class Model:
    def __init__(self): self.now, self.snaps = {}, {}
    def copy(self):
        m = Model(); m.now = dict(self.now); m.snaps = {k: dict(v) for k, v in self.snaps.items()}; return m
    def apply(self, line, files):
        w = line.split(' ')
        if w[0] == 'put': self.now[w[2]] = files[w[1]]
        elif w[0] == 'mkdir': self.now[w[1]] = None
        elif w[0] == 'rm': del self.now[w[1]]
        elif w[0] == 'mv': self.now[w[2]] = self.now.pop(w[1])
        elif w[0] == 'snap': self.snaps[w[1]] = dict(self.now)
        elif w[0] == 'unsnap': del self.snaps[w[1]]
        else: raise ValueError(line)


def parse(path):
    data, at, out = open(path, 'rb').read(), 0, []
    while at < len(data):
        tag, (n,) = chr(data[at]), struct.unpack_from('<I', data, at + 1)
        name = data[at + 5:at + 5 + n].decode()
        offset, length = struct.unpack_from('<QQ', data, at + 5 + n)
        at += 21 + n
        out.append((tag, name, offset, data[at:at + length]))
        at += length
    return out


def run(fast, slow, args, trace=None, text=None):
    command = [TOOL] + args
    if trace: command = [TRACE] + trace + command
    with open(fast, 'r+b') as f, open(slow, 'r+b') as s, open(text, 'wb') as t:
        return subprocess.run(command, stdin=f, stdout=s, stderr=t).returncode


def record(base):
    """Run the workload once under the tracer. Returns blank-to-final events and models by epoch."""
    fast, slow, text = base + '/fast', base + '/slow', base + '/text'
    for path, size in ((fast, FAST), (slow, SLOW)):
        with open(path, 'wb') as f: f.truncate(size)
    assert run(fast, slow, ['format'], text=text) == 0, open(text).read()
    start = open(fast, 'rb').read(), open(slow, 'rb').read()
    files, groups = workload(base)
    lines = []
    for g in groups:
        if len(g) == 1: lines += ['commit', g[0]] if ' ' in g[0] else [g[0]]
        else: lines += g[0] + ['commit']
    script = base + '/script'
    open(script, 'w').write('\n'.join(lines + ['info']) + '\n')
    code = run(fast, slow, ['batch', script], trace=[base + '/log'], text=text)
    assert code == 0, (code, open(text).read())
    model, states, acked = Model(), [Model()], 0
    for g in groups:
        if len(g) == 1: continue
        for line in g[0]: model.apply(line, files)
        states.append(model.copy())
    names = {os.path.realpath(fast): 'fast', os.path.realpath(slow): 'slow', os.path.realpath(text): 'text'}
    events = [(t, names[n], o, d) for t, n, o, d in parse(base + '/log') if n in names]
    acks = [int(d.split()[1]) for t, n, o, d in events if n == 'text' and d.startswith(b'commit ')]
    assert len(acks) == len(states) - 1, (acks, len(states))
    met = during(events, acks)
    counts = [l for l in open(text).read().splitlines() if 'steps' in l][-1]
    print(f'workload: {met[0]} commits during a settle, {met[1]} settles; ' + counts)
    if not FIRST:
        assert met[0] >= 10, 'too few commits came between two parts of a settle'
        assert int(counts.split('renewed ')[1].split()[0]) >= 5, 'too few cached copies were written again'
    return start, events, dict(zip(acks, states[1:])), files, script


def during(events, acks):
    """Commits acknowledged after the slow device got part of a settle and before its record; settles."""
    count = settles = since = 0; parts = record = False
    for tag, name, offset, data in events:
        if name == 'text' and data.startswith(b'commit '): since += parts
        elif name == 'slow' and tag == 'S': parts, record = not record, False
        elif name == 'slow' and data[:8] == b'VVAFS 3\n' and not record: count += since; settles += 1; since, record = 0, True
    return count, settles


def verify(fast, slow, base, models, floor, ceiling, more, alone=False):
    """Open an image pair and compare everything in it with the model. Returns a complaint or None.
    With `alone` the fast image is lost: a blank one takes its place, and `rescue` adds one commit."""
    text, script = base + '/text', base + '/check'
    if alone:
        with open(fast, 'wb') as f: f.truncate(FAST)
        if run(fast, slow, ['rescue'], text=text): return 'not rescued: ' + open(text).read().strip()
    code = run(fast, slow, ['info'], text=text)
    said = open(text).read()
    if code: return 'refused: ' + said.strip()
    epoch = int(said.split('epoch ')[1].split()[0]) - alone
    if epoch < floor: return f'opened at commit {epoch}, after {floor} was acknowledged'
    if epoch > ceiling: return f'opened at commit {epoch}, which nothing wrote'
    known = [e for e in models if e <= epoch]
    model = models[max(known)] if known else Model()
    wanted, lines = {}, ['check']
    def want(path, data):
        out = f'{base}/o{len(wanted)}'; wanted[out] = (path, data); lines.append(f'get {path} {out}')
    for path, data in model.now.items():
        if data is not None: want(path, data)
    for name, state in model.snaps.items():
        for path, data in state.items():
            if data is not None: want(f'@{name}/{path}', data)
    if more:
        fresh = base + '/fresh'
        data = content(epoch, 90000)
        open(fresh, 'wb').write(data)
        lines += [f'put {fresh} fresh', 'commit', 'settle', 'sweep', f'put {fresh} fresh2', 'commit', 'check']
        for path, old in list(model.now.items()):
            if old is not None: want(path, old)
        want('fresh', data); want('fresh2', data)
    open(script, 'w').write('\n'.join(lines) + '\n')
    code = run(fast, slow, ['batch', script], text=text)
    said = open(text).read()
    if code: return f'commit {epoch}: ' + said.strip()[-300:]
    files = sum(d is not None for d in model.now.values()) + sum(d is not None for s in model.snaps.values() for d in s.values())
    counted = int(said.split(' files')[0].split()[-1])
    if counted != files: return f'commit {epoch}: {counted} files, not {files}'
    for out, (path, data) in wanted.items():
        if open(out, 'rb').read() != data: return f'commit {epoch}: WRONG DATA in {path}'
        os.unlink(out)
    return None


def tear(data, keep):
    """Which sectors of a write reached the medium, as (offset, bytes) pieces."""
    return [(i, data[i:i + SECTOR]) for i in range(0, len(data), SECTOR) if keep(i // SECTOR)]


def crash_cases(events, seed, extra):
    """Yield (event index, name, pieces) where pieces are the unsynced writes that survive."""
    rng = random.Random(seed)
    pending = []
    seen_ack = None
    for i, (tag, name, offset, data) in enumerate(events):
        if tag == 'S': pending = [p for p in pending if p[0] != name]
        elif name != 'text': pending.append((name, offset, data))
        whole = lambda ps: [p for p in ps]
        yield i, 'none', []
        if not pending: continue
        yield i, 'all', whole(pending)
        last = pending[-1]
        sectors = (len(last[2]) + SECTOR - 1) // SECTOR
        if len(pending) > 1:
            yield i, 'only-last', [last]
            drop = rng.randrange(len(pending))
            yield i, 'drop-one', pending[:drop] + pending[drop + 1:]
        if sectors > 1:
            cut = rng.randrange(1, sectors)
            yield i, 'torn-front', pending[:-1] + [(last[0], last[1] + o, d) for o, d in tear(last[2], lambda s: s < cut)]
            yield i, 'torn-back', pending[:-1] + [(last[0], last[1] + o, d) for o, d in tear(last[2], lambda s: s >= cut)]
        for k in range(extra):
            pieces = []
            for n, o, d in pending:
                mode = rng.randrange(3)
                if mode == 0: pieces.append((n, o, d))
                elif mode == 1:
                    pieces += [(n, o + x, y) for x, y in tear(d, lambda s: rng.random() < 0.5)]
            yield i, f'random-{k}', pieces


def worker_dir():
    path = tempfile.mkdtemp(prefix='w', dir=ROOT)
    return path


def crash_chunk(job):
    start, events, models, cases = job
    base = worker_dir()
    fast, slow = bytearray(start[0]), bytearray(start[1])
    disk = {'fast': fast, 'slow': slow}
    done, bad, at, held, alone = 0, [], -1, [], 0
    floor = ceiling = START_EPOCH
    low = max(newest_epoch(start[1]), 0)
    for index, label, pieces in cases:
        while at < index:
            at += 1
            tag, name, offset, data = events[at]
            if name == 'text':
                if data.startswith(b'commit '): floor = int(data.split()[1])
            elif tag == 'S':
                for n, o, d in held:
                    if n == name: disk[n][o:o + len(d)] = d
                held = [h for h in held if h[0] != name]
                if name == 'slow': low = newest_epoch(disk['slow'])
            else:
                held.append((name, offset, data))
                if name == 'fast' and data[:8] == b'VVAFS 3\n': ceiling = max(ceiling, struct.unpack_from('<Q', data, 64)[0])
                if name == 'slow' and data[:8] == b'VVAFS 3\n': ceiling = max(ceiling, struct.unpack_from('<Q', data, 64)[0])
        images = {n: bytearray(b) for n, b in disk.items()}
        for n, o, d in pieces: images[n][o:o + len(d)] = d
        paths = {n: f'{base}/{n}' for n in images}
        for n, b in images.items(): open(paths[n], 'wb').write(b)
        complaint = verify(paths['fast'], paths['slow'], base, models, floor, ceiling, True)
        done += 1
        if complaint: bad.append(f'event {index} {label}: {complaint}')
        if events[index][1] == 'slow':
            open(paths['slow'], 'wb').write(images['slow'])
            complaint = verify(paths['fast'], paths['slow'], base, models, low, ceiling, True, alone=True)
            alone += 1
            if complaint: bad.append(f'event {index} {label}, slow image alone: {complaint}')
    shutil.rmtree(base)
    return done, bad, {'slow image alone': alone}


def twice_one(job):
    """Process killed after event `index`; a second process runs on the visible images; then power is
    lost with any of either process's unsynced writes missing."""
    index, start, events, models, seed, extra = job
    base = worker_dir()
    durable = {'fast': bytearray(start[0]), 'slow': bytearray(start[1])}
    held, floor = [], START_EPOCH
    for tag, name, offset, data in events[:index + 1]:
        if name == 'text':
            if data.startswith(b'commit '): floor = int(data.split()[1])
        elif tag == 'S':
            for n, o, d in held:
                if n == name: durable[n][o:o + len(d)] = d
            held = [h for h in held if h[0] != name]
        else: held.append((name, offset, data))
    seen = {n: bytearray(b) for n, b in durable.items()}
    for n, o, d in held: seen[n][o:o + len(d)] = d
    paths = {n: f'{base}/{n}' for n in seen}
    for n, b in seen.items(): open(paths[n], 'wb').write(b)
    fresh, script = base + '/second', base + '/script2'
    data = content(index, 60000)
    open(fresh, 'wb').write(data)
    # `info` may finish an interrupted settle, so it belongs inside the traced run.
    lines = ['info', 'sweep', f'put {fresh} second', 'commit', f'put {fresh} second2', 'commit', 'settle', 'sweep', f'put {fresh} second3', 'commit']
    open(script, 'w').write('\n'.join(lines) + '\n')
    code = run(paths['fast'], paths['slow'], ['batch', script], trace=[base + '/log2'], text=base + '/text')
    if code: return 1, [f'event {index}: the second process failed: ' + open(base + '/text').read()[-200:]]
    names = {os.path.realpath(p): n for n, p in paths.items()} | {os.path.realpath(base + '/text'): 'text'}
    after = [(t, names[n], o, d) for t, n, o, d in parse(base + '/log2') if n in names]
    begun = int(open(base + '/text').read().split('epoch ')[1].split()[0])
    known = [e for e in models if e <= begun]
    state = (models[max(known)] if known else Model()).copy()
    later = dict(models)
    acks = [int(d.split()[1]) for t, n, o, d in after if n == 'text' and d.startswith(b'commit ')]
    for e in [e for e in later if e > begun]: del later[e]
    for i, e in enumerate(acks):
        state.now['second' + ('' if i == 0 else str(i + 1))] = data
        later[e] = state.copy()
    rng = random.Random(seed * 1000003 + index)
    done, bad = 0, []
    for i, (tag, name, offset, data) in enumerate(after):
        if name == 'text':
            if data.startswith(b'commit '): floor = int(data.split()[1])
            continue
        if tag == 'S':
            for n, o, d in held:
                if n == name: durable[n][o:o + len(d)] = d
            held = [h for h in held if h[0] != name]
        else: held.append((name, offset, data))
        for k in range(extra):
            keep = [h for h in held if rng.random() < 0.5] if k else held[len(held) - 1:]
            images = {n: bytearray(b) for n, b in durable.items()}
            for n, o, d in keep: images[n][o:o + len(d)] = d
            for n, b in images.items(): open(paths[n], 'wb').write(b)
            complaint = verify(paths['fast'], paths['slow'], base, later, floor, 1 << 40, False)
            done += 1
            if complaint: bad.append(f'killed at {index}, cut at {i}.{k}: {complaint}')
    shutil.rmtree(base)
    return 1, bad, {'images': done}


def kill_one(job):
    n, start, models, script, floors, top = job
    base = worker_dir()
    fast, slow = base + '/fast', base + '/slow'
    open(fast, 'wb').write(start[0]); open(slow, 'wb').write(start[1])
    run(fast, slow, ['batch', script], trace=['-k', str(n), base + '/log'], text=base + '/text')
    acked = [int(l.split()[1]) for l in open(base + '/text') if l.startswith('commit ')]
    complaint = verify(fast, slow, base, models, acked[-1] if acked else START_EPOCH, top, True)
    shutil.rmtree(base)
    return 1, [f'kill at write {n}: {complaint}'] if complaint else []


def flip_chunk(job):
    images, model, epoch, strict, cases = job
    base = worker_dir()
    tally = {'intact': 0, 'refused whole': 0, 'refused some files': 0}
    bad = []
    paths = {n: f'{base}/{n}' for n in images}
    lines, wanted = ['check'], []
    for prefix, state in [('', model.now)] + [(f'@{s}/', st) for s, st in model.snaps.items()]:
        for path, data in state.items():
            if data is not None:
                out = f'{base}/o{len(wanted)}'
                wanted.append((prefix + path, out, data)); lines.append(f'get {prefix + path} {out}')
    script = base + '/script'
    open(script, 'w').write('\n'.join(lines) + '\n')
    for case in cases:
        for n, b in images.items():
            damaged = bytearray(b)
            for name, byte, bit in case:
                if name == n: damaged[byte] ^= 1 << bit
            open(paths[n], 'wb').write(damaged)
        for _, out, _ in wanted:
            if os.path.exists(out): os.unlink(out)
        code = run(paths['fast'], paths['slow'], ['info'], text=base + '/text')
        said = open(base + '/text').read()
        if code > 1: bad.append(f'{case[:3]}: exit {code}: {said[-200:]}'); continue
        if code:
            tally['refused whole'] += 1
            if strict: bad.append(f'{case[:3]}: refused: {said[-200:]}')
            continue
        seen = int(said.split('epoch ')[1].split()[0])
        if seen != epoch: bad.append(f'{case[:3]}: opened silently at commit {seen}, not {epoch}'); continue
        code = run(paths['fast'], paths['slow'], ['each', script], text=base + '/text')
        said = open(base + '/text').read()
        if code > 1: bad.append(f'{case[:3]}: exit {code}: {said[-200:]}'); continue
        failed = 0
        for path, out, data in wanted:
            got = open(out, 'rb').read() if os.path.exists(out) else b''
            if f'failed: get {path} ' in said:
                failed += 1
                if not data.startswith(got): bad.append(f'{case[:3]}: WRONG DATA before refusing {path}')
            elif got != data: bad.append(f'{case[:3]}: WRONG DATA in {path}')
        tally['refused some files' if failed else 'intact'] += 1
        if strict and failed: bad.append(f'{case[:3]}: refused {failed} files: {said[-200:]}')
    shutil.rmtree(base)
    return len(cases), bad, tally


def spread(pool, work, jobs, plan, label):
    done, bad, tallies = 0, [], {}
    for result in pool.map(work, jobs):
        done += result[0]; bad += result[1]
        if bad and FIRST:
            print(f'{label}: stopped at the first violation\n  {bad[0]}', flush=True)
            pool.shutdown(cancel_futures=True); raise SystemExit(1)
        for k, v in (result[2] if len(result) > 2 else {}).items(): tallies[k] = tallies.get(k, 0) + v
    state = 'complete' if done == plan and done > 0 else 'partial'
    print(f'{label}: {done}/{plan} cases, {len(bad)} violations, {state} {tallies or ""}', flush=True)
    for line in bad[:12]: print('  ' + line, flush=True)
    return not bad and state == 'complete'


def main():
    global ROOT, START_EPOCH, FIRST
    ap = argparse.ArgumentParser()
    ap.add_argument('parts', nargs='*', default=[])
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--extra', type=int, default=4, help='random survivors per event')
    ap.add_argument('--stride', type=int, default=1, help='test every Nth crash case or flip')
    ap.add_argument('--first', action='store_true', help='stop at the first violation')
    ap.add_argument('--share', default='1/1', help='K/N: only the Kth of N equal shares of the crash cases')
    ap.add_argument('--seed', type=int, default=1)
    o = ap.parse_args()
    FIRST = o.first
    parts = o.parts or ['crash', 'twice', 'kill', 'flip', 'mix']
    ROOT = tempfile.mkdtemp(prefix='vvafs-crash-', dir='/tmp')
    ok = True
    try:
        base = ROOT + '/record'; os.mkdir(base)
        start, events, models, files, script = record(base)
        START_EPOCH = min(models) - 1
        final = {n: open(f'{base}/{n}', 'rb').read() for n in ('fast', 'slow')}
        top = max(struct.unpack_from('<Q', d, 64)[0] for t, n, _, d in events if t == 'W' and n != 'text' and d[:8] == b'VVAFS 3\n')
        writes = sum(t == 'W' for t, *_ in events)
        print(f'trace: {len(events)} events, {writes} writes, {sum(t == "S" for t, *_ in events)} syncs, {len(models)} commits, last {top}', flush=True)
        with concurrent.futures.ProcessPoolExecutor(o.jobs) as pool:
            if 'crash' in parts:
                k, n = map(int, o.share.split('/')); cases = list(crash_cases(events, o.seed, o.extra))[::o.stride][k - 1::n]
                size = 25 if FIRST else max(1, len(cases) // (o.jobs * 4))
                jobs = [(start, events, models, cases[i:i + size]) for i in range(0, len(cases), size)]
                ok &= spread(pool, crash_chunk, jobs, len(cases), 'crash')
            if 'twice' in parts:
                points = [i for i, e in enumerate(events) if e[1] != 'text'][::o.stride * 6]
                ok &= spread(pool, twice_one, [(i, start, events, models, o.seed, 2) for i in points], len(points), 'twice')
            if 'kill' in parts:
                numbers = list(range(1, sum(t == 'W' for t, *_ in parse(base + '/log')) + 1))[::o.stride]
                ok &= spread(pool, kill_one, [(n, start, models, script, None, top) for n in numbers], len(numbers), 'kill')
            if 'flip' in parts:
                rng = random.Random(o.seed)
                model, single = models[max(models)], []
                for n, b in final.items():
                    for s in range(0, len(b), SECTOR):
                        if any(b[s:s + SECTOR]): single.append([(n, s + rng.randrange(SECTOR), rng.randrange(8))])
                records = [[('fast', s + i, i % 8)] for s in ((top % 16) * 4096, (top % 16 + 16) * 4096) for i in range(SECTOR)]
                many = [[(n, rng.randrange(len(final[n])), rng.randrange(8)) for n in rng.choices(['fast', 'slow'], k=rng.randrange(2, 200))] for _ in range(400)]
                calm = {}
                for n, b in final.items(): open(f'{base}/calm-{n}', 'wb').write(b)
                assert run(base + '/calm-fast', base + '/calm-slow', ['settle'], text=base + '/text') == 0
                for n in final: calm[n] = open(f'{base}/calm-{n}', 'rb').read()
                run(base + '/calm-fast', base + '/calm-slow', ['info'], text=base + '/text')
                rest = int(open(base + '/text').read().split('epoch ')[1].split()[0])
                cache = [[('fast', s + rng.randrange(SECTOR), rng.randrange(8))] for s in range(0, len(calm['fast']), SECTOR) if any(calm['fast'][s:s + SECTOR])]
                for label, cases, images, epoch, strict in (('flip one bit per used sector', single, final, top, False), ('flip every byte of both newest records', records, final, top, True), ('flip 2-200 bits at once', many, final, top, False),
                                                            ('flip one bit of a settled SSD', cache, calm, rest, True)):
                    cases = cases[::o.stride]
                    size = 25 if FIRST else max(1, len(cases) // (o.jobs * 4))
                    jobs = [(images, model, epoch, strict, cases[i:i + size]) for i in range(0, len(cases), size)]
                    ok &= spread(pool, flip_chunk, jobs, len(cases), label)
        if 'mix' in parts:
            ok &= mix(base, start, events, final, models, top)
        print('PASS' if ok else 'FAIL')
        return 0 if ok else 1
    finally:
        shutil.rmtree(ROOT)


def newest_epoch(image):
    found = [struct.unpack_from('<Q', image, i * 4096 + 64)[0] for i in range(32) if image[i * 4096:i * 4096 + 8] == b'VVAFS 3\n']
    return max(found) if found else 0


def mix(base, start, events, final, models, top):
    """Pair each device's final image with every older synced image of the other."""
    disk = {'fast': bytearray(start[0]), 'slow': bytearray(start[1])}
    kept = {'fast': [bytes(start[0])], 'slow': [bytes(start[1])]}
    held = []
    for tag, name, offset, data in events:
        if name == 'text': continue
        if tag == 'W': held.append((name, offset, data)); continue
        for n, o, d in held:
            if n == name: disk[n][o:o + len(d)] = d
        held = [h for h in held if h[0] != name]
        if bytes(disk[name]) != kept[name][-1]: kept[name].append(bytes(disk[name]))
    done, refused, older, bad = 0, 0, 0, []
    settled = max(struct.unpack_from('<Q', d, 64)[0] for t, n, _, d in events if t == 'W' and n == 'slow' and d[:8] == b'VVAFS 3\n')
    for old, other in (('fast', 'slow'), ('slow', 'fast')):
        for image in kept[old][:-1]:
            paths = {old: base + '/m1', other: base + '/m2'}
            open(paths[old], 'wb').write(image); open(paths[other], 'wb').write(final[other])
            complaint = verify(paths['fast'], paths['slow'], base, models, settled if old == 'fast' else top, top, False)
            done += 1
            # The commit just before the settle has the settled tree, so that fast image may open.
            if newest_epoch(image) < (settled - 1 if old == 'fast' else settled):
                if complaint and complaint.startswith('refused: '): refused += 1
                else: bad.append(f'old {old} at commit {newest_epoch(image)} was not refused at open: {complaint}')
                continue
            if complaint is None: older += old == 'fast'; continue
            if complaint.startswith('refused: '): refused += 1
            elif 'damaged' in complaint and 'WRONG' not in complaint: refused += 1
            else: bad.append(f'old {old}: {complaint}')
    print(f'mix old and new images: {done} pairs, {refused} refused, {older} opened as an earlier whole commit, {len(bad)} violations, complete')
    for line in bad[:12]: print('  ' + line)
    return not bad


if __name__ == '__main__': sys.exit(main())
