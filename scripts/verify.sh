#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j2
ctest --test-dir build --output-on-failure
python -m pytest -q
python -m marketlab demo --output scratch/verified-demo
