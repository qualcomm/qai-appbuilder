param(
    [string]$Gpp = "",
    [string]$NlohmannInclude = ""
)

$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$service = (Resolve-Path (Join-Path $here "..\..")).Path
$out = Join-Path $service "tmp\tool_call_xml_codec"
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

$responseDir = Join-Path $service "src\GenieAPIService\src\response"
$exe = Join-Path $out "test_tool_call_xml.exe"
$cases = Join-Path $out "cases.json"

python (Join-Path $here "gen_golden.py") --out $cases
if ($LASTEXITCODE -ne 0) { throw "golden generation failed" }

& $Gpp -std=c++17 -O1 -Wall -Wextra -static-libgcc -static-libstdc++ -I $NlohmannInclude -I $responseDir `
    (Join-Path $here "test_tool_call_xml.cpp") (Join-Path $responseDir "tool_call_xml.cpp") -o $exe
if ($LASTEXITCODE -ne 0) { throw "compile failed" }

$env:PATH = (Split-Path -Parent $Gpp) + ";" + $env:PATH
& $exe $cases
exit $LASTEXITCODE
