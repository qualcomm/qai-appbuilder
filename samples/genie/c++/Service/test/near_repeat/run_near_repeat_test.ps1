param(
    [string]$Gpp = "",
    [switch]$SkipMutants
)

$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$service = (Resolve-Path (Join-Path $here "..\..")).Path
$ext = (Resolve-Path (Join-Path $service "..\External")).Path
$out = Join-Path $service "tmp\near_repeat"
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

$testSource = Join-Path $here "test_near_repeat.cpp"
$headerSource = Join-Path $handler "near_repeat.h"
$fixedSources = @(
    (Join-Path $handler "task_memo_builder.cpp"),
    (Join-Path $handler "task_memo_doc_scan.cpp"),
    (Join-Path $handler "task_memo_store.cpp"),
    (Join-Path $handler "tool_call_circuit_breaker_store.cpp"),
    (Join-Path $handler "tool_call_repetition_store.cpp"),
    (Join-Path $service "src\common\utils.cpp")
)

function Compile-Object([string]$Source, [string]$Object, [string]$FirstInclude = "") {
    $extra = @()
    if ($FirstInclude) { $extra = @("-I$FirstInclude") }
    & $Gpp -std=c++17 -O0 -DUSE_GGUF -D_WIN32_WINNT=0x0A00 @forced @extra @incArgs -c $Source -o $Object
    if ($LASTEXITCODE -ne 0) { throw "compile failed: $Source" }
}

$fixedObjects = @()
foreach ($s in $fixedSources) {
    $obj = Join-Path $out (([IO.Path]::GetFileNameWithoutExtension($s)) + ".o")
    Compile-Object $s $obj
    $fixedObjects += $obj
}

function Link-And-Run([string]$TestObject, [string]$Exe, [bool]$Quiet) {
    & $Gpp $TestObject @fixedObjects -static-libgcc -static-libstdc++ -o $Exe
    if ($LASTEXITCODE -ne 0) { throw "link failed: $Exe" }
    if ($Quiet) {
        & $Exe | Out-Null
    } else {
        & $Exe | Out-Host
    }
    return [int]$LASTEXITCODE
}

$baseObject = Join-Path $out "test_near_repeat.o"
Compile-Object $testSource $baseObject
$code = Link-And-Run $baseObject (Join-Path $out "test_near_repeat.exe") $false
if ($code -ne 0) {
    Write-Host "baseline run failed (exit $code)"
    exit $code
}

if ($SkipMutants) { exit 0 }

$mutants = @(
    @{ Name = "tool_name_not_compared"; Find = 'if (calls[i].name != calls[0].name)'; Replace = 'if (false)' },
    @{ Name = "shape_not_compared"; Find = 'else if (shape != skeleton)'; Replace = 'else if (false)' },
    @{ Name = "minority_series_allowed"; Find = ' || series.size() * 2 <= calls.size()'; Replace = '' },
    @{ Name = "plateau_counts_as_rising"; Find = 'if (!(series[i] > series[i - 1]))'; Replace = 'if (series[i] < series[i - 1])' },
    @{ Name = "plateau_counts_as_falling"; Find = 'if (!(series[i] < series[i - 1]))'; Replace = 'if (series[i] > series[i - 1])' },
    @{ Name = "no_advancing_leaf_allowed"; Find = 'if (!advancing)'; Replace = 'if (false)' },
    @{ Name = "falling_leaf_not_advancing"; Find = 'advancing = advancing || all_up || all_down;'; Replace = 'advancing = advancing || all_up;' },
    @{ Name = "rising_leaf_not_advancing"; Find = 'advancing = advancing || all_up || all_down;'; Replace = 'advancing = advancing || all_down;' },
    @{ Name = "object_numbers_kept_in_shape"; Find = 'if (it.value().is_number())'; Replace = 'if (false)' },
    @{ Name = "array_numbers_kept_in_shape"; Find = 'if (element.is_number())'; Replace = 'if (false)' },
    @{ Name = "empty_result_allowed"; Find = 'if (content.find_first_not_of(" \t\r\n") == std::string::npos)'; Replace = 'if (false)' },
    @{ Name = "failure_result_allowed"; Find = 'if (TaskMemoBuilder::LooksLikeToolFailure(content))'; Replace = 'if (false)' },
    @{ Name = "duplicate_results_allowed"; Find = 'if (!seen.insert(content).second)'; Replace = 'if (false)' },
    @{ Name = "tool_call_id_ignored"; Find = 'if (!call.id.empty() && !result_id.empty() && result_id != call.id)'; Replace = 'if (false)' },
    @{ Name = "user_boundary_ignored"; Find = 'if (role == "user")'; Replace = 'if (false)' },
    @{ Name = "progressing_flag_never_set"; Find = '*progressing = true;'; Replace = '*progressing = false;' },
    @{ Name = "min_prefix_removed"; Find = 'lcp < 24 ||'; Replace = '' },
    @{ Name = "sixty_percent_removed"; Find = 'lcp * 10 < shortest * 6'; Replace = 'false' },
    @{ Name = "identical_calls_not_skipped"; Find = 'all_same ||'; Replace = '' }
)

$original = [IO.File]::ReadAllText($headerSource)
$survivors = @()
foreach ($mutant in $mutants) {
    $count = ([regex]::Matches($original, [regex]::Escape($mutant.Find))).Count
    if ($count -ne 1) { throw "mutant $($mutant.Name): pattern matched $count times" }
    $dir = Join-Path $out ("mutant_" + $mutant.Name)
    New-Item -ItemType Directory -Force $dir | Out-Null
    $mutatedText = $original.Replace($mutant.Find, $mutant.Replace)
    [IO.File]::WriteAllText((Join-Path $dir "near_repeat.h"), $mutatedText, (New-Object Text.UTF8Encoding $false))
    $mutatedObject = Join-Path $dir "test_near_repeat.o"
    Compile-Object $testSource $mutatedObject $dir
    $mutantCode = Link-And-Run $mutatedObject (Join-Path $dir "test_near_repeat.exe") $true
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
