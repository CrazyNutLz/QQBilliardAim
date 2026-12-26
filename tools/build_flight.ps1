$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$zig = Join-Path $root 'work/tools/compiler/ziglang/zig.exe'
if (!(Test-Path -LiteralPath $zig)) { $zig = 'zig' }
New-Item -ItemType Directory -Path (Join-Path $root 'work') -Force | Out-Null
Push-Location $root
try {
    & $zig cc -c -O3 -ffp-contract=off -fno-math-errno -march=x86_64 research/flight.c -o work/flight.obj
    if ($LASTEXITCODE) { throw 'flight compilation failed' }
    & $zig lld-link /dll /noentry /out:research/flight.dll /implib:work/flight.lib work/flight.obj
    if ($LASTEXITCODE) { throw 'flight linking failed' }
} finally {
    Pop-Location
}
