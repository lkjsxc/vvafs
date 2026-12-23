#!/usr/bin/env python3
"""Seed one bug at a time into a copy of the source. Report who stops it: the compiler, or a test.

`expect` is what this project claims for each bug; only
that test is run on it, and the script fails when a claim is wrong.
"""
import concurrent.futures, os, re, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = [
 # Bugs the types are meant to refuse.
 ('publish a commit nobody flushed', 'fs.vva', 'let flushed = self.pool.flush(root, false)?;', 'let flushed = crate::pool::Flushed { record: Box::new(self.pool.record_copy()) };', 'refused'),
 ('flush and forget to publish', 'fs.vva', 'let flushed = self.pool.flush(root, false)?;\n        let epoch = self.pool.publish(flushed)?;', 'let flushed = self.pool.flush(root, false)?;\n        let epoch = from + 1;', 'refused'),
 ('publish one flush twice', 'fs.vva', 'let epoch = self.pool.publish(flushed)?;', 'let epoch = self.pool.publish(flushed)?; self.pool.publish(flushed)?;', 'refused'),
 ('keep a failed group half applied', 'main.vva', 'Some(fault) => { fs.abandon(change)?; Err(fault) }', 'Some(fault) => Err(fault),', 'refused'),
 ('return bytes read but not verified', 'pool.vva', 'match verify(buffer, kind, ptr, &mut self.key) {', 'match Ok(Block { buffer, length: ptr.length }) {', 'refused'),
 ('decode a node from raw bytes', 'tree.vva', 'slot.node = Some(Box::new(Node::decode(&block)?));', 'slot.node = Some(Box::new(Node::decode(block.bytes())?));', 'refused'),
 ('let the placement policy sync a disk', 'place.vva', 'pub fn settle_due(unsettled: usize, ring: usize) -> bool { unsettled > ring / 4 }', 'pub fn settle_due(unsettled: usize, ring: usize) -> bool { unsettled > ring / 4 }\n#[authority()]\npub fn hurry(disk: &mut crate::disk::Disk) -> bool { disk.sync().is_ok() }', 'refused'),
 ('let a read path write', 'disk.vva', 'self.read_bytes += length;', 'self.read_bytes += length; self.file.write_all(&bytes[..])?;', 'refused'),
 # Bugs that type-check. The tests have to find these.
 ('no sync before the record', 'pool.vva', 'io("sync fast", self.fast.sync())?;', '', 'crash'),
 ('no slow sync before the record', 'pool.vva', 'if self.slow.dirty { io("sync slow", self.slow.sync())?; }', '', 'crash'),
 ('no sync after the record', 'pool.vva', 'io("sync fast record", self.fast.sync())?;\n                self.record', 'self.record', 'crash'),
 ('one record copy written', 'pool.vva', '    disk.write(slot * SLOT, &bytes)?;\n    disk.write((slot + SLOTS) * SLOT, &bytes)', '    disk.write(slot * SLOT, &bytes)', 'flip'),
 ('ring overwrites unsettled blocks', 'pool.vva', 'if start + round_up(length) > oldest + self.ring { None }', 'if start > usize::MAX - self.ring { None }', 'regress'),
 ('settle without a slow record', 'fs.vva', 'let below = self.pool.flush_slow(root)?;\n        self.pool.publish(below)?;', '', 'crash'),
 ('slow record before the slow sync', 'pool.vva', 'self.poisoned = true;\n        io("sync slow", self.slow.sync())?;', 'self.poisoned = true;', 'crash'),
 ('ignore the slow record\'s space', 'pool.vva', 'if below.slow_end > record.slow_end { record.slow_end = below.slow_end; }', '', 'crash'),
 ('sweep forgets snapshots', 'fs.vva', 'sweep.meet(Kind::Node, self.pool.root());', 'if let Some(head) = &self.tree.ptr { sweep.meet(Kind::Node, *head); sweep.live.push((self.pool.root().slow, self.pool.root().length)); }', 'crash'),
 ('sweep forgets the settled tree', 'fs.vva', 'if self.pool.settled_root() != self.pool.root() { sweep.meet(Kind::Node, self.pool.settled_root()); }', '', None),
 ('verification always passes', 'name.vva', '&& key.name(kind, &buffer[..named]) == *name {', '&& (key.name(kind, &buffer[..named]) == *name || true) {', 'flip'),
 ('accept an old slow image', 'pool.vva', 'if below.epoch < record.settled {', 'if below.epoch < record.settled && false {', 'mix'),
 ('accept an old fast image', 'pool.vva', 'if below.epoch > record.epoch && below.root.name != record.root.name {', 'if below.epoch > record.epoch && false {', 'mix'),
 ('data written one page off', 'pool.vva', 'io("write slow", self.slow.write(at, bytes))?;\n        Ok(at)', 'io("write slow", self.slow.write(at, bytes))?;\n        Ok(at + PAGE)', 'crash'),
 ('trust a node copy whose locations nobody vouches for', 'name.vva', 'seal(&buffer[named..length]) == trailer && ', '', 'regress'),
 ('commit more than the slow device has room for', 'fs.vva', 'if !self.pool.fits(self.pool.spare() / 2 * self.leave) { return Err(Fault::Full); }', '', 'regress'),
 ('go on writing after a failed sync', 'pool.vva', '        if self.poisoned { return refuse("an earlier write or sync failed; reopen the pool"); }\n        if self.confirmed', '        if self.confirmed', 'regress'),
 ('let cached copies fill a pinned ring', 'pool.vva', 'if end - from > self.ring / 2 { return false; }', '', 'regress'),
 ('end a settle on a tree that has grown old', 'fs.vva', 'if root.name == self.pool.root().name {', 'if root.name == self.pool.root().name || true {', 'crash'),
 ('sweep forgets what was handed out meanwhile', 'pool.vva', 'if let Some(fresh) = self.fresh.take() { for extent in fresh.iter() { live.push(*extent); } }', 'self.fresh = None;', 'regress'),
 ('forget to keep the space of a part of a settle', 'pool.vva', '        self.keep_space();\n        self.stats.steps += 1;', '        self.stats.steps += 1;', 'regress'),
 ('trust copies whose space a failed part gave back', 'fs.vva', 'self.settling = None; self.pool.forget_moves(); self.back();', 'self.settling = None; self.back();', 'regress'),
 ('overwrite before confirming an adopted record', 'pool.vva', 'if self.confirmed { return Ok(()); }', 'if self.confirmed || true { return Ok(()); }', 'twice'),
]
def main():
    jobs = sys.argv[1] if len(sys.argv) > 1 else '3'
    only = sys.argv[2:]  # words from the names of the bugs to run
    wrong = done = 0
    plan = [m for m in S if m[4] and (not only or any(w in m[0] for w in only))]
    for m in S:
        if not m[4]: print(f'NOT RUN {m[0]}: unreachable today: every sweep follows a settle, and the room check keeps a settle from running out of space')
    broken = [m[0] for m in plan if open(f'{HERE}/src/{m[1]}').read().count(m[2]) != 1]
    if broken or jobs == 'plan': print('patterns that do not match once:', broken); return 1 if broken else 0
    def one(mutant):
        name, file, old, new, expect = mutant
        d = tempfile.mkdtemp(prefix='vvafs-mutant-', dir='/tmp')
        try:
            shutil.copytree(HERE + '/src', d + '/src')
            text = open(f'{d}/src/{file}').read()
            if text.count(old) != 1: print(f'BROKEN  {name}: the pattern occurs {text.count(old)} times'); return True
            open(f'{d}/src/{file}', 'w').write(text.replace(old, new))
            r = subprocess.run([HERE + '/tool/valvalia', 'build', d + '/src/main.vva', '-o', d + '/vvafs'], capture_output=True, text=True)
            out = r.stdout + r.stderr
            if r.returncode:
                codes = [c for c in re.findall(r'\b(E_[A-Z_]+)', out) if c != 'E_BLOCKED']
                got, why = 'refused', out.splitlines()[0].replace(d + '/', '')[:170]
                if not codes: got = 'broken'
            else:
                got, why = 'escapes', ''
                env = dict(os.environ, VVAFS=d + '/vvafs')
                part = expect if expect != 'refused' else 'crash'
                crash = ['python3', HERE + '/tests/crash.py', part, '--jobs', '2', '--first', '--stride', {'mix': '1', 'crash': '3'}.get(part, '7')]
                tests = [(part, {'regress': ['python3', HERE + '/tests/regress.py'], 'full': [HERE + '/tests/full.sh']}.get(part, crash))]
                found = []
                for part, command in tests:
                    t = subprocess.run(command, capture_output=True, text=True, env=env)
                    if t.returncode:
                        found.append(part)
                        if not why: why = next((l.strip() for l in t.stdout.splitlines() if l.startswith(('  ', 'FAILED'))), 'the workload itself: ' + (t.stdout + t.stderr).strip().splitlines()[-1])[:170]
                if found: got = '+'.join(found)
            good = got == expect or (expect in got.split('+'))
            print(f'{"ok     " if good else "WRONG  "} {name}: {got} (claimed {expect}) | {why.replace(HERE + '/', '')}', flush=True)
            return not good
        finally: shutil.rmtree(d)
    with concurrent.futures.ThreadPoolExecutor(max(1, int(jobs) // 2)) as pool:
        for failed in pool.map(one, plan): done += 1; wrong += failed
    print(f'mutants: {done}/{len(plan)} run, {wrong} claims wrong, {"complete" if done == len(plan) and not only else "partial"}')
    return 1 if wrong or done != len(plan) else 0
sys.exit(main())
