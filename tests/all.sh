#!/bin/sh
# Everything, in order; logs in reports/. Usage: tests/all.sh [JOBS]. About JOBS processes run at once (default 4).
cd "$(dirname "$0")/.." || exit 1
mkdir -p reports build; jobs=${1:-4}; rm -f build/failed
cc -O2 tests/trace.c -o build/trace && cc -O2 tests/inject.c -o build/inject || exit 1
step() { name=$1; shift; "$@" >"reports/$name.log" 2>&1; c=$?; echo "$name exit $c"; [ $c = 0 ] || echo "$name" >>build/failed; }
step basic tests/basic.sh
step full tests/full.sh
step regress python3 tests/regress.py --jobs "$jobs"
step witness python3 tests/witness.py --test
for part in crash twice kill flip mix; do step "crash-$part" python3 tests/crash.py $part --jobs "$jobs"; done
step mutants python3 tests/mutants.py "$jobs"
[ ! -e build/failed ]
