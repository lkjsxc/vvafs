# A small fast disk in front of a big slow one

## What others do well and badly

| System | Does well | Costs with one SSD and one HDD |
| --- | --- | --- |
| ZFS | Checksums in the parent, atomic groups, snapshots. A read cache (L2ARC) may fail harmlessly. | Metadata on a *special* device "live[s] only there", so it must be as redundant as the pool ([docs][zc]): a single SSD cannot hold it safely. Each cached block needs a header in RAM ([docs][zc]). |
| Btrfs | Checksums, snapshots, flexible devices. | Its [status page][bs] lists no tiering. Preferring SSDs for metadata has been a [patch series][bp] since 2020. A block cache underneath (bcache, dm-cache) cannot tell a node from a film. |
| bcachefs | Real tiers: write to the SSD, move to the HDD later, promote on read ([docs][bc]). `durability=0` lets the SSD be pulled at any time. | That safety is the write-through setting. With write-back, the documentation I read does not say what survives losing the SSD. Since 1.40 (December 2026) it is [all Rust][b140] outside vendored shims, with about 430 `unsafe` uses left; Phoronix measured that release [16% slower][ph] overall. |
| Research | [S3-FIFO][s3]: plain FIFO queues beat LRU, and FIFO is what flash likes. [MOST][most]: mirror a little hot data instead of migrating it. [SquirrelFS][sq]: Rust types check the order of crash-critical writes. | SquirrelFS says its types cover ordering only: not contents, and not every object of a set. It pairs them with a model checker and tests. |

Two problems recur. The SSD either holds something irreplaceable or is only a read cache. And the code that decides
where blocks go runs with full power over them, so a bug in a cache heuristic can corrupt a pool.

## Idea 1: placement is not trusted

A block's **name** is a digest of its contents. Its **places**, one per device, are stored beside the name and outside it.
A parent keeps a second, small digest of its child's places, the **seal**. Three things follow.

- A block can move, be cached or lose a copy without renaming its parents. The settled copy of a tree on the HDD has the
  same root name as the tree in the ring, and the program checks that.
- Contents exist in the program only as `Block`, a sealed type whose one constructor compares the digest. The decoder and
  the file reader take a `Block`. Unverified bytes do not have the right type.
- Policy (`src/place.vva`) consists of functions declared `#[authority()]`: the checker proves that they and everything
  they call perform no host operation. Their answers can waste time and space, or make the pool refuse work. They cannot change what a read returns.

Memory safety is not the claim, since bcachefs has most of that now. The second point is also possible in Rust, with a
private constructor. The third is not: nothing in a Rust signature stops a heuristic from writing to a disk.

The seal is there because the first version was wrong. It called places mere hints, and for reading they are. But a settle
skips what already has a place on the HDD, and a sweep frees what no place mentions. An old cached copy of a node, with
the right name and outdated places, made a settle publish a broken tree. An independent review found it; my tests had not.
Where the *cache* holds a copy is still only a guess.

So the cache needs no protocol. Cached copies are written without sync, order or journal, and the saved cache map has no
checksum. A torn, stale or invented entry costs an extra read. In C this is a convention that every future change must
respect; here a change that lets policy touch a disk, or uses unverified bytes, does not compile.

**What would prove it wrong.** (a) Hashing costs more than the slow disk delivers, about 200 MB/s. (b) A plausible policy
or cache bug returns wrong data, or loses acknowledged data, and still compiles. (c) Seeded bugs of this class are caught
by the tests just as early, so the types add nothing.

**What happened.** (a) Hashing keeps up with one HDD, with nothing to spare. (b) It happened once, before the seal. (c) Mostly true for the
eight bugs tried: tests caught six, and the other two were harmless ([results](results.md)).

## Idea 2: the SSD holds time, not truth

The HDD always holds one complete, self-contained commit with its own record. New commits live in a ring on the SSD until a
**settle** copies the difference across: blocks, HDD sync, HDD record, HDD sync, and only then a new SSD record that
releases the ring. Losing the SSD therefore takes the pool *back to the last settled commit*, whole. It never leaves a mix.
Because metadata lives in both places, a single SSD is a reasonable place for it.

The order of those steps is carried by a must-consume type. `flush` syncs and returns `Flushed`; `publish` is the only way
to write a record and takes a `Flushed`. A started `Change` must reach `commit` or `abandon`. Rust can forbid using such a
token twice, but it lets you drop one: "flushed and forgot to publish" and "failed and forgot to roll back" compile there
and are refused here.

**What would prove it wrong.** (a) Settling writes so much that the HDD falls behind; then the promise is empty because the
settled commit is always old. (b) A crash point exists where neither device opens to an acceptable commit.

**What happened.** (a) On a real HDD settling keeps up because writers wait for it, up to 24 s at a time in a fresh pool and once 79 s in an
aged one. (b) None was found among the simulated crashes.

## Layout and policy

| Device | Front | Rest |
| --- | --- | --- |
| Fast | 16 record slots, two copies of each; the cache map | A ring. Unsettled blocks are protected; older ones are cache and are overwritten in turn. |
| Slow | 16 record slots, two copies of each | Extents, handed out upward, then from what a sweep finds unused. |

- Nodes and files under 1 MiB go to the ring. Larger files go straight to the HDD, where they stream; writing them twice
  would only wear the SSD. Contents up to 2 KiB live in the tree itself.
- Data read from the HDD enters the ring on its second read, so one scan does not flush the cache. Nodes enter at once.
  A block reused when three quarters of the ring has passed is written again at the head.
- A settle runs when half of the ring is unsettled.
- A commit is: blocks, sync, record twice, sync. Two copies under one sync let a single damaged sector never roll the
  pool back. A crash can damage both, and so can two bad sectors; the tool then opens the previous commit **and says so**.
- No commit may leave more in the ring than the HDD surely has room for, counting fragmentation. Growing work also leaves
  a reserve of 1/64 of the HDD (at least 512 KiB), deleting files half of it, and removing snapshots may use it all. So a
  full pool can always be emptied.
- After a failed sync nothing more is written until the pool is reopened, because the medium may hold a record that the
  program believes it never wrote.
- After a killed process, the newest record may exist only in the host's cache. It is synced again before anything the
  previous commit needs is overwritten.

## The digest

SHA-256 and BLAKE2b run at 40–50 MB/s in valvalia today, which would fail test (a) of idea 1. The name is instead a keyed
universal hash finished by BLAKE2b, in the manner of UMAC. Sixteen rows each take the exact dot product of the block's
bytes with a secret stream of signed bytes, shifted by one byte per row. Take two different blocks of equal length and the
last position where they differ. For each row the key byte there appears in no earlier row, and at most one of its 256
values makes the sums equal. (The sums cannot wrap: 65,536 × 255 × 128 < 2³¹.) All sixteen agree with probability at most
2⁻¹²⁸. Length and kind go into the final BLAKE2b. The key is random per pool and stored in its records, so this resists
accidents and hostile file contents, but not someone who can read the raw device.

[zc]: https://openzfs.github.io/openzfs-docs/Basic%20Concepts/Pool%20Structure/Caching.html
[bs]: https://btrfs.readthedocs.io/en/latest/Status.html
[bp]: https://lore.kernel.org/all/20200405082636.18016-1-kreijack@libero.it/
[bc]: https://bcachefs-docs.readthedocs.io/en/latest/feat-caching.html
[b140]: https://linuxiac.com/bcachefs-is-now-an-entirely-rust-based-filesystem/
[ph]: https://www.phoronix.com/review/bcachefs-140/4
[s3]: https://blog.junchengyang.com/system/cache/2023/08/01/s3fifo
[most]: https://arxiv.org/abs/2512.03279
[sq]: https://arxiv.org/abs/2406.09649
