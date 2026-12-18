#!/usr/bin/env bash
# Check consumers of the official Linux libCom without the PVXS link line.
set -euo pipefail
base=${1:?supply the built EPICS Base directory}
arch=$(perl "$base/lib/perl/EpicsHostArch.pl")
lib="$base/lib/$arch"
work=$(mktemp -d)
trap 'rm -f "$work/consumer"; rmdir "$work"' EXIT
for suffix in so a; do
    "${CXX:-c++}" -std=c++17 -I"$base/include" -I"$base/include/os/Linux" \
        -I"$base/include/compiler/gcc" "$(dirname "$0")/base_access_link.cpp" \
        "$lib/libCom.$suffix" -Wl,-rpath,"$lib" -pthread -ldl -lrt -lreadline -o "$work/consumer"
    "$work/consumer"
    printf 'Access policy reload passed with libCom.%s\n' "$suffix"
done
