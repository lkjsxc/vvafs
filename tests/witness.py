#!/usr/bin/env python3
"""A second reader for vvafs images, sharing no code with the first.

witness.py FAST SLOW [--slow-only]   print every file of the newest commit and its snapshots with a SHA-256
witness.py --test                    build a pool, then compare this reader with the originals and with vvafs
With --slow-only the fast image is not opened: this is what survives losing it.
"""
import hashlib, operator, os, struct, subprocess, sys, tempfile
AREA, PAGE = 131072, 4096
def blake(b): return hashlib.blake2b(b, digest_size=32).digest()
def word(b, at): return struct.unpack_from('<Q', b, at)[0]
class Image:
    def __init__(self, path): self.fd = os.open(path, os.O_RDONLY)
    def __getitem__(self, part): return os.pread(self.fd, part.stop - part.start, part.start)
class Pool:
    def __init__(self, fast, slow):
        self.disk = {'slow': Image(slow)}
        if fast: self.disk['fast'] = Image(fast)
        best = {}
        for role, tag in (('fast', 1), ('slow', 2)):
            for i in range(32 if role in self.disk else 0):
                r = self.disk[role][i * PAGE:i * PAGE + 512]
                if r[:8] == b'VVAFS 3\n' and r[8] == tag and blake(r[:480]) == r[480:] and word(r, 64) % 16 == i % 16:
                    if role not in best or word(r, 64) > word(best[role], 64): best[role] = r
        r = best['fast' if fast else 'slow']
        self.epoch, self.settled, fast_size = word(r, 64), word(r, 72), word(r, 80)
        self.root = (r[144:176], word(r, 120), word(r, 128), word(r, 136), word(r, 176))
        room = (fast_size // PAGE * 32 + 64 + PAGE - 1) // PAGE * PAGE
        self.small = (fast_size - AREA - room) // PAGE // 10 * PAGE
        self.base = AREA + room + self.small
        self.ring = (fast_size - self.base) // PAGE * PAGE
        stream = b''.join(blake(r[32:64] + struct.pack('<Q', i * 32)) for i in range((65536 + 16) // 32 + 1))
        self.key = struct.unpack(f'{len(stream)}b', stream)
    def name(self, kind, b):
        sums = b''.join(struct.pack('<i', sum(map(operator.mul, b, self.key[r:r + len(b)]))) for r in range(16))
        return blake(sums + struct.pack('<QB', len(b), kind))
    def read(self, kind, ptr):
        name, length, fast, slow, seal = ptr
        places = [('slow', slow)] if slow else []
        if fast and 'fast' in self.disk: places.append(('fast', self.base + fast % self.ring))
        for role, at in places:
            b = self.disk[role][at:at + length]
            named = length if kind == 1 else int.from_bytes(b[:3], 'little')
            trailer = b[named:]
            if self.name(kind, b[:named]) == name and (int.from_bytes(blake(trailer)[:8], 'big') if trailer else 0) == seal: return b
        raise SystemExit(f'witness: no good copy of a block: fast {fast} slow {slow}')
    def entries(self, ptr):
        b = self.read(2, ptr)
        named, level, count = int.from_bytes(b[:3], 'little'), b[3], int.from_bytes(b[4:6], 'little')
        at, place = 8, named
        for _ in range(count):
            k, v, pointed = struct.unpack_from('<HHH', b, at); at += 6
            key, value = b[at:at + k], b[at + k:at + k + v]; at += k + v
            p = None
            if pointed:
                p = (b[at:at + 32], struct.unpack_from('<I', b, at + 32)[0], word(b, place), word(b, place + 8), word(b, place + 16)); at += 36; place += 24
            if level: yield from self.entries(p)
            else: yield key, value, p
        assert at == named, 'length'
    def files(self, tree):
        inodes, names, data = {}, {}, {}
        for key, value, p in self.entries(tree):
            number, tag = struct.unpack_from('>QB', key)
            if tag == 0: inodes[number] = (word(value, 0), value[16])
            elif tag == 1: names.setdefault(number, []).append((key[9:].decode(), word(value, 0)))
            elif tag == 2: data[number] = [value]
            else: data.setdefault(number, []).append(self.read(1, p))
        def go(number, path):
            for name, child in names.get(number, []):
                size, kind = inodes[child]
                if kind == 2: yield path + name + '/', None; yield from go(child, path + name + '/')
                else:
                    b = b''.join(data.get(child, [])); assert len(b) == size
                    yield path + name, b
        return dict(go(1, ''))
    def everything(self):
        out = {}
        for key, value, p in self.entries(self.root):
            prefix = '' if key == b'h' else f'@{key[1:].decode()}/'
            out.update({prefix + k: v for k, v in self.files(p).items()})
        return out
def test():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with tempfile.TemporaryDirectory(prefix='vvafs-witness-') as d:
        f, s = d + '/fast', d + '/slow'
        for p, n in ((f, 4 << 20), (s, 16 << 20)): open(p, 'wb').truncate(n)
        def v(*a): return subprocess.run([here + '/vvafs', f, s, *a], check=True, capture_output=True, text=True).stdout
        v('format'); want = {}
        def put(path, size): open(d + '/x', 'wb').write(os.urandom(size)); v('put', d + '/x', path); want[path] = open(d + '/x', 'rb').read()
        v('mkdir', 'd'); want['d/'] = None
        for i, n in enumerate((0, 1, 2048, 2049, 65536, 65537, 300000, 1200000)): put(f'd/f{i}', n)
        v('snap', 'one'); want.update({'@one/' + k: b for k, b in list(want.items())})
        for i in range(150): put(f'n{i}', 900)
        v('settle'); settled = dict(want)
        put('d/f3', 5000); v('rm', 'n7'); del want['n7']
        assert Pool(f, s).everything() == want, 'both images'
        assert Pool(None, s).everything() == settled, 'slow image alone'
        print(f'witness: {len(want)} names agree from both images, {len(settled)} from the slow image alone; complete')
if __name__ == '__main__':
    if sys.argv[1:] == ['--test']: test()
    else:
        p = Pool(None if '--slow-only' in sys.argv else sys.argv[1], sys.argv[2])
        print(f'commit {p.epoch}, settled {p.settled}')
        for k, b in sorted(p.everything().items()): print(hashlib.sha256(b).hexdigest() if b is not None else '-' * 64, k)
