#!/bin/sh
# Ordinary use: every byte comes back, across processes, settles, sweeps, snapshots and a lost fast image.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
dir=$(mktemp -d); trap 'rm -rf "$dir"' EXIT
F=$dir/fast S=$dir/slow
truncate -s 8M "$F"; truncate -s 64M "$S"
v() { "$here/vvafs" "$F" "$S" "$@"; }
same() { v get "$1" "$dir/out" && cmp "$dir/out" "$2"; }
v format
head -c 100 /dev/urandom >"$dir/a"; head -c 300000 /dev/urandom >"$dir/b"; head -c 5000000 /dev/urandom >"$dir/c"; : >"$dir/e"
v put "$dir/a" a; v mkdir d; v put "$dir/b" d/b; v put "$dir/c" d/c; v put "$dir/e" e
same a "$dir/a"; same d/b "$dir/b"; same d/c "$dir/c"; same e "$dir/e"
v snap one
v put "$dir/a" d/b; v rm e; v mv d/c moved
same d/b "$dir/a"; same moved "$dir/c"; same @one/d/b "$dir/b"; same @one/e "$dir/e"
v list; v list d; v list @one/d; v snaps
if v get e "$dir/out" 2>/dev/null; then echo "a removed file came back"; exit 1; fi
v check; v settle; v check; v info
i=0; while [ $i -lt 6 ]; do v put "$dir/c" big$i >/dev/null || break; i=$((i+1)); done; echo "stored $i more"
v check
i=0; while [ $i -lt 40 ]; do v put "$dir/c" moved >"$dir/log" || { cat "$dir/log"; exit 1; }; i=$((i+1)); done
same moved "$dir/c"; same @one/d/b "$dir/b"
v info; v check
v settle
truncate -s 0 "$F"; truncate -s 8M "$F"
if v list 2>/dev/null; then echo "opened without its fast image"; exit 1; fi
v rescue; v check; same moved "$dir/c"; same @one/d/b "$dir/b"; same a "$dir/a"
echo passed
