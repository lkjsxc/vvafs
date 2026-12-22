# What this filesystem needed from valvalia and did not find

Compiler `0d89dc42`. Each case in `min/` is one small program; `min/results.tsv` holds its first diagnostic. Ranked by how
much each one bends a storage program; the order is my judgment.

## I/O abilities

| # | Missing | Case | Consequence here | Smallest useful form |
| --- | --- | --- | --- | --- |
| 1 | Open an existing file for update | `open_update`, `file_grant` | No program can change a file in place. The launcher opens both images with the shell (`0<>FAST 1<>SLOW`), so the tool loses standard input and output and needs full `World` to claim them. | `Directory.open_update(path)`, and `--grant disk=PATH` for one regular file. |
| 2 | Concurrent I/O | none | One request at a time. The SSD never sees a queue, and the slow device waits while the fast one works. `par` arms must have empty host authority. | Submit a batch of reads and writes on `File`s and wait for all. |
| 3 | `Threads` beside `World` | `world_threads` | Hashing is a quarter to a third of the time on large files and splits perfectly, but gap 1 forces `World`, and `World` must be the only parameter. | `world.threads()`. |
| 4 | Positional reads and writes | `read_at` | Two system calls per block, and a shared position that the program must track. | `read_at`, `write_at`. |
| 5 | Data-only sync | `sync_data` | Every commit also makes the host sync file times, twice. | `File.sync_data()`. |
| 6 | Authority by object | none | `#[authority(file_read)]` can say "reads", but not "reads the fast device and never the slow one". The ceilings on `Disk` are right and weaker than the design's real claim. | Name a parameter in the ceiling: `file_write(self.fast)`. |
| 7 | Allocation that can fail | `try_reserve` | `Vec::try_reserve` is refused, so running out of memory in the middle of a commit cannot become an ordinary error. Copy-on-write limits the harm to a failed commit. | `Vec::try_reserve`. |
| 8 | Direct I/O with an aligned buffer type | none | Every number here goes through the host's page cache. The program can count device requests but cannot control or time them. | An aligned byte buffer, and an open flag. The flag alone is not enough: direct I/O fails on unaligned memory. |

Not needed yet, needed by a real one: discard, preallocation, block-device size, vectored writes.

## Speed that decides designs

Measured on this shared machine at load 50, so read them as ratios. `min/speed_bytes.vva` and
`min/speed_rotate.vva` repeat the byte and rotate rows.

| Operation | Rate | Remark |
| --- | --- | --- |
| `vec![0u8; n]` | about 300 MB/s | One `push` per element (`library/sequence.vva`, `__valvalia_vec_repeat`). It was **57% of the time** of a large copy until buffers were reused. |
| `copy_from_slice`, `to_vec`, `extend_from_slice`, `==` on bytes | 170–320 MB/s | Element loops. A memory copy is some thirty times faster. |
| `std::sha256`, BLAKE2b in source | 40–50 MB/s | Python's C versions gave 1,840 and 550 MB/s in the same minute. |
| `u64::rotate_right` | 31 ns for two rotations with two adds and two xors, against 6 ns with shift pairs | The library rotates through `u128`. No machine rotate appears for 64-bit shift pairs either; the ledger records that selection for SHA-256's words. |
| `i32_dot_u8_i8` | about 9 GB/s | The one fast byte operation, and the reason block names use it. |

The first two rows are the cheapest large win for every program that handles bytes: fill and copy for `Copy` elements as
one operation. A byte hash comes next.

## Natural forms that were refused

| # | Form | Case | Written instead |
| --- | --- | --- | --- |
| 1 | Lend a must-consume token: `token.more()` on `&mut self`, or pass the loan on | `linear_loan`, `linear_forward` | The transaction cannot be a parameter of the functions that write under it. Tokens exist only at the two ends (`Change`, `Flushed`), so "this write belongs to an open transaction" is unchecked. **This is the gap that weakens idea 2 most.** |
| 2 | `Err(..)` from a generic helper where the result holds a loan | `fail_helper` | Spell out the error at each such place. The diagnostic speaks of static storage. |
| 3 | `Ok(node)` with `&mut Box<T>` found and `&mut T` expected | `box_field_ok` | `&mut **node`. |
| 4 | `&'static str` in an enum field | `static_field` | An owned `String` in every fault. |
| 5 | `array.copy_from_slice(..)`, `vec.copy_from_slice(..)`, `*vec == slice` | `copy_receiver`, `vec_eq_slice` | `[..]` at each use. The suggested edit is right. |
| 6 | A macro defined inside a function | `local_macro` | A module macro that is passed all sixteen locals. |

## Diagnostics

- `for byte in &places` in one method made the whole program fail at `library/iter.vva:61:5`, with no line in the program.
  I found it by stubbing out one function at a time. The same loop passes alone (`loop_after_view`). I did not reduce it further:
  `min/iterator-instance/` is the smallest failing program I have, and `.iter()` avoids it.
- Refused form 3 is likewise reported only at `library/prelude.vva:147:8`.
- Linear refusals about loans are placed at `1:1`.

## What worked

`sealed` types, `#[authority()]`, must-consume tokens and the profiler all did real work. About 2,000 lines of storage code
compiled with few surprises. The bugs found later were in the order of commit and settle and in space accounting. Tests
and rereading found them, not the type checker.
