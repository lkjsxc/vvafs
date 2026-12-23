#!/usr/bin/env python3
"""policy.py DIR: how much of a skewed read workload the fast image absorbs, against a simulated LRU of equal size.

80 MB of files, a 16 MB fast image, 20,000 whole-file reads with Zipf popularity, and one full scan in
the middle that a cache should not be hurt by. Slow-disk time is a model: 8 ms per seek, 180 MB/s.
"""
import collections, os, random, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, HERE + '/tests')
import witness
TOOL = os.environ.get('VVAFS', HERE + '/build/vvafs')
with tempfile.TemporaryDirectory(prefix='vvafs-policy-', dir=sys.argv[1]) as d:
    f, s = d + '/fast', d + '/slow'
    for p, n in ((f, 16 << 20), (s, 256 << 20)): open(p, 'wb').truncate(n)
    def v(*a):
        with open(f, 'r+b') as x, open(s, 'r+b') as y: p = subprocess.run([TOOL, *a], stdin=x, stdout=y, stderr=subprocess.PIPE)
        if p.returncode: raise SystemExit(p.stderr.decode()[-300:])
        return p.stderr.decode()
    r = random.Random(7); size = [r.randrange(4096, 36000) for _ in range(4000)]
    lines = []
    for i, n in enumerate(size):
        open(f'{d}/i{i}', 'wb').write(r.randbytes(n)); lines.append(f'put {d}/i{i} n{i}')
        if i % 50 == 49: lines.append('commit')
    open(d + '/w', 'w').write('\n'.join(lines + ['settle']) + '\n'); v('format'); v('batch', d + '/w')
    rank = list(range(4000)); r.shuffle(rank)
    reads = r.choices(rank, [1 / (i + 1) ** 0.9 for i in range(4000)], k=20000)
    reads = reads[:10000] + list(range(4000)) + reads[10000:]
    open(d + '/r', 'w').write('\n'.join([f'get n{i} {d}/o' for i in reads] + ['info']) + '\n')
    before = v('info').splitlines(); after = v('batch', d + '/r').splitlines()[-4:]
    slow = after[3].split(); hits = after[1].split()
    pool = witness.Pool(f, s); room = pool.ring + pool.small  # both logs hold copies, so LRU gets as much
    lru, used, missed, missed_bytes = collections.OrderedDict(), 0, 0, 0
    for i in reads:
        if i in lru: lru.move_to_end(i); continue
        missed += 1; missed_bytes += size[i]; n = (size[i] + 4095) // 4096 * 4096
        lru[i] = n; used += n
        while used > room: used -= lru.popitem(last=False)[1]
    total = sum(size[i] for i in reads)
    cost = lambda seeks, n: seeks * 0.008 + n / 180e6
    print(f'{len(reads)} reads of {total / 1e6:.0f} MB; {room / 1e6:.1f} MB for copies')
    for name, count, n, seeks in (('no fast device', len(reads), total, len(reads)), ('simulated LRU', missed, missed_bytes, missed), ('vvafs', int(slow[2]), int(slow[3]), int(slow[-1]))):
        print(f'{name}: {count} slow reads, {n / 1e6:.0f} MB, modelled slow-disk time {cost(seeks, n):.0f} s')
    print('\n'.join(after)); print('policy: complete')
