#!/bin/sh
# 在 macOS 上构建 jydecrypt。默认输出 tools/jydecrypt/bin/jydecrypt。
set -eu

cd "$(dirname "$0")"

CXX="${CXX:-clang++}"
OUT="${OUT:-bin/jydecrypt}"

mkdir -p "$(dirname "$OUT")"

# 尝试构建 arm64 + x86_64 通用二进制；如果当前工具链不支持，退回当前架构。
if "$CXX" -std=c++17 -O2 -Wall -Wextra -arch arm64 -arch x86_64 jydecrypt.cpp -o "$OUT" 2>/dev/null; then
  :
else
  "$CXX" -std=c++17 -O2 -Wall -Wextra jydecrypt.cpp -o "$OUT"
fi

echo "built: $OUT"
