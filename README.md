# vvafs

**vvafs is an experiment. It cannot be mounted. Nobody should keep data in it.** It is a checksummed copy-on-write filesystem in
[valvalia](https://github.com/lkjsxc/valvalia), a programming language, and a command-line tool for two ordinary image files.

The SSD holds recent changes. The HDD always holds one complete older commit. Losing the SSD takes the pool back to that commit, whole.

Tests used one file on an NVMe drive and one on a 4 TB hard disk, on a busy shared machine. Simulated power cuts and damage found no
wrong data and no lost acknowledged commit. Settling to the HDD is now spread over the commits. While the pool has
room, the longest wait in a run fell from between 8 and 41 s to between 2 and 5 s. In an aged pool long waits are rarer but not gone (268 s once, on a busy disk), the typical
commit is slower than before, and throughput is no better. The first placement policy lost to LRU and is gone. S3-FIFO replaced it: on one
synthetic workload it took 8 to 15% less time than LRU inside the same program, but a plain LRU cache outside it was still 2 to 11% faster. The compiler refused eight seeded
bugs. With the types relaxed, tests caught six of them, and the other two were harmless.

**What is not proven:** real power cuts, raw devices, other machines or disks, months of use, and pools above 86 GB of files.
**Known not to hold:** the digest does not protect against someone who can read the raw device.

- [docs/design.md](docs/design.md): what ZFS, Btrfs, bcachefs and recent research do, the two ideas here, and what would prove them wrong.
- [docs/results.md](docs/results.md): crash, damage and seeded-bug results, and measurements against plain files.
- [docs/gaps.md](docs/gaps.md): what the language lacked, ranked.

## Use

On Linux x86-64 with git and network access. The first build also builds the pinned compiler, valvalia `0d89dc42`, and compares the result
with `vvafs.sha256`:

```sh
./build.sh
truncate -s 64M fast.img && truncate -s 1G slow.img
./vvafs fast.img slow.img format
./vvafs fast.img slow.img put notes.txt notes.txt
./vvafs fast.img slow.img snap monday
./vvafs fast.img slow.img get @monday/notes.txt copy.txt
./vvafs fast.img slow.img check
```

`./vvafs` alone lists every command. If the fast image is lost, `truncate` a new one and run `rescue`: the pool returns to
the last settled commit.

## Source

`place` (policy, no authority) · `disk` (the only I/O) · `name`, `blake2b` (digests) · `record` (commit records) ·
`pool` (blocks, ring, extents, commit order) · `tree` (B-tree) · `fs` (files, snapshots, settle, sweep, check) · `main` (commands).

## Test

`tests/all.sh JOBS` runs everything and leaves logs in `reports/`. `tests/bench.py DIR` and `tests/policy.py DIR` measure;
DIR is a scratch folder. `tests/relaxed.py` asks what the types add, and `tests/disks.py` measures two real disks: it writes many gigabytes. They need Python 3 and a C compiler (`cc -O2 tests/trace.c -o build/trace`).

## Changes

This repository is published to be read. It takes no outside issues or pull requests. Licence: Apache-2.0, see `LICENSE` and `NOTICE`.
