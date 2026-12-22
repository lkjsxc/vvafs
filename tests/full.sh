#!/bin/sh
# Fill both devices past their size: refusals must be clean and nothing acknowledged may be lost.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
dir=$(mktemp -d); trap 'rm -rf "$dir"' EXIT
F=$dir/fast S=$dir/slow
truncate -s 2M "$F"; truncate -s 6M "$S"
v() { "$here/vvafs" "$F" "$S" "$@"; }
v format
# One group larger than the ring: data has to spill to the slow device, nodes have to fit.
: >"$dir/group"
i=0; while [ $i -lt 60 ]; do head -c 40000 /dev/urandom >"$dir/g$i"; echo "put $dir/g$i g$i" >>"$dir/group"; i=$((i+1)); done
v batch "$dir/group" >/dev/null
i=0; while [ $i -lt 60 ]; do echo "get g$i $dir/o$i"; i=$((i+1)); done >"$dir/read"
v batch "$dir/read"; i=0; while [ $i -lt 60 ]; do cmp "$dir/g$i" "$dir/o$i"; i=$((i+1)); done
# Then add files until it refuses, and go on trying.
stored=0 refused=0 i=0
while [ $i -lt 90 ]; do
  head -c 60000 /dev/urandom >"$dir/f$i"
  if v put "$dir/f$i" f$i >"$dir/log"; then stored=$((stored+1)); : >"$dir/has$i"; else refused=$((refused+1)); grep -q 'no space' "$dir/log" || { cat "$dir/log"; exit 1; }; fi
  i=$((i+1))
done
[ $refused -gt 0 ] && [ $stored -gt 5 ]
v check >/dev/null
i=0; while [ $i -lt 90 ]; do [ -f "$dir/has$i" ] && { v get f$i "$dir/out"; cmp "$dir/f$i" "$dir/out"; }; i=$((i+1)); done
# Space comes back when files go.
i=0; while [ $i -lt 60 ]; do v rm g$i >"$dir/log" || { cat "$dir/log"; exit 1; }; i=$((i+1)); done
head -c 1500000 /dev/urandom >"$dir/big"; v put "$dir/big" big >/dev/null; v get big "$dir/out"; cmp "$dir/big" "$dir/out"
v check >/dev/null
echo "passed: $stored stored, $refused refused"
