# Results

23 December 2026, compiler `0d89dc42`. Everything ran on two regular files on one NVMe drive (btrfs), through the host's page
cache, on a shared machine. **No real disk, no HDD and no real power cut was involved.** Logs are in `reports/`.

## Crashes and damage

The crash tests record every write and sync of the real program, then build the images that a power cut could leave: synced
writes stay, and any later write may be kept, lost or torn at 512-byte sectors. Each image must open at a commit no older
than the last acknowledged one and hold exactly that commit's files.

| Test | Cases | Violations |
| --- | --- | --- |
| Power cut after each write and sync; the pool must then accept, settle and sweep more work | 1,782 | 0 |
| Process killed, a second one works on, then a power cut (22,670 images) | 231 | 0 |
| Process killed as it enters each write | 245 | 0 |
| One bit flipped in each used sector | 9,656 | 0: 7,730 intact, 1,926 refused some files |
| Each byte of both copies of the newest SSD record, one at a time | 1,024 | 0, all intact |
| 2 to 200 bits flipped at once | 400 | 0: 21 intact, 376 refused some files, 3 refused whole |
| One bit flipped in each used sector of the SSD, pool settled | 3,375 | 0, all intact |
| One image replaced by an older one | 44 | 0: 36 refused, 8 opened as an earlier whole commit |

A violation is wrong data, a lost acknowledged commit, or a refusal where a good copy must exist. `tests/regress.py` adds
eight sequences: failed reads, writes and syncs, full devices, lost records, and `format` and `rescue` killed at each write.
`tests/witness.py` reads the images with a separate Python decoder and agrees on all 167 names, and on 168 from the slow image alone.

The last full run before this one failed, and the fault was in the tests. One test let `info` finish an interrupted settle
outside the recorded trace, so it built images that no power cut could leave and reported 43 violations. Five seeded bugs
also slipped past the test that claimed them. The tests were corrected; the filesystem's source did not change.

## Seeded bugs

`tests/mutants.py` puts one bug at a time into a copy of the source. Each is run only against the test that claims it.

| Stopped by | Bugs |
| --- | --- |
| The compiler (8) | Publish without a flush; flush and forget to publish; publish twice; keep a half-applied group; return unverified bytes; decode a node from raw bytes; let the policy sync a disk; let a read path write |
| Crash tests (8) | A missing sync before the record, on either device; no sync after it; settle without a slow record; slow record before its sync; ignored slow space; a sweep that forgets snapshots; data one page off |
| Other tests (10) | One record copy only; verification that always passes; an old slow image; an old fast image; an adopted record not confirmed; ring overwrites unsettled blocks; unsealed locations; too much for the slow device; writing on after a failed sync; cache copies filling a pinned ring |

One more bug, a sweep that forgets the settled tree, is not run: every sweep follows a settle, so no command can reach it today.

Two of the crash-test bugs (settle without a slow record, data one page off) already fail the ordinary workload, before any
crash is simulated. The read-path bug was rerun alone after its seeded code was corrected: at first the compiler had refused a
type slip in it, not the write.

What this says about the ideas:

- The compiler stops the mistakes the types were designed for, before any test runs. I did not measure how many of those
  eight the tests would also have caught, so test (c) of idea 1 is still open.
- Every *ordering* mistake inside `flush` and `publish` compiles. The types say that a flush happened, not that it was right.
- The worst bug in the first version was a cache bug that compiled and broke a settled tree. That did prove the first
  form of idea 1 wrong. The seal is the repair, and removing it is now one of the seeded bugs.

## Speed against plain files

Median of three runs at load 34 on 32 threads. Both sides end durable, and reads start with the files dropped from the
page cache. The plain side is a Python copy loop with 64 KiB blocks. Both images share one drive, so this is the cost of
the software, not of a slow disk.

| Work | vvafs | Plain files | Ratio |
| --- | --- | --- | --- |
| Write 2,000 small files (24 MB), durable every 100, one `fsync` per plain file | 0.53 s | 17.17 s | 0.03 |
| The same against one `syncfs` per 100 plain files | 0.53 s | 2.17 s | 0.24 |
| Read them back in random order | 1.08 s | 0.74 s | 1.45 |
| Write one 256 MiB file | 1.37 s | 0.88 s | 1.56 |
| Read it back | 0.64 s | 0.18 s | 3.52 |
| Replace one small file 200 times, durable each time | 4.63 s | 2.95 s | 1.57 |

- The small-file win comes from group commit: 41 syncs instead of about 2,000. It is not a faster filesystem. At that point
  the data is only on the SSD image; settling it took another 0.20 s. `syncfs` also flushes other programs' data, so that row flatters vvafs.
- Large files are slower both ways. The whole write path gives about 195 MB/s and the read path about 420 MB/s, and both include
  hashing. A write path at 195 MB/s only just matches the 200 MB/s in test (a) of idea 1: enough for one HDD, with nothing to spare.
- Each single durable commit costs two syncs, which is most of the last row.

## Placement

24,000 whole-file reads (449 MB) with Zipf popularity and one full scan, through a 17 MB ring.

| | Slow reads | From the slow image | Modelled HDD time |
| --- | --- | --- | --- |
| No fast device | 24,000 | 449 MB | 194 s |
| Simulated LRU of the same size | 11,476 | 228 MB | 93 s |
| vvafs | 10,576 | 210 MB | 86 s |

HDD time is a model: 8 ms for each seek and 180 MB/s. This is one synthetic workload with one seed, and an 8% gain over LRU
on it is not a general result.

## Limits

- An SSD image from *since* the last settle opens as an earlier whole commit; nothing on it shows its age. Older ones are refused.
- If both copies of the newest SSD record are lost, the pool opens at the commit before **and says so**, or refuses. If both
  copies of the newest HDD record are lost, it refuses.
- A bad block that exists only on the HDD is reported, not repaired.
- One group's tree nodes must fit in the ring; a larger group is refused whole. Nodes are never merged after deletions.
- The digest does not protect against someone who can read the raw device.
- `format` and `rescue` were tested by killing the process, not with simulated power cuts.
- Not measured: whether settling keeps up with sustained writes on a real HDD, which is test (a) of idea 2.
