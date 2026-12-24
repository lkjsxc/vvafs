# Results

23 and 24 December 2026, compiler `0d89dc42`. Everything ran on two regular files (btrfs), through the host's page cache, on a shared
and busy machine. "Two real disks" below used one file on an NVMe drive and one on a 4 TB HDD; all other sections used files on
one NVMe drive or in memory. **No raw device and no real power cut was involved.** Logs are in `reports/`.

## Crashes and damage

The crash tests record every write and sync of the real program, then build the images that a power cut could leave: synced
writes stay, and any later write may be kept, lost or torn at 512-byte sectors. Each image must open at a commit no older
than the last acknowledged one and hold exactly that commit's files.

| Test | Cases | Violations |
| --- | --- | --- |
| Power cut after each write and sync; the pool must then accept, settle and sweep more work | 14,837 | 0 |
| Of these, after an event on the HDD: the SSD is lost as well, and `rescue` must give a whole commit no older than the last settled one | 4,256 | 0 |
| Process killed, a second one works on, then a power cut (48,320 images) | 278 | 0 |
| Process killed as it enters each write | 1,654 | 0 |
| One bit flipped in each used sector | 14,893 | 0: 7,866 intact, 7,026 refused some files, 1 refused whole |
| Each byte of both copies of the newest SSD record, one at a time | 1,024 | 0, all intact |
| 2 to 200 bits flipped at once | 400 | 0: 2 intact, 394 refused some files, 4 refused whole |
| One bit flipped in each used sector of the SSD, pool settled | 3,330 | 0, all intact |
| One image replaced by an older one | 219 | 0: 211 refused, 8 opened as an earlier whole commit |

A violation is wrong data, a lost acknowledged commit, or a refusal where a good copy must exist. In the recorded workload 18 commits arrive
while a settle is under way, and 14 cached copies are written again. `tests/regress.py` adds twelve sequences: failed reads, writes
and syncs, full devices, a full pool with a hot cache, one small commit per process, a settle that fails midway, lost records, and
`format` and `rescue` killed at each write. `tests/witness.py` reads the images with a separate Python decoder and agrees on all 167 names,
and on 168 from the slow image alone.

An independent review of the settling in parts found three defects that the tests had missed. A full pool with a hot cache refused every
deletion; a hot cache made groups that fit look too large; and programs that make one small commit each never settled until the ring was
full. All three are repaired and have a test that fails without the repair. None lost data or returned wrong data.

An earlier full run failed, and the fault was in the tests. One test let `info` finish an interrupted settle
outside the recorded trace, so it built images that no power cut could leave and reported 43 violations. Five seeded bugs
also slipped past the test that claimed them. The tests were corrected; the filesystem's source did not change.

## Seeded bugs

`tests/mutants.py` puts one bug at a time into a copy of the source. Each is run only against the test that claims it.

| Stopped by | Bugs |
| --- | --- |
| The compiler (8) | Publish without a flush; flush and forget to publish; publish twice; keep a half-applied group; return unverified bytes; decode a node from raw bytes; let the policy sync a disk; let a read path write |
| Crash tests (9) | A missing sync before the record, on either device; no sync after it; settle without a slow record; slow record before its sync; ignored slow space; a sweep that forgets snapshots; data one page off; a settle that ends on a tree grown old |
| Other tests (13) | One record copy only; verification that always passes; an old slow image; an old fast image; an adopted record not confirmed; ring overwrites unsettled blocks; unsealed locations; too much for the slow device; writing on after a failed sync; cache copies filling a pinned ring; a sweep that forgets space handed out meanwhile; a part of a settle whose space is not kept; copies trusted after their space was given back |

One more bug, a sweep that forgets the settled tree, is not run: every sweep follows a settle, so no command can reach it today.

Four of the crash-test bugs (settle without a slow record, data one page off, the forgotten snapshots, the old tree) already fail the ordinary
workload, before any crash is simulated. The read-path bug was rerun alone after its seeded code was corrected: at first the compiler had refused a
type slip in it, not the write.

What this says about the ideas:

- The compiler stops the mistakes the types were designed for, before any test runs. The tests would have found most of them too: see the next section.
- Every *ordering* mistake inside `flush` and `publish` compiles. The types say that a flush happened, not that it was right.
- The worst bug in the first version was a cache bug that compiled and broke a settled tree. That did prove the first
  form of idea 1 wrong. The seal is the repair, and removing it is now one of the seeded bugs.

## What the types add

`tests/relaxed.py` removes the one type or ceiling that refuses each of the eight bugs, seeds the bug again and runs every test
(crash cases thinned to every third or seventh). Each relaxation alone passes all tests. The nine cases ran in seven pieces over two days, on the same
source. Five were run twice: at first some controls hit a time limit on the busy host, and one bug used up 12 GB of memory. The script now has a longer time limit and
limits on memory and file size.

| Bug | Caught by |
| --- | --- |
| Publish a commit nobody flushed | crash, twice |
| Flush and forget to publish | all nine tests |
| Publish one flush twice | **nothing** |
| Keep a failed group half applied | regress only |
| Return bytes read but not verified | regress, crash, twice, kill, flip |
| Decode a node from raw bytes | flip only |
| Let the placement policy sync a disk | **nothing** |
| Let a read path write | all nine tests |

The tests caught six of eight. The two they missed cost an extra record write and an extra sync; I know of no data they could lose.
A harmful neighbour of the second, a policy that *writes* to a disk, was caught by eight tests. So for these eight bugs the types
gave earlier and more certain refusal, not safety that the tests lacked. Two of the six were caught by a single test each, which is
where a type is worth most. By test (c) of idea 1 the types earned less than I had hoped.

## Two real disks

The fast image was a file on an NVMe drive, the slow one a file on a 4 TB HDD, both preallocated and not copy-on-write. Other work was
running on the machine (load 29 to 82 on 32 threads), so differences of a few percent mean nothing. `tests/disks.py` repeats this.
The writes were larger than any cache: 24 GiB of files through a 4 GiB ring with a sync for every commit. The read test dropped both images
from the page cache twice a second.

**A fault this found.** A write that ended inside a page made the host read that page from the disk first. In a nearly full pool a settle
made about 6,300 HDD reads and ran at about 20 MB/s. Whole pages are written now, and almost none of those reads remain.

**Do writers still wait for a settle?** Hardly at all while the pool has room. In an aged pool they do, less often than before but without any
bound. "Old" settles half of the ring inside one commit; "new" settles and sweeps a share after each commit. Each commit is 32 MiB of files between
2 KB and 900 KB. The first row is one run of each with a 4 GiB ring. The others are one pool with a 1 GiB ring and a 24 GiB slow image: new, then old
right after it, on 24 December at load 40 to 82.

| Work | MB/s, old / new | Median commit | Longest commit | Commits over 10 s |
| --- | --- | --- | --- | --- |
| 25.8 GB of new files, 4 GiB ring | 60 / 70 | 0.18 / 0.22 s | 36 / 5 s | not counted |
| 18.3 GB of new files | 36 / 56 | 0.24 / 0.25 s | 41 / 2.4 s | 9 / 0 of 540 |
| Then replace 12.9 GB at random, round 1 | 13 / 18 | 1.65 / 1.61 s | 63 / 9 s | 13 / 0 of 381 |
| Round 2 | 8 / 7 | 2.8 / 4.5 s | 35 / 24 s | 35 / 13 of 381 |
| Round 3 | 5 / 5 | 3.4 / 5.0 s | 183 / **268 s** | 35 / 11 of 381 |

The night before, at load 53 to 69, the old build ran the same work at 58, 26, 16 and 8 MB/s with longest commits of 15, 11, 28 and 81 s. The new one ran
at 52, 18 and 8 MB/s with 2, 12 and 32 s, and was stopped in round 3 because the host ran low on space. So:

- With room in the pool the long waits are gone: in three fills with the new build no commit took more than 2.4 s.
- Throughput is **not** better in an aged pool. In the night runs the new build was slower in both rounds that can be compared, and the
  first two lines of the table owe something to a busy host during the old run.
- The typical commit in an aged pool is slower, because every commit now pays a share. More commits take over 5 s than before (149 against 58 in round 2).
- The longest wait is not bounded. In the 268 s one the HDD was busy all the time and wrote about 1 MB/s, at 1.4 s for each write. In the
  next, 238 s, it was almost idle. Other programs used the same disks, and the log does not say which of them, or what in vvafs, was to blame.
- At least one long wait looks like our own. A 32 s commit made about 5,000 scattered reads of 15 KB, which is what a whole sweep looks like. The code does
  that when a commit finds no room. This is inferred from the disk counters and the source, not traced.

An earlier fault, found on the same disks: writes that ended inside a page made the first version run at 16 MB/s in round 1.

**What happens when the fast image fills?** One group of 6.4 GB, one and a half times the ring, was accepted whole at 97 MB/s. The part
that did not fit went straight to the HDD.

**Does the placement policy beat LRU?** It does now, inside vvafs. 80,000 skewed reads and one full scan over 16,000 small files spread
across 80 GiB, a fast image of about a fifth of their size, three seeds. The first policy lost to LRU in time and is gone. S3-FIFO replaced it:

| | Slow reads | HDD busy | Time |
| --- | --- | --- | --- |
| No fast device (one seed) | 96,000 | 399 s | 414 s |
| vvafs with LRU in its ring | 44,619 to 44,794 | 230 to 268 s | 272 to 306 s |
| vvafs with the first policy | 41,244 to 41,329 | 219 to 230 s | 254 to 263 s |
| **vvafs with S3-FIFO** | 40,116 to 40,250 | 218 to 237 s | 245 to 271 s |
| A plain LRU cache outside vvafs, same size | 42,704 to 42,900 | 227 to 233 s | 239 to 241 s |

In every seed S3-FIFO made 10% fewer slow reads than LRU in the same program and took 8 to 15% less time. Against the first policy it made 2 to
3% fewer, and the time does not separate them: less in two seeds, more in one. The plain LRU is a Python program that verifies nothing and knows
every place in advance. It made 6% more slow reads than vvafs and was still 2 to 11% faster.

This workload only reads. A commit drops the cached copies it overwrites, even hot ones, and nothing here measures what that costs.
The S3-FIFO arm was built just before three fixes that change what happens during commits only.

**Is the HDD model right?** For one read far from the last, nearly: 7 ms within 1 GiB and 9 to 11 ms across 79 GiB, against 8 ms assumed. Streams
ran at 133 to 189 MB/s, against 180. For whole workloads, no: it predicted 334 s for vvafs and 779 s without a fast device, about twice the real
time, because it charges a seek for every read. Many of these reads were neighbours or, probably, already in the drive's own cache: all the small
files together are only 0.3 GB. The modelled 11% gain over LRU in the section below should be read with that in mind.

**Checking is slow.** `check` of the aged pool found no fault in 374,232 blocks, and took 75 minutes for 18.4 GB. It reads in tree order,
about one seek for each block. Reading in disk order would be the repair; it is not written.

## Speed against plain files

Median of three runs at load 43 on 32 threads. Both sides end durable, and reads start with the files dropped from the
page cache. The plain side is a Python copy loop with 64 KiB blocks. Both images share one drive, so this is the cost of
the software, not of a slow disk.

| Work | vvafs | Plain files | Ratio | Ratio, first version |
| --- | --- | --- | --- | --- |
| Write 2,000 small files (24 MB), durable every 100, one `fsync` per plain file | 1.63 s | 26.28 s | 0.06 | 0.03 |
| The same against one `syncfs` per 100 plain files | 1.63 s | 5.55 s | 0.29 | 0.24 |
| Read them back in random order | 1.22 s | 1.49 s | 0.82 | 1.45 |
| Write one 256 MiB file | 1.58 s | 1.84 s | 0.86 | 1.56 |
| Read it back | 0.96 s | 0.21 s | 4.62 | 3.52 |
| Replace one small file 200 times, durable each time | 8.65 s | 5.13 s | 1.69 | 1.57 |

- The first version ran a day earlier at load 34, and most rows are slower now on both sides. The changes in the ratios are mostly the host's, and
  nothing here shows that vvafs itself got faster or slower.
- The small-file win comes from group commit: 41 syncs instead of about 2,000. It is not a faster filesystem. At that point
  the data is only on the SSD image; settling it took another 0.28 s. `syncfs` also flushes other programs' data, so that row flatters vvafs.
- Reading a large file is clearly slower. The whole write path gave about 170 MB/s and the read path about 280 MB/s, and both include hashing. On the quieter
  day they gave 195 and 420. Test (a) of idea 1 asks for 200 MB/s: enough for one HDD, with nothing to spare.
- Each single durable commit costs two syncs, which is most of the last row.

## Placement

24,000 whole-file reads (449 MB) with Zipf popularity and one full scan, with 16.5 MB for copies on the fast image.

| | Slow reads | From the slow image | Modelled HDD time |
| --- | --- | --- | --- |
| No fast device | 24,000 | 449 MB | 194 s |
| Simulated LRU of the same size | 11,476 | 228 MB | 93 s |
| vvafs with the first policy | 10,576 | 210 MB | 86 s |
| **vvafs with S3-FIFO** | 10,254 | 202 MB | 83 s |

HDD time is a model: 8 ms for each seek and 180 MB/s. This is one synthetic workload with one seed, and 11% fewer slow reads than LRU
on it is not a general result.

S3-FIFO wears the SSD more than the first policy did: 288 MB written for the same reads, not 56 MB, because every block read from the
HDD is now copied. An LRU cache does the same: at least the 228 MB that it missed.

## Limits

- An SSD image from *since* the last settle opens as an earlier whole commit; nothing on it shows its age. Older ones are refused.
- If both copies of the newest SSD record are lost, the pool opens at the commit before **and says so**, or refuses. If both
  copies of the newest HDD record are lost, it refuses.
- A bad block that exists only on the HDD is reported, not repaired.
- One group's tree nodes must fit in the ring; a larger group is refused whole. Nodes are never merged after deletions.
- The digest does not protect against someone who can read the raw device.
- `format` and `rescue` were tested by killing the process, not with simulated power cuts.
- A commit can wait long in an aged pool: 268 s was the worst seen. Nothing in the design bounds it.
- In a nearly full pool a commit can find no room. It then finishes the settle and a whole sweep in one go.
- The slow device fragments as files are replaced, and nothing tidies it.
- The largest pool tested held 86 GB of files. No raw device was used.
