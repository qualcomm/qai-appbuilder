param(
    [string]$Gpp = "",
    [switch]$SkipMutants
)

$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$service = (Resolve-Path (Join-Path $here "..\..")).Path
$out = Join-Path $service "tmp\spec_policy"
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

$contextDir = Join-Path $service "src\GenieAPIService\src\context"
$jsonDir = (Resolve-Path (Join-Path $service "..\External\json\single_include")).Path
$policySource = Join-Path $contextDir "llama_spec_policy.cpp"
$configHeader = Join-Path $contextDir "llama_speculative_config.h"
$testSource = Join-Path $here "test_spec_policy.cpp"

function Build-And-Run([string]$PolicySource, [string]$HeaderDir, [string]$Exe, [bool]$Quiet) {
    $includes = @()
    if ($HeaderDir) { $includes += @("-I", $HeaderDir) }
    $includes += @("-I", $contextDir, "-I", $jsonDir)
    & $Gpp -std=c++17 -O1 -Wall -Wextra -static-libgcc -static-libstdc++ @includes $testSource $PolicySource -o $Exe
    if ($LASTEXITCODE -ne 0) { throw "compile failed: $PolicySource" }
    if ($Quiet) {
        & $Exe | Out-Null
    } else {
        & $Exe | Out-Host
    }
    return [int]$LASTEXITCODE
}

$exe = Join-Path $out "test_spec_policy.exe"
$code = Build-And-Run $policySource "" $exe $false
if ($code -ne 0) {
    Write-Host "baseline run failed (exit $code)"
    exit $code
}

if ($SkipMutants) { exit 0 }

$mutants = @(
    @{ Name = "free_ignores_path"; Target = "cpp"; Find = "mode.draft_free = present && draft_path.empty() && IsDraftFreeSpecType(spec_type);"; Replace = "mode.draft_free = present && IsDraftFreeSpecType(spec_type);" },
    @{ Name = "file_mode_loses_to_free_type"; Target = "cpp"; Find = "mode.draft_file = present && !draft_path.empty();"; Replace = "mode.draft_file = present && !draft_path.empty() && !IsDraftFreeSpecType(spec_type);" },
    @{ Name = "dflash_counts_as_free"; Target = "cpp"; Find = '"draft-mtp", "ngram-simple"'; Replace = '"draft-mtp", "draft-dflash", "ngram-simple"' },
    @{ Name = "list_needs_only_one_free_token"; Target = "cpp"; Find = "if (!IsDraftFreeToken(token))"; Replace = "if (IsDraftFreeToken(token))" },
    @{ Name = "mtp_flag_without_token"; Target = "cpp"; Find = 'mode.mtp = mode.draft_free && SpecTypeContains(spec_type, "draft-mtp");'; Replace = "mode.mtp = mode.draft_free;" },
    @{ Name = "zero_n_max_kept"; Target = "cpp"; Find = "return configured_n_max > 0 ? configured_n_max : kLlamaDefaultDraftNMax;"; Replace = "return configured_n_max >= 0 ? configured_n_max : kLlamaDefaultDraftNMax;" },
    @{ Name = "p_min_always_passed"; Target = "cpp"; Find = "if (p_min > 0.0)"; Replace = "if (p_min >= 0.0)" },
    @{ Name = "n_max_always_passed"; Target = "cpp"; Find = "if (n_max > 0)"; Replace = "if (n_max >= 0)" },
    @{ Name = "ngram_keys_always_passed"; Target = "cpp"; Find = 'if (SpecTypeContains(spec_type, "ngram-mod"))'; Replace = "if (true)" },
    @{ Name = "type_list_not_normalised"; Target = "cpp"; Find = 'args = {"--spec-type", joined}'; Replace = 'args = {"--spec-type", spec_type}' },
    @{ Name = "split_keeps_blanks"; Target = "cpp"; Find = "const std::string token = Trim(spec_type.substr(begin, end - begin));"; Replace = "const std::string token = spec_type.substr(begin, end - begin);" },
    @{ Name = "contains_matches_prefix"; Target = "cpp"; Find = "if (token == name)"; Replace = "if (token.compare(0, name.size(), name) == 0)" },
    @{ Name = "clear_always"; Target = "h"; Find = "if (mode().draft_free)"; Replace = "if (true)" },
    @{ Name = "clear_never"; Target = "h"; Find = "            present = false;"; Replace = "            present = present;" },
    @{ Name = "mode_ignores_spec_type"; Target = "h"; Find = "return llama_spec::ResolveSpecMode(present, path, spec_type);"; Replace = "return llama_spec::ResolveSpecMode(present, path, std::string());" }
)

$policyOriginal = [IO.File]::ReadAllText($policySource)
$headerOriginal = [IO.File]::ReadAllText($configHeader)
$survivors = @()
foreach ($mutant in $mutants) {
    $original = if ($mutant.Target -eq "h") { $headerOriginal } else { $policyOriginal }
    $count = ([regex]::Matches($original, [regex]::Escape($mutant.Find))).Count
    if ($count -ne 1) { throw "mutant $($mutant.Name): pattern matched $count times" }
    $dir = Join-Path $out ("mutant_" + $mutant.Name)
    New-Item -ItemType Directory -Force $dir | Out-Null
    $mutated = $original.Replace($mutant.Find, $mutant.Replace)
    $utf8 = New-Object Text.UTF8Encoding $false
    $mutatedPolicy = $policySource
    $headerDir = ""
    if ($mutant.Target -eq "h") {
        [IO.File]::WriteAllText((Join-Path $dir "llama_speculative_config.h"), $mutated, $utf8)
        $headerDir = $dir
    } else {
        $mutatedPolicy = Join-Path $dir "llama_spec_policy.cpp"
        [IO.File]::WriteAllText($mutatedPolicy, $mutated, $utf8)
    }
    $mutantExe = Join-Path $dir "test_spec_policy.exe"
    $mutantCode = Build-And-Run $mutatedPolicy $headerDir $mutantExe $true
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
