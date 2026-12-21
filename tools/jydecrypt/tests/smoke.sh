#!/bin/sh
# 用仓库内的旧版样例密文做一次最小自检。
set -eu

cd "$(dirname "$0")/.."

if [ ! -x bin/jydecrypt ]; then
  ./build.sh
fi

tmp="$(mktemp testdata/smoke.XXXXXX)"
trap 'rm -f "$tmp"' EXIT

./bin/jydecrypt --stdout testdata/sample_cipher.txt >"$tmp" 2>/dev/null
cmp "$tmp" testdata/sample_plain.json

echo "smoke OK: testdata/sample_cipher.txt -> testdata/sample_plain.json"
