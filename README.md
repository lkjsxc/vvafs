# vvafs

An experiment: a checksummed copy-on-write filesystem in valvalia, with an SSD that holds recent time and an HDD that
holds one complete older commit. It works on two regular image files. It has never touched a real disk and cannot be mounted.

- [docs/design.md](docs/design.md): what ZFS, Btrfs, bcachefs and recent research do, the two ideas here, and what would prove them wrong.
- [docs/results.md](docs/results.md): crash, damage and seeded-bug results, and measurements against plain files.
- [docs/gaps.md](docs/gaps.md): what the language lacked, ranked.

## Use

Put a valvalia compiler folder at `tool/`, then:

```sh
mkdir -p build && tool/valvalia build src/main.vva -o build/vvafs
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
DIR is a scratch folder. They need Python 3 and a C compiler (`cc -O2 tests/trace.c -o build/trace`).
