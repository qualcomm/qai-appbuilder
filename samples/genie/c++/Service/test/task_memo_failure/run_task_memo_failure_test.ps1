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
$scanSource = Join-Path $handler "task_memo_doc_scan.cpp"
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

function Link-And-Run([string]$BuilderObject, [string]$Exe, [bool]$Quiet, [string]$ScanObject = "") {
    $objects = $fixedObjects
    if ($ScanObject) {
        $objects = $fixedObjects | ForEach-Object { if ($_ -like "*task_memo_doc_scan.o") { $ScanObject } else { $_ } }
    }
    & $Gpp @objects $BuilderObject -static-libgcc -static-libstdc++ -o $Exe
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
    @{ Name = "first_line_not_clipped"; Find = 'return safe_utf8_truncate(trimmed, 110, "");'; Replace = 'return trimmed;' },
    @{ Name = "exec_cache_never_invalidated"; Find = '} else if (!tool_name.empty() && ChangesWorkspace(tool_name)) {'; Replace = '} else if (false) {' },
    @{ Name = "failed_read_survives_success"; Find = 'task_memo_scan::ClearFailedRead(entry["failed_reads"], read_key);'; Replace = ';' },
    @{ Name = "escaped_quote_ends_command"; Find = 'if (assistant_content[i] == ''\\'') {'; Replace = 'if (false) {' },
    @{ Name = "workspace_change_ignored"; Find = 'return changes || !reads;'; Replace = 'return changes;' },
    @{ Name = "every_tool_changes_workspace"; Find = 'return changes || !reads;'; Replace = 'return true;' },
    @{ Name = "failure_without_tool_prefix_recorded"; Find = 'else if (HasToolFailurePrefix(m.content)) {'; Replace = 'else if (true) {' },
    @{ Name = "write_keeps_failed_read"; Find = 'task_memo_scan::ClearFailedRead(entry["failed_reads"], query_path);'; Replace = ';' },
    @{ Name = "newline_not_separator"; Target = "scan"; Find = 'return c == ''&'' || c == ''|'' || c == '';'' || c == ''\n'' || c == ''\r'';'; Replace = 'return c == ''&'' || c == ''|'' || c == '';'';' },
    @{ Name = "redirect_target_unchecked"; Target = "scan"; Find = 'if (target != "nul" && target != "/dev/null")'; Replace = 'if (false)' },
    @{ Name = "backtick_allowed"; Target = "scan"; Find = 'lower.find(''`'') != std::string::npos || '; Replace = '' },
    @{ Name = "print_without_python"; Target = "scan"; Find = 'IsPythonLauncher(token) && HasPrintCall'; Replace = 'HasPrintCall' },
    @{ Name = "print_word_boundary_ignored"; Target = "scan"; Find = 'if (!(std::isalnum(static_cast<unsigned char>(before)) || before == ''_'' || before == ''.''))'; Replace = 'if (true)' },
    @{ Name = "single_quote_separator_allowed"; Target = "scan"; Find = 'if (IsShellSeparator(c) || c == ''<'' || c == ''>'')'; Replace = 'if (false)' },
    @{ Name = "write_text_marker_missing"; Target = "scan"; Find = '"write_text", '; Replace = '' },
    @{ Name = "cd_prefix_with_separator_stripped"; Target = "scan"; Find = 'if (c == ''&'' || c == ''|'' || c == '';'' || c == ''<'' || c == ''>'' || c == ''\n'' || c == ''\r'' || c == ''`'' || c == ''$'')'; Replace = 'if (false)' },
    @{ Name = "failed_path_ref_registered_again"; Target = "scan"; Find = 'already_failed = PathMatches(ref.path, it.key());'; Replace = 'already_failed = false;' },
    @{ Name = "failed_reads_unbounded"; Target = "scan"; Find = 'while (failed.size() > cap)'; Replace = 'while (false)' }
)

$originalScan = [IO.File]::ReadAllText($scanSource)

$original = [IO.File]::ReadAllText($builderSource)
$survivors = @()
foreach ($mutant in $mutants) {
    $isScan = $mutant.Target -eq "scan"
    $text = if ($isScan) { $originalScan } else { $original }
    $count = ([regex]::Matches($text, [regex]::Escape($mutant.Find))).Count
    if ($count -ne 1) { throw "mutant $($mutant.Name): pattern matched $count times" }
    $dir = Join-Path $out ("mutant_" + $mutant.Name)
    New-Item -ItemType Directory -Force $dir | Out-Null
    $mutatedText = $text.Replace($mutant.Find, $mutant.Replace)
    if ($isScan) {
        $mutatedSource = Join-Path $dir "task_memo_doc_scan.cpp"
        [IO.File]::WriteAllText($mutatedSource, $mutatedText, (New-Object Text.UTF8Encoding $false))
        $mutatedScanObject = Join-Path $dir "task_memo_doc_scan.o"
        Compile-Object $mutatedSource $mutatedScanObject
        $mutantCode = Link-And-Run $baseObject (Join-Path $dir "test_task_memo_failure.exe") $true $mutatedScanObject
    } else {
        $mutatedSource = Join-Path $dir "task_memo_builder.cpp"
        [IO.File]::WriteAllText($mutatedSource, $mutatedText, (New-Object Text.UTF8Encoding $false))
        $mutatedObject = Join-Path $dir "task_memo_builder.o"
        Compile-Object $mutatedSource $mutatedObject
        $mutantCode = Link-And-Run $mutatedObject (Join-Path $dir "test_task_memo_failure.exe") $true
    }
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
