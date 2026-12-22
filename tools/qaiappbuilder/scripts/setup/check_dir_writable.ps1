# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
# check_dir_writable.ps1 -Path <dir>
# Exit 0 when <dir> can be created and written (a temp file is created and deleted), and - when uv's <dir>\.lock
# already exists - opened for writing. Exit 1 otherwise ("Access is denied" / os error 5 seen on shared uv caches
# created by another account or an elevated run). ASCII only.
param([Parameter(Mandatory = $true)][string]$Path)
$ErrorActionPreference = 'Stop'
try {
    if (-not (Test-Path -LiteralPath $Path)) { New-Item -ItemType Directory -Force -Path $Path | Out-Null }
    $t = Join-Path $Path ('.qai_write_test_{0}.tmp' -f [guid]::NewGuid().ToString('N'))
    [IO.File]::WriteAllText($t, 'x')
    Remove-Item -LiteralPath $t -Force
    $lock = Join-Path $Path '.lock'
    if (Test-Path -LiteralPath $lock) {
        $fs = [IO.File]::Open($lock, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::ReadWrite)
        $fs.Close()
    }
    exit 0
} catch {
    Write-Host ("[WARN] not writable: {0} ({1})" -f $Path, $_.Exception.Message)
    exit 1
}
