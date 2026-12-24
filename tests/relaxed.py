#!/usr/bin/env python3
"""relaxed.py [JOBS] [WORDS]: what do the types add over the tests?

For each bug that the compiler refuses, relax the one type or ceiling that refuses it, seed the same bug, and
run every test. The relaxation alone is run too, because it must change nothing. Where the refused text would do
nothing once it compiles (a function nobody calls, a decode of bytes that were verified anyway), the bug is
made real, and the entry says so.
"""
import os, re, resource, shutil, signal, subprocess, sys, tempfile, time
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLUSH = 'let flushed = self.pool.flush(root, false)?;\n        let epoch = self.pool.publish(flushed)?;'
FLUSHED = [('pool.vva', 'pub linear struct Flushed {', 'pub struct Flushed {')]
B = [
 ('publish a commit nobody flushed', [('pool.vva', '    /// The same for the slow device alone', '    pub fn unflushed(&mut self, root: Ptr) -> Flushed {\n        let mut record = self.record;\n        record.epoch += 1;\n        record.head = self.head;\n        record.slow_end = self.slow_end;\n        record.root = root;\n        record.tail = match self.pinned { Some(from) => from, None => self.head };\n        Flushed::of(record)\n    }\n\n    /// The same for the slow device alone')],
  [('fs.vva', FLUSH, 'let flushed = self.pool.unflushed(root);\n        let epoch = self.pool.publish(flushed)?;')], 'the commit path skips both syncs'),
 ('flush and forget to publish', FLUSHED, [('fs.vva', FLUSH, 'let flushed = self.pool.flush(root, false)?;\n        let epoch = from + 1;')], ''),
 ('publish one flush twice', FLUSHED + [('pool.vva', 'fn take(self) -> Record {', 'pub fn again(&self) -> Flushed { Flushed { record: Box::new(*self.record) } }\n    fn take(self) -> Record {')],
  [('fs.vva', FLUSH, 'let flushed = self.pool.flush(root, false)?;\n        let twice = flushed.again();\n        let epoch = self.pool.publish(flushed)?;\n        self.pool.publish(twice)?;')], ''),
 ('keep a failed group half applied', [('fs.vva', 'pub linear struct Change {', 'pub struct Change {')],
  [('main.vva', 'Some(fault) => { fs.abandon(change)?; Err(fault) }', 'Some(fault) => Err(fault),')], ''),
 ('return bytes read but not verified', [('name.vva', 'pub sealed struct Block { buffer: Vec<u8>, length: usize }', 'pub struct Block { pub buffer: Vec<u8>, pub length: usize }')],
  [('pool.vva', 'match verify(buffer, kind, ptr, &mut self.key) {', 'let made: Result<Block, Vec<u8>> = Ok(Block { buffer, length: ptr.length });\n        match made {')], ''),
 ('decode a node from raw bytes', [('tree.vva', 'fn decode(block: &Block) -> Result<Node, Fault> {\n        let bytes = block.bytes();', 'fn decode(bytes: &[u8]) -> Result<Node, Fault> {'), ('tree.vva', 'Node::decode(&block)?', 'Node::decode(block.bytes())?'),
   ('pool.vva', '    fn try_fast(', '    pub fn raw(&mut self, ptr: &Ptr) -> Result<Vec<u8>, Fault> {\n        if ptr.slow != 0 { read_all("read slow", &mut self.slow, ptr.slow, ptr.length) }\n        else { let at = self.physical(ptr.fast); read_all("read fast", &mut self.fast, at, ptr.length) }\n    }\n\n    fn try_fast(')],
  [('tree.vva', 'let block = if reader { pool.fetch(Kind::Node, &ptr)? } else { pool.look(Kind::Node, &ptr)? };', 'let raw = pool.raw(&ptr)?;'), ('tree.vva', 'Node::decode(block.bytes())?', 'Node::decode(&raw)?'), ('tree.vva', '        pool.reuse(block.release());\n    }\n    match', '    }\n    match')],
  'the raw bytes come straight from the stated place'),
 ('let the placement policy sync a disk', [('place.vva', '#[authority()]\npub fn settle_due(unsettled: usize, ring: usize) -> bool { unsettled > ring / 4 }', 'pub fn settle_due(unsettled: usize, ring: usize, disk: &mut crate::disk::Disk) -> bool { unsettled > ring / 4 }'),
   ('fs.vva', 'place::settle_due(self.pool.unsettled(), ring)', 'self.pool.due()'), ('pool.vva', '    fn note(&mut self', '    pub fn due(&mut self) -> bool { let (unsettled, ring) = (self.unsettled(), self.ring); place::settle_due(unsettled, ring, &mut self.fast) }\n    fn note(&mut self')],
  [('place.vva', '-> bool { unsettled > ring / 4 }', '-> bool { disk.sync().is_ok() && unsettled > ring / 4 }')], 'called after every commit'),
 ('let the placement policy write to a disk', 'same', [('place.vva', '-> bool { unsettled > ring / 4 }', '-> bool { let middle = disk.size / 8192 * 4096; disk.write(middle, &[0u8; 4096]).is_ok() && unsettled > ring / 4 }')], 'not one of the eight: a harmful neighbour of the one above'),
 ('let a read path write', [('disk.vva', '#[authority(file_seek, file_read)]', '#[authority(file_seek, file_read, file_write)]')],
  [('disk.vva', 'self.read_bytes += length;', 'self.read_bytes += length; self.file.write_all(&bytes[..])?;')], ''),
]

def build(d, edits):
    shutil.rmtree(d + '/src', ignore_errors=True); shutil.copytree(HERE + '/src', d + '/src')
    for file, old, new in edits:
        text = open(f'{d}/src/{file}').read()
        if text.count(old) != 1: return f'pattern occurs {text.count(old)} times in {file}: {old[:50]}'
        open(f'{d}/src/{file}', 'w').write(text.replace(old, new))
    r = subprocess.run([HERE + '/tool/valvalia', 'build', d + '/src/main.vva', '-o', d + '/vvafs'], capture_output=True, text=True)
    return (r.stdout + r.stderr)[:600] if r.returncode else ''

def limits():
    resource.setrlimit(resource.RLIMIT_AS, (4 << 30, 4 << 30)); resource.setrlimit(resource.RLIMIT_FSIZE, (512 << 20, 512 << 20))

def tests(d, jobs):
    """Every test, whichever fail. Crash cases and flips are thinned as in mutants.py."""
    env = dict(os.environ, VVAFS=d + '/vvafs'); crash = ['python3', HERE + '/tests/crash.py']
    plan = [('basic', [HERE + '/tests/basic.sh']), ('full', [HERE + '/tests/full.sh']), ('regress', ['python3', HERE + '/tests/regress.py']), ('witness', ['python3', HERE + '/tests/witness.py', '--test'])]
    plan += [(part, crash + [part, '--jobs', jobs, '--stride', stride]) for part, stride in (('crash', '3'), ('twice', '7'), ('kill', '7'), ('flip', '7'), ('mix', '1'))]
    failed = []
    for name, command in plan:
        # A seeded bug can make the program write or allocate without end. Limits turn that into a failed test; the
        # relaxation alone runs under the same ones and must pass. After a timeout the test's workers must go too.
        began = time.time()
        p = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, start_new_session=True, preexec_fn=limits)
        try: code = p.wait(5400)
        except subprocess.TimeoutExpired: code = 'timeout'
        try: os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        p.wait(); print(f'  {name}: exit {code}, {time.time() - began:.0f} s', file=sys.stderr, flush=True)
        if code: failed.append(name if code != 'timeout' else name + ' (timeout)')
    return failed

def main():
    jobs = sys.argv[1] if len(sys.argv) > 1 else '3'; only = sys.argv[2:]; wrong = done = 0; last = None
    plan = []
    for name, relax, bug, how in B:
        relax = last if relax == 'same' else relax; last = relax
        if not only or any(w in name for w in only): plan.append((name, relax, bug, how))
    for name, relax, bug, how in plan:
        d = tempfile.mkdtemp(prefix='vvafs-relaxed-', dir='/tmp')
        try:
            text = build(d, relax)
            if text or jobs == 'build' and build(d, relax + bug):
                print(f'BROKEN  {name}: {text or build(d, relax + bug)}', flush=True); wrong += 1; continue
            if jobs == 'build': print(f'builds  {name}'); done += 1; continue
            alone = tests(d, jobs); text = build(d, relax + bug)
            if text: print(f'BROKEN  {name}: {text}'); wrong += 1; continue
            found = tests(d, jobs); done += 1; wrong += bool(alone)
            print(f'{name}: {"caught by " + ", ".join(found) if found else "NOT CAUGHT"}' + (f' [{how}]' if how else '') + (f' | the relaxation alone fails {alone}' if alone else ''), flush=True)
        finally: shutil.rmtree(d)
    print(f'relaxed: {done}/{len(plan)} run, {wrong} unusable, {"complete" if done == len(plan) and not only and not wrong else "partial"}')
    return 1 if wrong or done != len(plan) else 0
sys.exit(main())
