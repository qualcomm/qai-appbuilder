param(
    [string]$Gpp = "",
    [switch]$SkipMutants
)

$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$service = (Resolve-Path (Join-Path $here "..\..")).Path
$ext = (Resolve-Path (Join-Path $service "..\External")).Path
$out = Join-Path $service "tmp\task_memo_failure"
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
$env:PATH = (Split-Path -Parent $Gpp) + ";" + $env:PATH

$llama = Join-Path $ext "llama.cpp"
$src = Join-Path $service "src\GenieAPIService\src"
$handler = Join-Path $src "chat_request_handler"
$inc = @(
    (Join-Path $service "src\common"),
    "$llama\include", "$llama\ggml\include", "$llama\common", "$llama\src", "$llama\vendor",
    "$ext\json\single_include", "$ext\cpp-httplib",
    $src, "$src\context", "$src\model", $handler, "$src\watermark"
)
$incArgs = $inc | ForEach-Object { "-I$_" }
$forced = @("-include", "cstdint", "-include", "cstddef", "-include", "cstring", "-include", "condition_variable", "-include", "mutex")

$builderSource = Join-Path $handler "task_memo_builder.cpp"
$testSource = Join-Path $here "test_task_memo_failure.cpp"
$fixedSources = @(
    $testSource,
    (Join-Path $handler "task_memo_doc_scan.cpp"),
    (Join-Path $handler "task_memo_store.cpp"),
    (Join-Path $handler "tool_call_circuit_breaker_store.cpp"),
    (Join-Path $handler "tool_call_repetition_store.cpp"),
    (Join-Path $service "src\common\utils.cpp")
)

function Compile-Object([string]$Source, [string]$Object) {
    & $Gpp -std=c++17 -O0 -DUSE_GGUF -D_WIN32_WINNT=0x0A00 @forced @incArgs -c $Source -o $Object
    if ($LASTEXITCODE -ne 0) { throw "compile failed: $Source" }
}

$fixedObjects = @()
foreach ($s in $fixedSources) {
    $obj = Join-Path $out (([IO.Path]::GetFileNameWithoutExtension($s)) + ".o")
    Compile-Object $s $obj
    $fixedObjects += $obj
}

function Link-And-Run([string]$BuilderObject, [string]$Exe, [bool]$Quiet) {
    & $Gpp @fixedObjects $BuilderObject -static-libgcc -static-libstdc++ -o $Exe
    if ($LASTEXITCODE -ne 0) { throw "link failed: $Exe" }
    if ($Quiet) {
        & $Exe | Out-Null
    } else {
        & $Exe | Out-Host
    }
    return [int]$LASTEXITCODE
}

$baseObject = Join-Path $out "task_memo_builder.o"
Compile-Object $builderSource $baseObject
$code = Link-And-Run $baseObject (Join-Path $out "test_task_memo_failure.exe") $false
if ($code -ne 0) {
    Write-Host "baseline run failed (exit $code)"
    exit $code
}

if ($SkipMutants) { exit 0 }

$mutants = @(
    @{ Name = "tool_error_prefix_missing"; Find = '{ "[tool_error]", "[guardrail_blocked]"'; Replace = '{ "[guardrail_blocked]"' },
    @{ Name = "guardrail_prefix_missing"; Find = '"[guardrail_blocked]", '; Replace = '' },
    @{ Name = "disabled_prefix_missing"; Find = ', "[tool_disabled]" }'; Replace = ' }' },
    @{ Name = "wrapper_not_skipped"; Find = 'while (pos != std::string::npos && content.compare(pos, wrapper_len, kWrapper) == 0)'; Replace = 'while (false)' },
    @{ Name = "prefix_matched_anywhere"; Find = 'if (content.compare(pos, strlen(prefix), prefix) == 0)'; Replace = 'if (content.find(prefix) != std::string::npos)' },
    @{ Name = "prefix_ignored_by_looks_like_failure"; Find = "if (HasToolFailurePrefix(content))`r`n            return true;"; Replace = "if (false)`r`n            return true;" },
    @{ Name = "first_line_branch_removed"; Find = 'if (HasToolFailurePrefix(content)) {'; Replace = 'if (false) {' },
    @{ Name = "first_line_not_clipped"; Find = 'return safe_utf8_truncate(trimmed, 110, "");'; Replace = 'return trimmed;' }
)

$original = [IO.File]::ReadAllText($builderSource)
$survivors = @()
foreach ($mutant in $mutants) {
    $count = ([regex]::Matches($original, [regex]::Escape($mutant.Find))).Count
    if ($count -ne 1) { throw "mutant $($mutant.Name): pattern matched $count times" }
    $dir = Join-Path $out ("mutant_" + $mutant.Name)
    New-Item -ItemType Directory -Force $dir | Out-Null
    $mutatedSource = Join-Path $dir "task_memo_builder.cpp"
    [IO.File]::WriteAllText($mutatedSource, $original.Replace($mutant.Find, $mutant.Replace), (New-Object Text.UTF8Encoding $false))
    $mutatedObject = Join-Path $dir "task_memo_builder.o"
    Compile-Object $mutatedSource $mutatedObject
    $mutantCode = Link-And-Run $mutatedObject (Join-Path $dir "test_task_memo_failure.exe") $true
    if ($mutantCode -eq 0) {
        $survivors += $mutant.Name
        Write-Host "SURVIVED $($mutant.Name)"
    } else {
        Write-Host "killed   $($mutant.Name)"
    }
}

if ($survivors.Count -gt 0) {
    Write-Host ("surviving mutants: " + ($survivors -join ", "))
    exit 1
}
Write-Host ("all " + $mutants.Count + " mutants killed")
exit 0
