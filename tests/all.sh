#!/bin/sh
# Everything; logs in reports/. Usage: tests/all.sh [JOBS]. The steps share nothing, so they run side by side.
cd "$(dirname "$0")/.." || exit 1
mkdir -p reports build; jobs=${1:-4}; rm -f build/failed
cc -O2 tests/trace.c -o build/trace && cc -O2 tests/inject.c -o build/inject || exit 1
step() { name=$1; shift; "$@" >"reports/$name.log" 2>&1; c=$?; echo "$name exit $c"; [ $c = 0 ] || echo "$name" >>build/failed; }
step basic tests/basic.sh & step full tests/full.sh & step regress python3 tests/regress.py & step witness python3 tests/witness.py --test &
for part in crash twice kill flip mix; do step "crash-$part" python3 tests/crash.py $part --jobs "$jobs" & done
step mutants python3 tests/mutants.py "$jobs" &
wait; [ ! -e build/failed ]
