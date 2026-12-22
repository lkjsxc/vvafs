#!/bin/sh
# Everything, in order; logs in reports/. Usage: tests/all.sh [JOBS]
cd "$(dirname "$0")/.." || exit 1
mkdir -p reports; jobs=${1:-4}; code=0
step() { name=$1; shift; "$@" >"reports/$name.log" 2>&1; c=$?; echo "$name exit $c"; [ $c = 0 ] || code=1; }
step basic tests/basic.sh
step full tests/full.sh
step regress python3 tests/regress.py
step witness python3 tests/witness.py --test
step crash python3 tests/crash.py --jobs "$jobs"
step mutants python3 tests/mutants.py "$jobs"
exit $code
