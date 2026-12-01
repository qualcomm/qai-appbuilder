param(
    [string]$Gpp = "",
    [switch]$SkipMutants
)

$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$service = (Resolve-Path (Join-Path $here "..\..")).Path
$out = Join-Path $service "tmp\intent_recovery"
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

$responseDir = Join-Path $service "src\GenieAPIService\src\response"
$header = Join-Path $responseDir "intent_recovery.h"
$testSource = Join-Path $here "test_intent_recovery.cpp"

function Build-And-Run([string]$HeaderDir, [string]$Exe, [bool]$Quiet) {
    & $Gpp -std=c++17 -O1 -Wall -Wextra -static-libgcc -static-libstdc++ -I $HeaderDir $testSource -o $Exe
    if ($LASTEXITCODE -ne 0) { throw "compile failed: $HeaderDir" }
    if ($Quiet) {
        & $Exe | Out-Null
    } else {
        & $Exe | Out-Host
    }
    return [int]$LASTEXITCODE
}

$exe = Join-Path $out "test_intent_recovery.exe"
$code = Build-And-Run $responseDir $exe $false
if ($code -ne 0) {
    Write-Host "baseline run failed (exit $code)"
    exit $code
}

if ($SkipMutants) { exit 0 }

$q = [string][char]34
$mutants = New-Object System.Collections.ArrayList
function Add-Mutant([string]$Name, [string]$Find, [string]$Replace) {
    [void]$mutants.Add(@{ Name = $Name; Find = $Find; Replace = $Replace })
}

Add-Mutant "max_chars_ge" 'if (detail::CountCodePoints(text) > kMaxReplyChars)' 'if (detail::CountCodePoints(text) >= kMaxReplyChars)'
Add-Mutant "bytes_not_code_points" 'if (detail::CountCodePoints(text) > kMaxReplyChars)' 'if (text.size() > kMaxReplyChars)'
Add-Mutant "max_chars_huge" 'constexpr size_t kMaxReplyChars = 400;' 'constexpr size_t kMaxReplyChars = 4000;'
Add-Mutant "max_lines_huge" 'constexpr size_t kMaxReplyLines = 3;' 'constexpr size_t kMaxReplyLines = 30;'
Add-Mutant "lines_strict" 'return lines > 0 && lines <= kMaxReplyLines;' 'return lines > 0 && lines < kMaxReplyLines;'
Add-Mutant "no_ascii_question" '"?",' '"~~~",'
Add-Mutant "no_fullwidth_question" '"\xEF\xBC\x9F"};' '"~~~"};'
Add-Mutant "no_fence" '{"```",' '{"~~~",'
Add-Mutant "no_tool_call_open_tag" '"<tool_call",' '"~~~",'
Add-Mutant "no_tool_call_close_tag" '"</tool_call",' '"~~~",'
Add-Mutant "no_function_tag" '"<function=",' '"~~~",'
Add-Mutant "no_parameter_tag" '"<parameter=",' '"~~~",'
Add-Mutant "no_think_open_tag" '"<think",' '"~~~",'
Add-Mutant "no_think_close_tag" '"</think",' '"~~~",'
Add-Mutant "no_name_key" '"{\"name\"",' '"~~~",'
Add-Mutant "no_arguments_key" '"\"arguments\"",' '"~~~",'
Add-Mutant "no_table_rule" "if (line[0] == '|')" 'if (false)'
Add-Mutant "no_dash_bullet" 'StartsWith(line, "- ") || ' ''
Add-Mutant "no_star_bullet" 'StartsWith(line, "* ") || ' ''
Add-Mutant "no_dot_bullet" ' || StartsWith(line, "\xE2\x80\xA2")' ''
Add-Mutant "no_numbered_rule" 'return digits > 0 && digits + 1 < line.size()' 'return false && digits + 1 < line.size()'
Add-Mutant "no_numbered_paren" " || line[digits] == ')')" ')'
Add-Mutant "colon_not_terminal" " || text[text.size() - 1 - count] == ':'" ''
Add-Mutant "ellipsis_not_terminal" 'if (text.size() >= 3 && text.compare(text.size() - 3, 3, "\xE2\x80\xA6") == 0)' 'if (false)'
Add-Mutant "terminal_optional" 'if (terminal == 0 || terminal >= text.size())' 'if (terminal >= text.size())'
Add-Mutant "no_punctuation_boundary" "if ((c == '.' || c == '!' || c == ':' || c == ';') && i < body.size() && IsSpace(body[i]))" 'if (false)'
Add-Mutant "no_newline_boundary" "if (c == '\n')" 'if (false)'
Add-Mutant "whole_text_as_sentence" 'return body.substr(start);' 'return body;'
Add-Mutant "negative_phrases_never_match" 'if (Contains(sentence, phrase))' 'if (false)'
Add-Mutant "forbidden_markers_off" 'if (detail::HasForbiddenMarker(text))' 'if (false)'
Add-Mutant "shape_check_off" 'if (!detail::ShapeIsShortProse(text))' 'if (false)'
Add-Mutant "negative_check_skipped" 'if (detail::HasNegativePhrase(sentence))' 'if (false)'
Add-Mutant "connectors_not_stripped" 'if (!StripConnector(sentence))' 'if (true)'
Add-Mutant "one_connector_only" 'round < 2' 'round < 1'
Add-Mutant "modal_without_connector" 'if (connector_seen)' 'if (true)'
Add-Mutant "connector_comma_kept" "if (!word.empty() && word.back() == ',')" 'if (false)'
Add-Mutant "whitespace_not_collapsed" 'pending_space = !out.empty();' 'pending_space = false;'
Add-Mutant "curly_quotes_not_apostrophes" '(static_cast<unsigned char>(text[i + 2]) == 0x99 || static_cast<unsigned char>(text[i + 2]) == 0x98)' 'false'
Add-Mutant "left_quote_not_apostrophe" ' || static_cast<unsigned char>(text[i + 2]) == 0x98' ''
Add-Mutant "no_lowercase" "c = static_cast<unsigned char>(c + ('a' - 'A'));" 'c = static_cast<unsigned char>(c);'
Add-Mutant "markup_not_stripped" "while (!out.empty() && (out[0] == '*' || out[0] == '_' || out[0] == '>' || out[0] == '#' || out[0] == ' '))" 'while (false)'
Add-Mutant "star_not_stripped" "out[0] == '*' || " ''
Add-Mutant "underscore_not_stripped" "out[0] == '_' || " ''
Add-Mutant "quote_not_stripped" "out[0] == '>' || " ''
Add-Mutant "hash_not_stripped" "out[0] == '#' || " ''
Add-Mutant "gate_ignores_enabled" 'if (!gate.enabled || ' 'if ('
Add-Mutant "gate_ignores_tools" '!gate.request_has_tools || ' ''
Add-Mutant "gate_ignores_tool_call" 'gate.tool_call_seen || ' ''
Add-Mutant "gate_ignores_cut_short" ' || gate.generation_cut_short' ''
Add-Mutant "gate_ignores_retry_used" '|| gate.retry_used)' ')'
Add-Mutant "classifier_ignored" 'return LooksLikeUnfulfilledIntent(reply_without_think);' 'return true;'

$phrases = @("let me know", "feel free", "happy to", "glad to", "i will not", "i'll not", "i will be ", "i'll be ",
    "i need to know", "i need to ask", "i should note", "i should mention", "i should point", "i should clarify",
    "i hope", "hope this")
foreach ($p in $phrases) {
    Add-Mutant ("phrase_" + $p.Trim().Replace(" ", "_").Replace("'", "")) ($q + $p + $q) ($q + "~~~" + $q)
}
$starters = @("let me ", "let's ", "i'll ", "i will ", "i'm going to ", "i am going to ", "i need to ", "i should ",
    "i have to ", "i must ")
foreach ($s in $starters) {
    Add-Mutant ("starter_" + $s.Trim().Replace(" ", "_").Replace("'", "")) ($q + $s + $q) ($q + "~~~" + $q)
}
$connectors = @("now", "next", "then", "first", "okay", "ok", "alright", "so", "great", "good", "perfect")
foreach ($c in $connectors) {
    Add-Mutant ("connector_" + $c) ($q + $c + $q) ($q + "~~~" + $q)
}

$original = [IO.File]::ReadAllText($header)
$dir = Join-Path $out "mutant"
New-Item -ItemType Directory -Force $dir | Out-Null
$utf8 = New-Object Text.UTF8Encoding $false
$survivors = @()
foreach ($mutant in $mutants) {
    $count = ([regex]::Matches($original, [regex]::Escape($mutant.Find))).Count
    if ($count -ne 1) { throw "mutant $($mutant.Name): pattern matched $count times" }
    $mutated = $original.Replace($mutant.Find, $mutant.Replace)
    [IO.File]::WriteAllText((Join-Path $dir "intent_recovery.h"), $mutated, $utf8)
    $mutantExe = Join-Path $dir "test_intent_recovery.exe"
    $mutantCode = Build-And-Run $dir $mutantExe $true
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
