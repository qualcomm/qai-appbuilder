param(
    [string]$Gpp = "",
    [switch]$SkipMutants
)

$ErrorActionPreference = "Stop"

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$service = (Resolve-Path (Join-Path $here "..\..")).Path
$out = Join-Path $service "tmp\moe_placement"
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
$source = Join-Path $contextDir "llama_moe_placement.cpp"
$testSource = Join-Path $here "test_moe_placement.cpp"

function Build-And-Run([string]$PlacementSource, [string]$Exe, [bool]$Quiet) {
    & $Gpp -std=c++17 -O1 -Wall -Wextra -static-libgcc -static-libstdc++ -I $contextDir $testSource $PlacementSource -o $Exe
    if ($LASTEXITCODE -ne 0) { throw "compile failed: $PlacementSource" }
    if ($Quiet) {
        & $Exe | Out-Null
    } else {
        & $Exe | Out-Host
    }
    return [int]$LASTEXITCODE
}

$exe = Join-Path $out "test_moe_placement.exe"
$code = Build-And-Run $source $exe $false
if ($code -ne 0) {
    Write-Host "baseline run failed (exit $code)"
    exit $code
}

if ($SkipMutants) { exit 0 }

$mutants = @(
    @{ Name = "ignore_safety_margin"; Find = "if (result.gpu_bytes + in.safety_bytes <= in.gpu_budget_bytes)"; Replace = "if (result.gpu_bytes <= in.gpu_budget_bytes)" },
    @{ Name = "never_try_all_cpu"; Find = "for (uint32_t n = 0; n <= in.n_layers; ++n)"; Replace = "for (uint32_t n = 0; n < in.n_layers; ++n)" },
    @{ Name = "explicit_not_clamped"; Find = "fill(std::min<uint32_t>(static_cast<uint32_t>(in.explicit_cpu_layers), in.n_layers));"; Replace = "fill(static_cast<uint32_t>(in.explicit_cpu_layers) > in.n_layers ? in.n_layers + 1 : static_cast<uint32_t>(in.explicit_cpu_layers));" },
    @{ Name = "cpu_bytes_wrong_side"; Find = "result.cpu_bytes = expert_total - expert_suffix[n];"; Replace = "result.cpu_bytes = expert_suffix[n];" },
    @{ Name = "dense_not_rejected"; Find = "if (in.expert_count == 0)"; Replace = "if (false)" },
    @{ Name = "tensor_suffix_unchecked"; Find = "if (end == tensor_name.size() || tensor_name[end] == '.')"; Replace = "if (true)" },
    @{ Name = "ncmoe_not_detected"; Find = '"--n-cpu-moe", "-cmoe"'; Replace = '"--n-cpu-moe-x", "-cmoe"' },
    @{ Name = "equals_form_not_stripped"; Find = "arg.substr(0, arg.find('='))"; Replace = "arg" },
    @{ Name = "ckpt_ignored"; Find = "in.compute_bytes + in.ckpt_bytes;"; Replace = "in.compute_bytes;" },
    @{ Name = "unknown_budget_planned"; Find = "if (in.gpu_budget_bytes == 0)"; Replace = "if (false)" },
    @{ Name = "nextn_not_subtracted"; Find = "return file_block_count - nextn_layers;"; Replace = "return file_block_count;" },
    @{ Name = "mtp_flag_ignored"; Find = "if (keep_nextn_blocks || nextn_layers >= file_block_count)"; Replace = "if (nextn_layers >= file_block_count)" },
    @{ Name = "nextn_above_count_unguarded"; Find = "|| nextn_layers >= file_block_count)"; Replace = ")" },
    @{ Name = "unloaded_tensors_counted"; Find = "if (ParseBlockIndex(tensor.name, &block) && block >= loaded)"; Replace = "if (false)" },
    @{ Name = "expert_table_untrimmed"; Find = "ledger.expert_bytes_per_layer.assign(loaded, 0);"; Replace = "ledger.expert_bytes_per_layer.assign(file_block_count, 0);" },
    @{ Name = "unloaded_count_not_reported"; Find = "ledger.unloaded_blocks = file_block_count - loaded;"; Replace = "ledger.unloaded_blocks = 0;" },
    @{ Name = "host_input_ignored"; Find = "const uint64_t host_input_bytes = has_output_weight ? token_embd_bytes : 0;"; Replace = "const uint64_t host_input_bytes = 0;" },
    @{ Name = "tied_embeddings_treated_as_host"; Find = "has_output_weight ? token_embd_bytes : 0"; Replace = "token_embd_bytes" },
    @{ Name = "mtp_rs_not_scaled"; Find = "in.rs_bytes += in.rs_bytes * rollback_rows;"; Replace = "in.rs_bytes += 0;" },
    @{ Name = "mtp_kv_not_added"; Find = "in.kv_bytes += in.kv_bytes / kMtpKvFractionDivisor;"; Replace = "in.kv_bytes += 0;" },
    @{ Name = "mtp_compute_not_added"; Find = "in.compute_bytes += in.compute_bytes / kMtpComputeFractionDivisor;"; Replace = "in.compute_bytes += 0;" },
    @{ Name = "mtp_negative_n_wraps"; Find = "draft_n_max > 0 ? static_cast<uint64_t>(draft_n_max) : 0"; Replace = "static_cast<uint64_t>(draft_n_max)" },
    @{ Name = "whole_layer_ngl_off_by_one"; Find = "return static_cast<int>(file_block_count) + 1 - n_cpu_moe;"; Replace = "return static_cast<int>(file_block_count) - n_cpu_moe;" },
    @{ Name = "whole_layer_block_count_not_guarded"; Find = "if (n_cpu_moe <= 0 || static_cast<uint32_t>(n_cpu_moe) >= file_block_count)"; Replace = "if (n_cpu_moe <= 0)" },
    @{ Name = "whole_layer_zero_n_applied"; Find = "if (n_cpu_moe <= 0 || static_cast<uint32_t>(n_cpu_moe) >= file_block_count)"; Replace = "if (n_cpu_moe < 0 || static_cast<uint32_t>(n_cpu_moe) >= file_block_count)" },
    @{ Name = "whole_layer_mode_always_on"; Find = 'return mode == "layers";'; Replace = "return true;" }
)

$original = [IO.File]::ReadAllText($source)
$survivors = @()
foreach ($mutant in $mutants) {
    $count = ([regex]::Matches($original, [regex]::Escape($mutant.Find))).Count
    if ($count -ne 1) { throw "mutant $($mutant.Name): pattern matched $count times" }
    $dir = Join-Path $out ("mutant_" + $mutant.Name)
    New-Item -ItemType Directory -Force $dir | Out-Null
    $mutated = $original.Replace($mutant.Find, $mutant.Replace)
    $mutatedSource = Join-Path $dir "llama_moe_placement.cpp"
    [IO.File]::WriteAllText($mutatedSource, $mutated, (New-Object Text.UTF8Encoding $false))
    $mutantExe = Join-Path $dir "test_moe_placement.exe"
    $mutantCode = Build-And-Run $mutatedSource $mutantExe $true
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
