# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
<#
.SYNOPSIS
    Network preflight + proxy/mirror resolution for _setup_env.bat.

.DESCRIPTION
    Probes the hosts the installer needs, decides proxy + mirror settings and
    writes them as `set "NAME=value"` lines into a .bat fragment that the
    caller runs with `call`. Nothing is installed here.

    Variables emitted (only when a value applies):
      HTTP_PROXY / HTTPS_PROXY / ALL_PROXY   generic proxy (uv, pip, playwright, urllib)
      UV_DEFAULT_INDEX / PIP_INDEX_URL       PyPI mirror
      UV_PYTHON_INSTALL_MIRROR               python-build-standalone mirror
      PLAYWRIGHT_DOWNLOAD_HOST               Chromium mirror
      QAI_GITHUB_MIRROR                      URL prefix for github.com release assets
                                             (first candidate that really serves a file;
                                             an existing QAI_GITHUB_MIRROR env wins)
      NPM_CONFIG_REGISTRY / COREPACK_NPM_REGISTRY   npm registry mirror (pnpm, corepack)
      QAI_NODE_MIRROR                        Node.js dist mirror (Setup.bat --frontend)
      QAI_NET_PROFILE                        official | cn

    Every probe is retried (DNS failures and timeouts are often transient on home
    routers) and runs with a small concurrency limit so a burst of lookups does not
    overwhelm a weak DNS forwarder.

    LOG FILE  data\logs\net_<mode>_<timestamp>.log  (last 20 kept). It records the
    environment (OS, PowerShell, proxy env vars, WinINET proxy / PAC, per-host system
    proxy decision, DNS servers, hosts-file overrides, DNS control lookups) and, for
    every probe, each attempt with the full exception chain, the socket error code,
    and - on failure - a DNS lookup and a TCP connect test (also to the proxy).

.PARAMETER Proxy
    Explicit proxy URL. Default: HTTPS_PROXY/HTTP_PROXY env, else the system proxy.
.PARAMETER Mirror
    auto (default) | official | cn.  auto = use cn mirrors only when the official
    source of the probed groups (pypi.org, or nodejs.org/npmjs for the frontend
    group) is unreachable but the matching cn mirror is reachable.
.PARAMETER Emit
    Path of the .bat fragment to write.
.PARAMETER NoProbe
    Skip the connectivity probe (auto then behaves like official). The GitHub
    mirror candidates are still tried when the profile is cn.
.PARAMETER Need
    Comma list of probe groups: core,browser,builder,frontend. Default core.
.PARAMETER ProbeAll
    GUI mode (setup GUI, removed): probe EVERY source, official AND cn mirror,
    print a table and write the result as JSON to -Json. Then exit;
    -Emit / -Mirror / -Need are ignored. JSON shape:
      { proxy, proxySource, recommend: official|cn|blocked, reason, log,
        items: [ { id, name, need, official:{url,ok,ms,note,tries,detail},
                   cn:{...,mirror}|null } ] }
.PARAMETER Json
    Output file for -ProbeAll.
.PARAMETER Only
    With -ProbeAll: comma list of item ids to (re)probe, e.g. pypi,github.
.PARAMETER LogFile
    Detailed log path. Default data\logs\net_<mode>_<timestamp>.log
.PARAMETER PickGitHubProxy
    Only select a GitHub download proxy (Range-probe the candidates, no other probes) and write
    `set "QAI_GITHUB_MIRROR=<prefix>"` to -Emit. _setup_env.bat uses it when a direct github.com
    download failed although the preflight said github.com was reachable.
#>
param(
    [string]$Proxy = '',
    [ValidateSet('auto', 'official', 'cn')][string]$Mirror = 'auto',
    [string]$Emit = '',
    [switch]$NoProbe,
    [string]$Need = 'core',
    [switch]$ProbeAll,
    [string]$Json = '',
    [string]$Only = '',
    [string]$LogFile = '',
    [switch]$PickGitHubProxy
)
if (-not $ProbeAll -and -not $Emit) { [Console]::Error.WriteLine('[NET] -Emit is required (or use -ProbeAll -Json <file>)'); exit 2 }
if ($ProbeAll -and -not $Json) { [Console]::Error.WriteLine('[NET] -ProbeAll needs -Json <file>'); exit 2 }

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::Tls13 } catch { }

$CN = @{
    PyPI         = 'https://pypi.tuna.tsinghua.edu.cn/simple'
    PyStandalone = 'https://registry.npmmirror.com/-/binary/python-build-standalone/'
    Playwright   = 'https://cdn.npmmirror.com/binaries/playwright'
    Npm          = 'https://registry.npmmirror.com'
    Node         = 'https://registry.npmmirror.com/-/binary/node'
}
# GitHub release proxies (URL prefix + the original https://github.com/... URL).
# Free proxies come and go, so several are tried and the first one that really
# serves bytes wins. Override with the QAI_GITHUB_MIRROR environment variable.
$GhCandidates = @('https://gh.llkk.cc/', 'https://ghfast.top/', 'https://gh-proxy.com/', 'https://ghproxy.net/', 'https://mirror.ghproxy.com/', 'https://github.moeyy.xyz/')
$GhTestAsset  = 'https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip'

# ---- log file ------------------------------------------------------------------
$Root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$script:T0 = [Diagnostics.Stopwatch]::StartNew()
$LogMode = if ($ProbeAll) { 'probe' } else { 'config' }
if (-not $LogFile) { $LogFile = Join-Path $Root ('data\logs\net_{0}_{1}.log' -f $LogMode, (Get-Date -Format 'yyyyMMdd_HHmmss')) }
$script:LogOk = $true
try {
    $ld = Split-Path -Parent $LogFile
    if ($ld -and -not (Test-Path -LiteralPath $ld)) { New-Item -ItemType Directory -Force -Path $ld | Out-Null }
    [IO.File]::WriteAllText($LogFile, '', (New-Object Text.UTF8Encoding($false)))
    # keep the 20 newest net_*.log files
    Get-ChildItem -LiteralPath $ld -Filter 'net_*.log' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -Skip 20 | Remove-Item -Force -ErrorAction SilentlyContinue
} catch { $script:LogOk = $false }

function Write-Log([string]$Text) {
    if (-not $script:LogOk) { return }
    try { [IO.File]::AppendAllText($LogFile, $Text + "`r`n", (New-Object Text.UTF8Encoding($false))) } catch { }
}
# Console text only: setup output is redirected to a file by cmd, which writes it through the OEM code page, so every
# localized (e.g. Chinese) character became a literal '?' ("WebException: ????") and the diagnosis was lost.
# Non-ASCII characters are escaped as \uXXXX instead (the UTF-8 log file keeps the original text).
function ConvertTo-AsciiSafe([string]$s) {
    if (-not $s) { return $s }
    [regex]::Replace($s, '[^\x00-\x7F]', { param($m) '\u{0:X4}' -f [int][char]$m.Value })
}
function Hide-Secret([string]$s) { if ($s) { $s -replace '://[^/@\s]+@', '://***@' } else { $s } }

# ---- proxy resolution ------------------------------------------------------
$proxyUrl = $Proxy
$proxySrc = 'argument'
if (-not $proxyUrl) { foreach ($n in 'HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy', 'ALL_PROXY') { $v = [Environment]::GetEnvironmentVariable($n); if ($v) { $proxyUrl = $v; $proxySrc = "env $n"; break } } }
if (-not $proxyUrl) {
    try {
        $sp = [Net.WebRequest]::GetSystemWebProxy()
        $u = $sp.GetProxy([Uri]'https://github.com')
        if ($u -and $u.Host -ne 'github.com') { $proxyUrl = $u.AbsoluteUri.TrimEnd('/'); $proxySrc = 'system proxy' }
    } catch { }
}
if ($proxyUrl -and $proxyUrl -notmatch '^[a-z]+://') { $proxyUrl = "http://$proxyUrl" }

# ---- environment dump (written once, before the probes) ---------------------------
function Write-EnvDiag([string[]]$Urls, [switch]$HeaderOnly, [switch]$NoHeader) {
    if (-not $NoHeader) { Write-Log ('=== net_config {0}  {1} ===' -f $LogMode, (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')) }
    if ($HeaderOnly) { return }
    Write-Log ('OS         : {0}  64bit={1}  arch={2}' -f [Environment]::OSVersion.VersionString, [Environment]::Is64BitOperatingSystem, $env:PROCESSOR_ARCHITECTURE)
    Write-Log ('PowerShell : {0}  CLR {1}  user={2}' -f $PSVersionTable.PSVersion, $PSVersionTable.CLRVersion, [Environment]::UserName)
    Write-Log ('TLS        : {0}' -f [Net.ServicePointManager]::SecurityProtocol)
    Write-Log ('Proxy used : {0}  (source: {1})' -f $(if ($proxyUrl) { Hide-Secret $proxyUrl } else { '(none)' }), $(if ($proxyUrl) { $proxySrc } else { '-' }))
    foreach ($n in 'HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy', 'ALL_PROXY', 'NO_PROXY', 'QAI_GITHUB_MIRROR') {
        $v = [Environment]::GetEnvironmentVariable($n); if ($v) { Write-Log ('env {0} = {1}' -f $n, (Hide-Secret $v)) }
    }
    try {
        $ie = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction Stop
        Write-Log ('WinINET    : ProxyEnable={0} ProxyServer={1} AutoConfigURL={2} AutoDetect={3} ProxyOverride={4}' -f $ie.ProxyEnable, (Hide-Secret ([string]$ie.ProxyServer)), $ie.AutoConfigURL, $ie.AutoDetect, $ie.ProxyOverride)
    } catch { Write-Log ('WinINET    : (unreadable) ' + $_.Exception.Message) }
    $hosts = @(); foreach ($u in $Urls) { try { $h = ([Uri]$u).Host; if ($hosts -notcontains $h) { $hosts += $h } } catch { } }
    try {
        $sp = [Net.WebRequest]::GetSystemWebProxy()
        foreach ($h in $hosts) {
            $d = $sp.GetProxy([Uri]("https://$h/"))
            Write-Log ('system proxy decision  {0,-40} -> {1}' -f $h, $(if ($d.Host -eq $h) { 'DIRECT' } else { Hide-Secret $d.AbsoluteUri }))
        }
    } catch { Write-Log ('system proxy decision failed: ' + $_.Exception.Message) }
    try {
        foreach ($ni in [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
            if ($ni.OperationalStatus -eq 'Up' -and $ni.NetworkInterfaceType -ne 'Loopback') {
                $dns = @($ni.GetIPProperties().DnsAddresses | ForEach-Object { $_.IPAddressToString })
                Write-Log ('adapter    : {0} [{1}] dns={2}' -f $ni.Name, $ni.NetworkInterfaceType, ($dns -join ', '))
            }
        }
    } catch { Write-Log ('adapter list failed: ' + $_.Exception.Message) }
    try {
        $hf = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'
        $lines = @(Get-Content -LiteralPath $hf -ErrorAction Stop | Where-Object { $_.Trim() -and -not $_.Trim().StartsWith('#') })
        Write-Log ('hosts file : {0} active entries' -f $lines.Count)
        foreach ($l in $lines) { foreach ($h in $hosts) { if ($l -match [regex]::Escape($h)) { Write-Log ('hosts file : OVERRIDE ' + $l.Trim()); break } } }
    } catch { Write-Log ('hosts file : (unreadable) ' + $_.Exception.Message) }
    # control lookups: tell "all DNS is broken" from "only some domains fail"
    foreach ($h in (@('www.baidu.com', 'www.microsoft.com') + $hosts)) {
        $sw = [Diagnostics.Stopwatch]::StartNew()
        try { $a = @([Net.Dns]::GetHostAddresses($h) | ForEach-Object { $_.IPAddressToString }); Write-Log ('DNS lookup : {0,-40} {1,5} ms  {2}' -f $h, $sw.ElapsedMilliseconds, ($a -join ', ')) }
        catch { Write-Log ('DNS lookup : {0,-40} {1,5} ms  FAILED {2}' -f $h, $sw.ElapsedMilliseconds, $_.Exception.Message) }
    }
    Write-Log ''
}

# ---- one probe (runs inside a runspace) ----------------------------------------
# Mode 'head'  : any HTTP answer (even 403/404) proves the host is reachable.
# Mode 'range' : GET bytes=0-0 must come back 206 (or a non-HTML 200) - proves a
#                download proxy really serves files (many answer 403 / an HTML page).
# DNS errors, timeouts and resets are retried: on home networks they are often transient.
# Returns @{ ok; ms; note; tries; detail; log = <lines for the log file> }.
$probeScript = {
    param($Url, $ProxyUrl, $Mode)
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::Tls13 } catch { }
    function Get-ExDesc($ex) {
        $parts = @(); $e = $ex
        while ($e) {
            $s = $e.GetType().Name + ': ' + $e.Message
            if ($e -is [Net.Sockets.SocketException]) { $s += ' (SocketError=' + $e.SocketErrorCode + ', native=' + $e.NativeErrorCode + ')' }
            $parts += $s; $e = $e.InnerException
        }
        $parts -join ' <- '
    }
    function Test-Tcp([string]$HostName, [int]$Port, $Addr) {
        $sw = [Diagnostics.Stopwatch]::StartNew(); $tc = New-Object Net.Sockets.TcpClient
        try {
            $iar = $tc.BeginConnect($Addr, $Port, $null, $null)
            if ($iar.AsyncWaitHandle.WaitOne(5000)) { try { $tc.EndConnect($iar); return "TCP connect $Addr`:$Port OK in $($sw.ElapsedMilliseconds) ms" } catch { return "TCP connect $Addr`:$Port FAILED in $($sw.ElapsedMilliseconds) ms: $(Get-ExDesc $_.Exception)" } }
            return "TCP connect $Addr`:$Port TIMED OUT after 5000 ms"
        } catch { return "TCP connect $Addr`:$Port error: $(Get-ExDesc $_.Exception)" }
        finally { $tc.Close() }
    }
    $log = New-Object Collections.Generic.List[string]
    $total = [Diagnostics.Stopwatch]::StartNew()
    $retryable = 'NameResolutionFailure', 'Timeout', 'ConnectFailure', 'ReceiveFailure', 'SendFailure', 'ConnectionClosed', 'KeepAliveFailure', 'ProxyNameResolutionFailure'
    $last = @{ ok = $false; ms = 0; note = 'error'; tries = 0; detail = 'no attempt ran' }
    $done = $null
    for ($try = 1; $try -le 3 -and -not $done; $try++) {
        $sw = [Diagnostics.Stopwatch]::StartNew()
        try {
            $req = [Net.HttpWebRequest]::Create($Url)
            $req.Timeout = 7000; $req.ReadWriteTimeout = 7000; $req.AllowAutoRedirect = $true
            $req.UserAgent = 'qai-setup-preflight'
            if ($Mode -eq 'range') { $req.Method = 'GET'; $req.AddRange(0, 0) } else { $req.Method = 'HEAD' }
            if ($ProxyUrl) { $req.Proxy = New-Object Net.WebProxy($ProxyUrl, $true) }
            $res = $req.GetResponse(); $code = [int]$res.StatusCode; $ct = [string]$res.ContentType; $final = [string]$res.ResponseUri; $res.Close()
            if ($Mode -eq 'range' -and -not ($code -eq 206 -or ($code -eq 200 -and $ct -notmatch 'text/html'))) {
                $log.Add("  try ${try}: HTTP $code content-type=$ct in $($sw.ElapsedMilliseconds) ms -> does not serve files (FAIL)")
                $done = @{ ok = $false; ms = $sw.ElapsedMilliseconds; note = "HTTP $code"; tries = $try; detail = "HTTP $code, content-type $ct (not a file download)" }
            } else {
                $log.Add("  try ${try}: HTTP $code in $($sw.ElapsedMilliseconds) ms -> OK" + $(if ($final -and $final -ne $Url) { "  (final url $final)" } else { '' }))
                $done = @{ ok = $true; ms = $sw.ElapsedMilliseconds; note = 'ok'; tries = $try; detail = '' }
            }
        } catch [Net.WebException] {
            $resp = $_.Exception.Response
            if ($resp) {
                $code = [int]$resp.StatusCode
                if ($Mode -eq 'range') {
                    $log.Add("  try ${try}: HTTP $code $($resp.StatusDescription) in $($sw.ElapsedMilliseconds) ms -> does not serve files (FAIL)")
                    $done = @{ ok = $false; ms = $sw.ElapsedMilliseconds; note = "HTTP $code"; tries = $try; detail = "HTTP $code $($resp.StatusDescription)" }
                } elseif ($code -eq 407 -or ($code -eq 403 -and ([Uri]$Url).Host -eq 'pypi.org')) {
                    # 407 = the proxy wants credentials, 403 from pypi.org = blocked by a proxy / firewall: the
                    # request never reached a usable server, so the source would fail later during the downloads.
                    # (Other 4xx still prove reachability: some probe URLs answer 403/404 at their root.)
                    $log.Add("  try ${try}: HTTP $code $($resp.StatusDescription) in $($sw.ElapsedMilliseconds) ms -> blocked (FAIL)")
                    $done = @{ ok = $false; ms = $sw.ElapsedMilliseconds; note = "HTTP $code"; tries = $try; detail = "HTTP $code $($resp.StatusDescription)" }
                } else {
                    $log.Add("  try ${try}: HTTP $code $($resp.StatusDescription) in $($sw.ElapsedMilliseconds) ms -> host reachable (OK)")
                    $done = @{ ok = $true; ms = $sw.ElapsedMilliseconds; note = [string]$code; tries = $try; detail = '' }
                }
            } else {
                $st = $_.Exception.Status.ToString()
                $desc = Get-ExDesc $_.Exception
                $log.Add("  try ${try}: FAIL status=$st in $($sw.ElapsedMilliseconds) ms; $desc")
                $last = @{ ok = $false; ms = $sw.ElapsedMilliseconds; note = $st; tries = $try; detail = $desc }
                if ($retryable -notcontains $st) { $done = $last }
            }
        } catch {
            $desc = Get-ExDesc $_.Exception
            $log.Add("  try ${try}: ERROR $desc")
            $last = @{ ok = $false; ms = $sw.ElapsedMilliseconds; note = $_.Exception.GetType().Name; tries = $try; detail = $desc }
            $done = $last
        }
        if (-not $done) {
            if ($total.Elapsed.TotalSeconds -gt 12) { $log.Add('  (giving up: more than 12 s spent on this URL)'); $done = $last }
            elseif ($try -lt 3) { Start-Sleep -Milliseconds 500 }
        }
    }
    if (-not $done) { $done = $last }

    # Diagnosis for a failed probe: where exactly does it break - DNS, TCP, proxy?
    if (-not $done.ok -and $done.note -notmatch '^HTTP ') {
        $diag = @()
        try {
            $uri = [Uri]$Url
            $sw = [Diagnostics.Stopwatch]::StartNew()
            $addrs = $null
            try {
                $addrs = @([Net.Dns]::GetHostAddresses($uri.Host))
                $ips = ($addrs | ForEach-Object { $_.IPAddressToString }) -join ', '
                $log.Add("  diag: DNS $($uri.Host) -> $ips ($($sw.ElapsedMilliseconds) ms)")
                $diag += "local DNS ok ($ips)"
            } catch {
                $log.Add("  diag: DNS $($uri.Host) FAILED after $($sw.ElapsedMilliseconds) ms: $(Get-ExDesc $_.Exception)")
                $diag += "local DNS lookup of $($uri.Host) failed"
                # Ask every DNS server of every connected adapter on its own: shows WHICH server fails
                # (e.g. a VPN adapter's DNS answering badly while the Wi-Fi DNS is fine).
                try {
                    $servers = @()
                    foreach ($ni in [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
                        if ($ni.OperationalStatus -eq 'Up' -and $ni.NetworkInterfaceType -ne 'Loopback') {
                            foreach ($d in $ni.GetIPProperties().DnsAddresses) { if ($d.AddressFamily -eq 'InterNetwork' -and $servers -notcontains $d.IPAddressToString) { $servers += $d.IPAddressToString } }
                        }
                    }
                    foreach ($srv in $servers) {
                        $s2 = [Diagnostics.Stopwatch]::StartNew()
                        try {
                            $rr = @(Resolve-DnsName -Name $uri.Host -Server $srv -Type A -DnsOnly -QuickTimeout -ErrorAction Stop | Where-Object { $_.IPAddress } | ForEach-Object { $_.IPAddress })
                            $log.Add("  diag: DNS server $srv answers $($uri.Host) -> $($rr -join ', ') ($($s2.ElapsedMilliseconds) ms)")
                        } catch { $log.Add("  diag: DNS server $srv FAILED for $($uri.Host) after $($s2.ElapsedMilliseconds) ms: $($_.Exception.Message)") }
                    }
                } catch { $log.Add("  diag: per-server DNS check error: $($_.Exception.Message)") }
            }
            if ($ProxyUrl) {
                try {
                    $pu = [Uri]$ProxyUrl
                    $pa = @([Net.Dns]::GetHostAddresses($pu.Host) | Where-Object { $_.AddressFamily -eq 'InterNetwork' })
                    if ($pa.Count -gt 0) { $t = Test-Tcp $pu.Host $pu.Port $pa[0]; $log.Add("  diag: proxy $($pu.Host):$($pu.Port) -> $t"); $diag += "proxy: $t" }
                } catch { $log.Add("  diag: proxy check error: $(Get-ExDesc $_.Exception)") }
            } elseif ($addrs) {
                $v4 = @($addrs | Where-Object { $_.AddressFamily -eq 'InterNetwork' })
                if ($v4.Count -gt 0) { $t = Test-Tcp $uri.Host $uri.Port $v4[0]; $log.Add("  diag: $t"); $diag += $t }
            }
        } catch { $log.Add("  diag: error $(Get-ExDesc $_.Exception)") }
        if ($diag.Count -gt 0) { $done.detail = $done.detail + ' | ' + ($diag -join '; ') }
    }
    $done.log = $log
    return $done
}

# Run probe jobs ({Key,Url,Mode}) with a concurrency limit; returns @{ Key -> result }.
# Every attempt of every job is appended to the log file (in job order).
# -FirstOk: stop waiting once one job has succeeded and -GraceMs have passed since (a few more
# candidates may finish meanwhile, so the fastest of those is still picked). Jobs still running
# then are abandoned and reported as 'skipped'. With 4 dead GitHub proxies, each spending
# 3 x 7 s on timeouts, waiting for all of them cost ~22 s although the first working proxy
# answered in under a second.
function Invoke-Probes($jobs, [int]$Throttle = 6, [switch]$FirstOk, [int]$GraceMs = 2000) {
    $pool = [RunspaceFactory]::CreateRunspacePool(1, $Throttle); $pool.Open()
    $running = @()
    foreach ($j in $jobs) {
        $ps = [PowerShell]::Create(); $ps.RunspacePool = $pool
        [void]$ps.AddScript($probeScript).AddArgument($j.Url).AddArgument($proxyUrl).AddArgument($j.Mode)
        $running += [pscustomobject]@{ Job = $j; PS = $ps; H = $ps.BeginInvoke(); Out = $null; Got = $false }
    }
    # EndInvoke may be called once per job: fetch the result of a finished job exactly once, here.
    function Get-Finished($x) {
        if (-not $x.Got) {
            $x.Got = $true
            try { $o = $x.PS.EndInvoke($x.H); if ($o.Count -gt 0) { $x.Out = $o[$o.Count - 1] } } catch { Write-Log ('  runspace error: ' + $_.Exception.Message) }
        }
        $x.Out
    }
    $abandon = @{}
    if ($FirstOk) {
        $okSince = $null
        while ($true) {
            $pending = @($running | Where-Object { -not $_.H.IsCompleted })
            if ($pending.Count -eq 0) { break }
            if ($null -eq $okSince) {
                foreach ($x in @($running | Where-Object { $_.H.IsCompleted })) {
                    $o = Get-Finished $x
                    if ($o -and $o.ok) { $okSince = [Diagnostics.Stopwatch]::StartNew(); break }
                }
            } elseif ($okSince.ElapsedMilliseconds -ge $GraceMs) {
                foreach ($p in $pending) { $abandon[$p.Job.Key] = $true }
                break
            }
            Start-Sleep -Milliseconds 100
        }
    }
    $res = @{}
    foreach ($x in $running) {
        Write-Log ('[{0}] {1} {2}' -f $x.Job.Key, $x.Job.Mode.ToUpper(), $x.Job.Url)
        if ($abandon.ContainsKey($x.Job.Key)) {
            # Not waited for: stop it, report it as skipped (never as a usable candidate).
            try { [void]$x.PS.BeginStop($null, $null) } catch { }
            Write-Log '  => SKIPPED (another candidate already worked; not waited for)'
            $res[$x.Job.Key] = [ordered]@{ url = $x.Job.Url; ok = $false; ms = 0; note = 'skipped'; tries = 0; detail = 'not waited for: a faster candidate already worked' }
            continue
        }
        $r = Get-Finished $x
        if (-not $r) { $r = @{ ok = $false; ms = 0; note = 'error'; tries = 0; detail = 'probe returned nothing'; log = @() } }
        $x.PS.Dispose()
        foreach ($l in @($r.log)) { Write-Log $l }
        Write-Log ('  => {0}{1}' -f $(if ($r.ok) { 'OK' } else { 'FAIL' }), $(if ($r.ok) { '' } else { " ($($r.note))" }))
        $res[$x.Job.Key] = [ordered]@{ url = $x.Job.Url; ok = [bool]$r.ok; ms = [long]$r.ms; note = [string]$r.note; tries = [int]$r.tries; detail = [string]$r.detail }
    }
    # Abandoned runspaces are still sitting in their timeouts: do not wait for the pool to drain.
    if ($abandon.Count -eq 0) { $pool.Close() } else { try { [void]$pool.BeginClose($null, $null) } catch { } }
    Write-Log ''
    $res
}

# Fastest GitHub proxy that really serves a file. $null when none.
function Select-GitHubMirror {
    if ($env:QAI_GITHUB_MIRROR) {
        Write-Host "[NET] GitHub mirror (from QAI_GITHUB_MIRROR): $env:QAI_GITHUB_MIRROR"
        return [ordered]@{ prefix = $env:QAI_GITHUB_MIRROR; result = $null }
    }
    $jobs = @(); $i = 0
    foreach ($c in $GhCandidates) { $jobs += [pscustomobject]@{ Key = "gh$i"; Url = ($c + $GhTestAsset); Mode = 'range' }; $i++ }
    $r = Invoke-Probes $jobs -FirstOk
    for ($k = 0; $k -lt $GhCandidates.Count; $k++) {
        $x = $r["gh$k"]
        if ($x.note -eq 'skipped') { Write-Host ('  [ -- ] GitHub proxy {0,-30} not waited for (a working one was already found)' -f $GhCandidates[$k]); continue }
        Write-Host ('  {0} GitHub proxy {1,-30} {2}' -f $(if ($x.ok) { '[ OK ]' } else { '[FAIL]' }), $GhCandidates[$k], $(if ($x.ok) { "$($x.ms) ms" } else { $x.note }))
    }
    $best = $null
    for ($k = 0; $k -lt $GhCandidates.Count; $k++) { if ($r["gh$k"].ok -and (-not $best -or $r["gh$k"].ms -lt $best.result.ms)) { $best = [ordered]@{ prefix = $GhCandidates[$k]; result = $r["gh$k"] } } }
    return $best
}

# ---- -PickGitHubProxy: only choose a GitHub download proxy, write QAI_GITHUB_MIRROR to -Emit -------
# Called by _setup_env.bat when a direct github.com download failed although the preflight said github.com
# was reachable. Exit 0 = a proxy was written; exit 3 = none works (the caller then keeps the direct URL).
if ($PickGitHubProxy) {
    Write-EnvDiag @($GhTestAsset)
    Write-Host '[NET] selecting a GitHub download proxy ...'
    $pickOnly = Select-GitHubMirror
    if (-not $pickOnly) {
        Write-Host '[NET] no GitHub proxy works here.'
        Write-Log 'GITHUB PROXY: none working'
        exit 3
    }
    Write-Host "[NET] GitHub proxy: $($pickOnly.prefix)"
    Write-Log "GITHUB PROXY: $($pickOnly.prefix)"
    [IO.File]::WriteAllText($Emit, ('@echo off' + "`r`n" + ('set "QAI_GITHUB_MIRROR=' + $pickOnly.prefix + '"')) + "`r`n", (New-Object Text.UTF8Encoding($false)))
    exit 0
}

# ---- -ProbeAll: every source, official + cn, in parallel (GUI step 1) ----------
if ($ProbeAll) {
    # id, display name, which option needs it, official url, cn url ('' = no mirror, '@github' = proxy candidates)
    $items = @(
        @('pypi',     'PyPI (Python packages)',           'core',     'https://pypi.org/simple/pip/',                       'https://pypi.tuna.tsinghua.edu.cn/simple/pip/'),
        @('pyfiles',  'files.pythonhosted.org',           'core',     'https://files.pythonhosted.org/',                    ''),
        @('python',   'Python 3.13 interpreter',          'core',     'https://github.com/astral-sh/python-build-standalone/releases/latest', 'https://registry.npmmirror.com/-/binary/python-build-standalone/'),
        @('github',   'GitHub releases (qai_appbuilder x64, aria2c, guard...)', 'optional', 'https://github.com/astral-sh/uv/releases/latest',  '@github'),
        @('chromium', 'Chromium (browser tools)',         'browser',  'https://cdn.playwright.dev/',                        ($CN.Playwright + '/')),
        @('node',     'Node.js (WebUI build)',            'frontend', 'https://nodejs.org/dist/index.json',                 ($CN.Node + '/')),
        @('npm',      'npm registry (pnpm packages)',     'frontend', 'https://registry.npmjs.org/pnpm',                    ($CN.Npm + '/pnpm'))
    )
    # The ARM64 vendor-deps bundle is no longer part of a normal install: probe its host only when it was
    # asked for (QAI_WITH_VENDOR=1, set for --with-vendor) or explicitly selected with -Only vendor.
    $vendorWanted = ($env:QAI_WITH_VENDOR -eq '1') -or ($Only -and (@($Only -split ',' | ForEach-Object { $_.Trim() }) -contains 'vendor'))
    if ($vendorWanted) {
        $items += ,@('vendor', 'ARM64 vendor bundle (opt-in)', 'arm64', 'https://www.aidevhome.com/data/adh2/attr/vendor-deps.7z', '')
    }
    if ($Only) { $want = @($Only -split ',' | ForEach-Object { $_.Trim() }); $items = @($items | Where-Object { $want -contains $_[0] }) }
    $jobs = @()
    foreach ($it in $items) {
        $jobs += [pscustomobject]@{ Key = "$($it[0])|official"; Url = $it[3]; Mode = 'head' }
        if ($it[4] -eq '@github') {
            $k = 0
            if ($env:QAI_GITHUB_MIRROR) { $jobs += [pscustomobject]@{ Key = 'github|cn|0'; Url = ($env:QAI_GITHUB_MIRROR + $GhTestAsset); Mode = 'range' } }
            else { foreach ($c in $GhCandidates) { $jobs += [pscustomobject]@{ Key = "github|cn|$k"; Url = ($c + $GhTestAsset); Mode = 'range' }; $k++ } }
        } elseif ($it[4]) {
            $jobs += [pscustomobject]@{ Key = "$($it[0])|cn"; Url = $it[4]; Mode = 'head' }
        }
    }
    Write-Host "[NET] proxy : $(if ($proxyUrl) { "$(Hide-Secret $proxyUrl) ($proxySrc)" } else { '(none)' })"
    Write-Host "[NET] log   : $LogFile"
    Write-EnvDiag @($jobs | ForEach-Object { $_.Url })
    Write-Host "[NET] probing $($jobs.Count) URLs (max 6 at a time, DNS/timeout errors retried) ..."
    $res = Invoke-Probes $jobs

    # GitHub proxy: the FASTEST candidate that really served bytes.
    $ghPick = $null
    if ($res.Keys | Where-Object { $_ -like 'github|cn|*' }) {
        $cands = if ($env:QAI_GITHUB_MIRROR) { @($env:QAI_GITHUB_MIRROR) } else { @($GhCandidates) }
        $fails = @()
        for ($k = 0; $k -lt $cands.Count; $k++) {
            $x = $res["github|cn|$k"]
            if ($x -and $x.ok -and (-not $ghPick -or $x.ms -lt $ghPick.result.ms)) { $ghPick = [ordered]@{ prefix = $cands[$k]; result = $x } }
            if ($x -and -not $x.ok) { $fails += ('{0}: {1}' -f $cands[$k], $x.detail) }
        }
        if ($ghPick) { $r = $ghPick.result; $res['github|cn'] = [ordered]@{ url = $r.url; ok = $true; ms = $r.ms; note = 'ok'; tries = $r.tries; detail = ''; mirror = $ghPick.prefix } }
        else { $res['github|cn'] = [ordered]@{ url = ''; ok = $false; ms = 0; note = 'no working GitHub proxy'; tries = 0; detail = ('tried ' + $cands.Count + ' proxies - ' + ($fails -join ' || ')); mirror = '' } }
    }

    $outItems = @()
    Write-Host ('  {0,-36} {1,-26} {2}' -f 'source', 'official', 'cn mirror')
    foreach ($it in $items) {
        $o = $res["$($it[0])|official"]; $c = $res["$($it[0])|cn"]
        $fmt = { param($x) if (-not $x) { '-' } elseif ($x.ok) { $s = "OK $($x.ms) ms"; if ($x.mirror) { $s += " via $($x.mirror)" }; $s } else { $t = "FAIL ($($x.note)"; if ($x.tries -gt 1) { $t += " x$($x.tries)" }; $t + ')' } }
        Write-Host ('  {0,-36} {1,-26} {2}' -f $it[1], (& $fmt $o), (& $fmt $c))
        foreach ($p in @(@('official', $o), @('cn', $c))) { if ($p[1] -and -not $p[1].ok -and $p[1].detail) { Write-Host ('      {0} {1}: {2}' -f $it[0], $p[0], (ConvertTo-AsciiSafe $p[1].detail)) } }
        $outItems += [ordered]@{ id = $it[0]; name = $it[1]; need = $it[2]; official = $o; cn = $c }
    }

    # Recommendation. GitHub is optional (aria2c / guard / ast-grep only): uv comes from a
    # PyPI wheel, Python from the mirror in cn mode, the app wheel from PyPI or GitHub.
    $offOk = $res['pypi|official'].ok -and $res['pyfiles|official'].ok -and $res['python|official'].ok
    $cnOk  = $res['pypi|cn'].ok -and $res['python|cn'].ok
    if ($Only) { $rec = 'partial'; $why = 'subset probed (-Only); caller decides' }
    elseif ($offOk) {
        $rec = 'official'; $why = 'official sources reachable'
        # Much slower than the mirror (> 2x and > 300 ms) -> suggest cn.
        if ($cnOk -and $res['pypi|official'].ms -gt 300 -and $res['pypi|official'].ms -gt 2 * $res['pypi|cn'].ms) { $rec = 'cn'; $why = 'official sources reachable but much slower than the cn mirrors' }
    } elseif ($cnOk) { $rec = 'cn'; $why = 'official sources unreachable, cn mirrors reachable' }
    else { $rec = 'blocked'; $why = 'neither official sources nor cn mirrors fully reachable - set a proxy' }
    Write-Host "[NET] recommend: $rec ($why)"
    Write-Log "RECOMMEND: $rec ($why)"
    Write-Log ("TOTAL TIME: {0:N1} s" -f $script:T0.Elapsed.TotalSeconds)

    $doc = [ordered]@{ proxy = [string](Hide-Secret $proxyUrl); proxySource = $(if ($proxyUrl) { $proxySrc } else { '' }); recommend = $rec; reason = $why; log = $LogFile; items = $outItems }
    $dir = Split-Path -Parent $Json
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    [IO.File]::WriteAllText($Json, ($doc | ConvertTo-Json -Depth 6), (New-Object Text.UTF8Encoding($false)))
    exit 0
}

# ---- classic mode: probe groups, decide profile, emit .bat -------------------------
$groups = @{
    core    = @(
        @('pypi.org (PyPI)',            'https://pypi.org/simple/pip/'),
        @('files.pythonhosted.org',     'https://files.pythonhosted.org/'),
        # Probed with a ranged GET on a real release asset (needs 206), not a HEAD: github.com often answers
        # a HEAD / TLS handshake yet stalls on the actual file download (seen on a corporate network).
        @('github.com (uv/releases)',   $GhTestAsset, 'range')
    )
    browser = @(,@('cdn.playwright.dev (Chromium)', 'https://cdn.playwright.dev/'))
    # softwarecenter.qualcomm.com (QAIRT) is deliberately NOT probed: it is reachable where the
    # installer runs, but its TLS handshake sometimes takes 12-14 s, so a short probe timeout
    # reported false failures.
    # single-entry groups need the unary comma, else PowerShell flattens @(@(a,b)) to (a,b)
    builder = @(,@('python.org (signed Python)', 'https://www.python.org/'))
    frontend = @(
        @('nodejs.org (Node.js zip)',   'https://nodejs.org/dist/index.json'),
        @('registry.npmjs.org (npm)',   'https://registry.npmjs.org/pnpm')
    )
}
$cnProbe = @(
    @('tuna PyPI mirror',     'https://pypi.tuna.tsinghua.edu.cn/simple/pip/'),
    @('npmmirror (python/playwright)', 'https://registry.npmmirror.com/')
)

$results = @{}
function Show-Probes($list) {
    # An entry may carry a third element: the probe mode ('range'); default 'head'.
    $jobs = @(); foreach ($e in $list) { $jobs += [pscustomobject]@{ Key = $e[0]; Url = $e[1]; Mode = $(if ($e.Count -gt 2 -and $e[2]) { $e[2] } else { 'head' }) } }
    $r = Invoke-Probes $jobs
    foreach ($e in $list) {
        $x = $r[$e[0]]; $results[$e[0]] = $x
        Write-Host ("  {0} {1,-40} {2,6} ms  {3}" -f $(if ($x.ok) { '[ OK ]' } else { '[FAIL]' }), $e[0], $x.ms, $x.note)
        if (-not $x.ok -and $x.detail) { Write-Host ('         ' + (ConvertTo-AsciiSafe $x.detail)) }
    }
}

Write-Host "[NET] proxy : $(if ($proxyUrl) { "$(Hide-Secret $proxyUrl) ($proxySrc)" } else { '(none)' })"
Write-Host "[NET] log   : $LogFile"
$pypiOk = $true
if (-not $NoProbe) {
    Write-Host '[NET] connectivity probe (HEAD; github.com = ranged file GET; retried on DNS/timeout errors):'
    $list = @()
    # -Need may list a group twice (_setup_env.bat builds "core,browser,browser,builder" for --builder with --with-browser): probe each group once.
    $seenGroups = @{}
    foreach ($g in ($Need -split ',')) { $g = $g.Trim(); if ($groups.ContainsKey($g) -and -not $seenGroups.ContainsKey($g)) { $seenGroups[$g] = $true; $list += $groups[$g] } }
    # The full environment dump (system-proxy / WPAD lookup per host, DNS lookups without timeout, adapters) ran
    # serially before every probe; it only matters for diagnosing a failure, so it now runs after one.
    Write-EnvDiag @() -HeaderOnly
    Show-Probes $list
    if (@($list | Where-Object { $results.ContainsKey($_[0]) -and -not $results[$_[0]].ok }).Count -gt 0) {
        Write-EnvDiag @($list | ForEach-Object { $_[1] } | Where-Object { $_ }) -NoHeader
    }
    # Only judge a group that was actually probed (frontend-only probes).
    # github.com is not needed to pick the profile: uv comes from a PyPI wheel. It IS needed later (x64 qai_appbuilder
    # wheel, aria2c, guard); the cn profile then selects a GitHub proxy below, so a failing probe here is not fatal.
    if ($results.ContainsKey('pypi.org (PyPI)')) { $pypiOk = $results['pypi.org (PyPI)'].ok -and $results['files.pythonhosted.org'].ok }
    if ($results.ContainsKey('registry.npmjs.org (npm)')) { $pypiOk = $pypiOk -and $results['registry.npmjs.org (npm)'].ok -and $results['nodejs.org (Node.js zip)'].ok }
} else {
    Write-EnvDiag @()
}

# ---- profile decision ------------------------------------------------------
# Official sources reachable -> still compare with the cn mirror and switch only when the official
# PyPI is clearly slower: > 300 ms AND more than 2x the mirror's latency. Same rule as the GUI's
# Get-NetRecommend (setup GUI, removed), so the command line and the window pick the same profile.
# Latency here is the HEAD round trip, not download bandwidth.
# $GithubOk: github.com serves files. The official profile downloads Python itself (python-build-standalone) from
# GitHub, so an unreachable github.com makes 'official' unusable even when PyPI answers: prefer the cn mirror then
# (Python from npmmirror, GitHub assets through a proxy).
function Select-AutoProfile([bool]$OfficialOk, $OfficialMs, $CnOk, $CnMs, [bool]$GithubOk = $true) {
    if ($OfficialOk -and -not $GithubOk -and $CnOk) { return @{ profile = 'cn'; why = 'github.com is unreachable (Python is downloaded from GitHub in the official profile) but the cn mirror is reachable' } }
    if ($OfficialOk) {
        if ($CnOk -and $OfficialMs -gt 300 -and $OfficialMs -gt 2 * $CnMs) { return @{ profile = 'cn'; why = "official PyPI is slow ($OfficialMs ms) vs the cn mirror ($CnMs ms)" } }
        return @{ profile = 'official'; why = 'official sources reachable' }
    }
    if ($CnOk) { return @{ profile = 'cn'; why = 'official source unreachable but cn mirror reachable' } }
    return @{ profile = 'official'; why = 'neither the official source nor the cn mirror is reachable' }
}

# Download speed of one source: GET the first 1 MB of the same pinned wheel (ast-grep-cli 0.45.1, which setup
# downloads anyway) for at most $Sec seconds. Returns KB/s, 0 when it failed. HEAD latency said nothing about
# bandwidth: a user got the official source at 744 ms vs 412 ms for tuna, then ~40-64 KB/s for two hours.
$ThroughputPath = 'packages/f9/96/5544e348c00381c7526462332dcb56ed1129de3402b0610a100fc683db84/ast_grep_cli-0.45.1-py3-none-win_amd64.whl'
function Measure-Throughput([string]$Url, [int]$Sec = 6) {
    $sw = [Diagnostics.Stopwatch]::StartNew(); $got = 0L
    try {
        $req = [Net.HttpWebRequest]::Create($Url)
        $req.Timeout = $Sec * 1000; $req.ReadWriteTimeout = $Sec * 1000; $req.AllowAutoRedirect = $true
        $req.UserAgent = 'qai-setup-preflight'; $req.AddRange(0, 1048575)
        if ($proxyUrl) { $req.Proxy = New-Object Net.WebProxy($proxyUrl, $true) }
        $res = $req.GetResponse(); $st = $res.GetResponseStream(); $buf = New-Object byte[] 65536
        try {
            while ($sw.Elapsed.TotalSeconds -lt $Sec) { $n = $st.Read($buf, 0, $buf.Length); if ($n -le 0) { break }; $got += $n }
        } finally { $st.Close(); $res.Close() }
    } catch { Write-Log ("THROUGHPUT {0}: {1}" -f $Url, $_.Exception.Message) }
    $secs = [Math]::Max($sw.Elapsed.TotalSeconds, 0.001)
    $kbps = [long]($got / 1KB / $secs)
    Write-Log ("THROUGHPUT {0}: {1} bytes in {2:N1} s = {3} KB/s" -f $Url, $got, $secs, $kbps)
    return $kbps
}

$profile = $Mirror
if ($Mirror -eq 'auto') {
    $profile = 'official'
    if (-not $NoProbe) {
        # Probe the mirror whether or not the official source answered (needed for the latency comparison).
        $probe = if ($results.ContainsKey('pypi.org (PyPI)')) { $cnProbe[0] } else { $cnProbe[1] }
        Show-Probes @(, $probe)
        $cnR = $results[$probe[0]]
        $offMs = 0; $cnMs = 0
        if ($results.ContainsKey('pypi.org (PyPI)')) { $offMs = [long]$results['pypi.org (PyPI)'].ms }
        if ($cnR) { $cnMs = [long]$cnR.ms }
        $ghR = if ($results.ContainsKey('github.com (uv/releases)')) { $results['github.com (uv/releases)'] } else { $null }
        $ghOk = if ($ghR) { [bool]$ghR.ok } else { $true }
        $pick = Select-AutoProfile $pypiOk $offMs ([bool]($cnR -and $cnR.ok)) $cnMs $ghOk
        # Both reachable and latency alone did not pick cn: decide by measured download speed (one after the
        # other, so the two do not share the link). cn only when clearly faster (> 1.5x), official otherwise.
        if ($pypiOk -and $cnR -and $cnR.ok -and $pick.profile -eq 'official' -and $results.ContainsKey('pypi.org (PyPI)')) {
            Write-Host '[NET] both sources reachable - measuring download speed (up to ~12 s) ...'
            $offKb = Measure-Throughput "https://files.pythonhosted.org/$ThroughputPath"
            $cnKb  = Measure-Throughput "https://pypi.tuna.tsinghua.edu.cn/$ThroughputPath"
            Write-Host "[NET]   download speed: official $offKb KB/s, cn mirror $cnKb KB/s"
            if ($cnKb -gt 0 -and $cnKb -gt 1.5 * $offKb) {
                $pick = @{ profile = 'cn'; why = "the cn mirror downloads faster ($cnKb vs $offKb KB/s)" }
            } elseif ($offKb -gt 0) {
                $pick = @{ profile = 'official'; why = "official downloads fast enough ($offKb vs $cnKb KB/s)" }
            }
        }
        $profile = $pick.profile
        # Always record the numbers behind the decision, so the log shows why the other profile was not picked.
        $offTxt = if (-not $results.ContainsKey('pypi.org (PyPI)')) { 'not probed' } elseif ($pypiOk) { "$offMs ms" } else { 'unreachable' }
        $cnTxt  = if (-not $cnR) { 'not probed' } elseif ($cnR.ok) { "$cnMs ms" } else { 'unreachable' }
        $detail = "official: $offTxt, cn mirror: $cnTxt; github.com: $(if (-not $ghR) { 'not probed' } elseif ($ghR.ok) { 'ok' } else { 'unreachable' }); cn is chosen when official or github.com is unreachable, official is > 300 ms and > 2x slower, or downloads > 1.5x slower"
        Write-Host "[NET] auto: $($pick.why) -> $profile"
        Write-Host "[NET]   ($detail)"
        Write-Log "AUTO: $profile - $($pick.why) [$detail]"
        if (-not $pypiOk -and $profile -ne 'cn') { Write-Host '[NET] WARN: neither the official source nor the cn mirror is reachable. Set a proxy: --proxy http://host:port' }
    }
}
Write-Host "[NET] profile: $profile"
Write-Log "PROFILE: $profile"

# ---- GitHub proxy -----------------------------------------------------------------
# The cn profile always gets one (works even with -NoProbe). With --mirror auto the official profile
# gets one too when github.com is unreachable: PyPI can be fine while GitHub is blocked, and several
# downloads (x64 qai_appbuilder wheel, aria2c, guard.zip, ast-grep) come from GitHub releases. Only the
# GitHub downloads are redirected then; PyPI / Python / npm stay on the official sources.
$ghPrefix = ''
# Does this run need a GitHub download proxy? cn: always. auto + official: only when github.com is unreachable.
function Test-NeedGitHubProxy([string]$Profile, [string]$MirrorOpt, [bool]$NoProbeOpt, $GitHubProbe) {
    if ($Profile -eq 'cn') { return $true }
    return ($MirrorOpt -eq 'auto' -and -not $NoProbeOpt -and $null -ne $GitHubProbe -and -not $GitHubProbe.ok)
}
$ghProbe = if ($results.ContainsKey('github.com (uv/releases)')) { $results['github.com (uv/releases)'] } else { $null }
$needGhProxy = Test-NeedGitHubProxy $profile $Mirror ([bool]$NoProbe) $ghProbe
if ($needGhProxy -and $profile -ne 'cn') {
    Write-Host '[NET] github.com is unreachable although the official profile is used -> GitHub downloads will go through a proxy'
    Write-Log 'GITHUB: unreachable with the official profile; selecting a proxy'
}
if ($needGhProxy) {
    Write-Host '[NET] selecting a GitHub download proxy ...'
    $pick = Select-GitHubMirror
    if ($pick) { $ghPrefix = $pick.prefix; Write-Host "[NET] GitHub proxy: $ghPrefix"; Write-Log "GITHUB PROXY: $ghPrefix" }
    else { Write-Host '[NET] WARN: no GitHub proxy works here - GitHub downloads (aria2c, guard, ast-grep) will be skipped or slow. PyPI / npm mirrors are unaffected.'; Write-Log 'GITHUB PROXY: none working' }
}

# ---- emit ------------------------------------------------------------------
$lines = New-Object Collections.Generic.List[string]
$lines.Add('@echo off')
$lines.Add("set `"QAI_NET_PROFILE=$profile`"")
if ($proxyUrl) {
    foreach ($n in 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY') { $lines.Add("set `"$n=$proxyUrl`"") }
    $lines.Add('set "NO_PROXY=localhost,127.0.0.1,::1"')
}
# QAI_GITHUB_MIRROR is read on its own by :dl (_setup_env.bat) and Setup.bat, independent of the profile.
if ($ghPrefix) { $lines.Add("set `"QAI_GITHUB_MIRROR=$ghPrefix`"") }
if ($profile -eq 'cn') {
    $lines.Add("set `"UV_DEFAULT_INDEX=$($CN.PyPI)`"")
    $lines.Add("set `"PIP_INDEX_URL=$($CN.PyPI)`"")
    $lines.Add("set `"UV_PYTHON_INSTALL_MIRROR=$($CN.PyStandalone)`"")
    $lines.Add("set `"PLAYWRIGHT_DOWNLOAD_HOST=$($CN.Playwright)`"")
    # npm / pnpm / corepack read these; QAI_NODE_MIRROR is used by Setup.bat --frontend
    $lines.Add("set `"NPM_CONFIG_REGISTRY=$($CN.Npm)`"")
    $lines.Add("set `"COREPACK_NPM_REGISTRY=$($CN.Npm)`"")
    $lines.Add("set `"QAI_NODE_MIRROR=$($CN.Node)`"")
}
Write-Log ("TOTAL TIME: {0:N1} s" -f $script:T0.Elapsed.TotalSeconds)
# % must be doubled inside a .bat file
$text = ($lines -join "`r`n") -replace '%', '%%'
[IO.File]::WriteAllText($Emit, $text + "`r`n", (New-Object Text.UTF8Encoding($false)))
exit 0
