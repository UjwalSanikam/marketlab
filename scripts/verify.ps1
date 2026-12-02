$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
if ($LASTEXITCODE) { exit $LASTEXITCODE }
cmake --build build
if ($LASTEXITCODE) { exit $LASTEXITCODE }
ctest --test-dir build --output-on-failure
if ($LASTEXITCODE) { exit $LASTEXITCODE }
& .venv/Scripts/python.exe -m pytest -q
if ($LASTEXITCODE) { exit $LASTEXITCODE }
& .venv/Scripts/python.exe -m marketlab demo --output scratch/verified-demo
exit $LASTEXITCODE
