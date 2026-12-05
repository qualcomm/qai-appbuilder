param(
    [string]$Gpp = "",
    [string]$NlohmannInclude = ""
)

$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$service = (Resolve-Path (Join-Path $here "..\..")).Path
$out = Join-Path $service "tmp\inkling_stream"
New-Item -ItemType Directory -Force $out | Out-Null

if (-not $Gpp) {
    $cmd = Get-Command g++ -ErrorAction SilentlyContinue
    if ($cmd) {
        $Gpp = $cmd.Source
    } else {
        $programs = Join-Path $env:LOCALAPPDATA "Programs"
        $found = Get-ChildItem $programs -Directory -Filter "CLion*" -ErrorAction SilentlyContinue |
            ForEach-Object { Join-Path $_.FullName "bin\mingw\bin\g++.exe" } |
            Where-Object { Test-Path $_ } |
            Select-Object -First 1
        if ($found) { $Gpp = $found }
    }
}
if (-not $Gpp) { throw "g++ not found; pass -Gpp" }

if (-not $NlohmannInclude) {
    $candidates = @(
        $env:NLOHMANN_INCLUDE,
        (Join-Path $service "..\External\json\single_include"),
        (Join-Path $service "..\..\..\..\External\json\single_include"),
        (Join-Path $service "tmp\xmltc")
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path (Join-Path $candidate "nlohmann\json.hpp"))) {
            $NlohmannInclude = $candidate
            break
        }
    }
}
if (-not $NlohmannInclude) { throw "nlohmann/json.hpp not found; pass -NlohmannInclude" }

$processorDir = Join-Path $service "src\GenieAPIService\src\processor"
$exe = Join-Path $out "test_inkling_stream.exe"

& $Gpp -std=c++17 -O1 -Wall -Wextra -static-libgcc -static-libstdc++ -I $NlohmannInclude -I $processorDir `
    (Join-Path $here "test_inkling_stream.cpp") -o $exe
if ($LASTEXITCODE -ne 0) { throw "compile failed" }

$env:PATH = (Split-Path -Parent $Gpp) + ";" + $env:PATH
& $exe
exit $LASTEXITCODE
