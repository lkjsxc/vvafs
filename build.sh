#!/bin/sh
# Build vvafs from source, compiler included, and compare the result with the recorded digest.
# Needs Linux x86-64, git, a POSIX shell and network access to GitHub. Nothing is installed.
# Set VALVALIA to a compiler built from the same commit to skip the bootstrap.
set -eu
cd "$(dirname "$0")"
commit=0d89dc42556dfaaf66a6a32aecacbed86f85d7ee
if [ -z "${VALVALIA:-}" ]; then
  if [ ! -x tool/valvalia ]; then
    mkdir -p build/compiler
    git -C build/compiler init -q
    git -C build/compiler fetch -q --depth 1 https://github.com/lkjsxc/valvalia "$commit"
    git -C build/compiler checkout -q --detach FETCH_HEAD
    [ "$(git -C build/compiler rev-parse HEAD)" = "$commit" ]
    (cd build/compiler && sh tools/bootstrap.sh)
    mkdir -p tool && cp build/compiler/target/valvalia tool/valvalia
  fi
  VALVALIA=tool/valvalia
fi
mkdir -p build
"$VALVALIA" build src/main.vva -o build/vvafs
sha256sum build/vvafs
if sha256sum -c vvafs.sha256 >/dev/null 2>&1; then echo "build/vvafs matches vvafs.sha256"
else echo "build/vvafs differs from vvafs.sha256: changed source, or not a reproducible build" >&2; exit 1; fi
