// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

//! Self-update core (no UI): find the newest GitHub release, download its installer and hand over to it.
//!
//! * No manifest file: the GitHub release itself is the manifest. The tag is the version, the installer is the asset
//!   named `QAIAppBuilder-<ver>-qairt<tag>-<arch>-setup.exe` (see `installer/qaiappbuilder.iss`).
//! * Version lookup: `api.github.com/.../releases/latest` first; when the API is unreachable, the HTML
//!   `github.com/.../releases/latest` redirect gives the tag and `releases/expanded_assets/<tag>` lists the files.
//! * Download: directly from github.com; when that does not work, a GitHub proxy prefix is chosen by probing the real
//!   asset in parallel (same idea as `scripts/setup/net_config.ps1`; override with `QAI_GITHUB_MIRROR`).
//! * Integrity: sha256 from the API `digest` or a `<asset>.sha256` file. Through a proxy a checksum is mandatory.
//! * Install: only when the running exe really is the install registered by Inno Setup (so the update lands in the
//!   folder the user chose, never in a default one). The installer is started with `/DIR="<that folder>"`.
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::mpsc;
use std::time::{Duration, Instant};

use semver::Version;
use serde_json::Value;
use sha2::{Digest, Sha256};

pub const REPO: &str = "qualcomm/qai-appbuilder";

/// The repository to read releases from: `QAI_UPDATE_REPO=owner/name` (for testing against another repo), else `REPO`.
pub fn repo() -> String {
    match std::env::var("QAI_UPDATE_REPO") {
        Ok(r) if r.split('/').count() == 2 && r.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_./".contains(&b)) => r,
        _ => REPO.to_owned(),
    }
}

/// Which releases are offered. `Stable` = full releases only; `Beta` = the highest version of all, pre-releases included.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Channel {
    Stable,
    Beta,
}

impl Channel {
    pub fn as_str(self) -> &'static str {
        match self {
            Channel::Stable => "stable",
            Channel::Beta => "beta",
        }
    }
    fn parse(s: &str) -> Option<Channel> {
        match s.trim().to_ascii_lowercase().as_str() {
            "stable" => Some(Channel::Stable),
            "beta" => Some(Channel::Beta),
            _ => None,
        }
    }
}
/// `AppId` of `installer/qaiappbuilder.iss` (the doubled `{{` there is Inno's escape for one `{`).
pub const INNO_APP_ID: &str = "{6E3B1F52-8C0A-4D57-9B1E-3A7C5D2F8E14}";
pub const CURRENT_VERSION: &str = env!("CARGO_PKG_VERSION");

/// GitHub download proxies (URL prefix + the original https://github.com/... URL). Keep in step with
/// `$GhCandidates` in scripts/setup/net_config.ps1.
const MIRRORS: &[&str] = &[
    "https://gh.llkk.cc/",
    "https://ghfast.top/",
    "https://gh-proxy.com/",
    "https://ghproxy.net/",
    "https://mirror.ghproxy.com/",
    "https://github.moeyy.xyz/",
];

// ---------------------------------------------------------------------------------------------------------------
// types
// ---------------------------------------------------------------------------------------------------------------

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Asset {
    pub name: String,
    pub url: String,
    pub size: Option<u64>,
    pub sha256: Option<String>,
    /// URL of `<name>.sha256` when the release has one.
    pub sha_url: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Release {
    pub version: Version,
    pub tag: String,
    pub notes: String,
    pub asset: Asset,
}

// ---------------------------------------------------------------------------------------------------------------
// versions + asset selection (pure, unit-tested)
// ---------------------------------------------------------------------------------------------------------------

/// `v3.2.2` / `3.2.2` -> Version. Pre-release suffixes are kept (`3.3.0-beta.1 < 3.3.0`).
pub fn parse_tag(tag: &str) -> Option<Version> {
    Version::parse(tag.trim().trim_start_matches(['v', 'V'])).ok()
}

/// Only a strictly newer version is an update: equal or older (a withdrawn release, a dev build) never is.
pub fn is_newer(current: &Version, latest: &Version) -> bool {
    latest > current
}

fn is_installer_name(name: &str, arch: &str) -> bool {
    name.starts_with("QAIAppBuilder-") && name.ends_with(&format!("-{arch}-setup.exe"))
}

fn clean_sha(s: &str) -> Option<String> {
    let w = s.split_whitespace().next()?.trim_start_matches("sha256:").to_ascii_lowercase();
    (w.len() == 64 && w.bytes().all(|b| b.is_ascii_hexdigit())).then_some(w)
}

/// One release object of the GitHub API -> the release for `arch`. `Ok(None)` = a draft, a pre-release on the stable
/// channel, or the installer for this architecture is not (yet) attached - "no update", not an error.
pub fn parse_api_release(v: &Value, arch: &str, channel: Channel) -> Result<Option<Release>, String> {
    if v.get("draft").and_then(Value::as_bool).unwrap_or(false) {
        return Ok(None);
    }
    let tag = v.get("tag_name").and_then(Value::as_str).ok_or("release has no tag_name")?;
    let version = parse_tag(tag).ok_or_else(|| format!("tag {tag:?} is not a version"))?;
    // Stable never offers a pre-release, whether GitHub flags it or only the tag (`-beta.N`) says so.
    if channel == Channel::Stable && (v.get("prerelease").and_then(Value::as_bool).unwrap_or(false) || !version.pre.is_empty()) {
        return Ok(None);
    }
    let assets = v.get("assets").and_then(Value::as_array).cloned().unwrap_or_default();
    let field = |a: &Value, k: &str| a.get(k).and_then(Value::as_str).map(str::to_owned);
    let Some(a) = assets.iter().find(|a| field(a, "name").is_some_and(|n| is_installer_name(&n, arch))) else {
        return Ok(None);
    };
    let name = field(a, "name").unwrap_or_default();
    let url = field(a, "browser_download_url").ok_or("asset has no download url")?;
    let sha_name = format!("{name}.sha256");
    let sha_url = assets.iter().find(|x| field(x, "name").as_deref() == Some(sha_name.as_str())).and_then(|x| field(x, "browser_download_url"));
    Ok(Some(Release {
        version,
        tag: tag.to_owned(),
        notes: v.get("body").and_then(Value::as_str).unwrap_or("").trim().to_owned(),
        asset: Asset {
            size: a.get("size").and_then(Value::as_u64),
            sha256: field(a, "digest").as_deref().and_then(clean_sha),
            name,
            url,
            sha_url,
        },
    }))
}

/// The `releases` list -> the HIGHEST version that has an installer for `arch`. Not the first entry and not the newest
/// `published_at`: a hotfix of an older line published after `3.3.0-beta.1` must not hide the beta. A release whose
/// installer is not uploaded yet is skipped, so the next best one is offered instead.
pub fn pick_from_list(list: &Value, arch: &str, channel: Channel) -> Option<Release> {
    list.as_array()?
        .iter()
        .filter_map(|r| parse_api_release(r, arch, channel).ok().flatten())
        .max_by(|a, b| a.version.cmp(&b.version))
}

/// Tags in `releases.atom`, i.e. every `.../releases/tag/<tag>` link, in feed order.
pub fn parse_atom_tags(xml: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut rest = xml;
    while let Some(i) = rest.find("/releases/tag/") {
        rest = &rest[i + "/releases/tag/".len()..];
        let tag: String = rest.chars().take_while(|c| !matches!(c, '"' | '\'' | '<' | '>' | '?' | '#' | '&' | ' ')).collect();
        if !tag.is_empty() && !out.contains(&tag) {
            out.push(tag);
        }
    }
    out
}

/// `Location: https://github.com/<repo>/releases/tag/v3.2.2` -> `v3.2.2`.
pub fn tag_from_location(loc: &str) -> Option<String> {
    let t = loc.split("/releases/tag/").nth(1)?.split(['?', '#', '/']).next()?;
    (!t.is_empty()).then(|| t.to_owned())
}

/// The `releases/expanded_assets/<tag>` HTML -> the installer (and its `.sha256`) for `arch`.
pub fn parse_expanded_assets(html: &str, tag: &str, arch: &str) -> Option<Asset> {
    let marker = format!("/releases/download/{tag}/");
    let mut found: Vec<(String, String)> = Vec::new(); // (file name, absolute url)
    let mut rest = html;
    while let Some(i) = rest.find("href=\"") {
        rest = &rest[i + 6..];
        let Some(end) = rest.find('"') else { break };
        let href = &rest[..end];
        if let Some(j) = href.find(&marker) {
            let name = href[j + marker.len()..].split(['?', '#']).next().unwrap_or("").to_owned();
            let path = &href[j..];
            if !name.is_empty() {
                found.push((name, format!("https://github.com/{}{path}", repo())));
            }
        }
        rest = &rest[end..];
    }
    // the repo in the href is what GitHub rendered; rebuild with it so a renamed repo still works
    let (name, url) = found.iter().find(|(n, _)| is_installer_name(n, arch))?.clone();
    let sha_name = format!("{name}.sha256");
    let sha_url = found.iter().find(|(n, _)| *n == sha_name).map(|(_, u)| u.clone());
    Some(Asset { name, url, size: None, sha256: None, sha_url })
}

pub fn with_mirror(prefix: &str, url: &str) -> String {
    format!("{prefix}{url}")
}

// ---------------------------------------------------------------------------------------------------------------
// HTTP helpers
// ---------------------------------------------------------------------------------------------------------------

fn agent(connect: Duration, read: Duration, redirects: u32) -> ureq::Agent {
    ureq::AgentBuilder::new()
        .timeout_connect(connect)
        .timeout_read(read)
        .redirects(redirects)
        .user_agent(&format!("QAIAppBuilder-updater/{CURRENT_VERSION}"))
        .try_proxy_from_env(true)
        .tls_connector(std::sync::Arc::new(native_tls::TlsConnector::new().expect("schannel")))
        .build()
}

fn get_string(url: &str, accept: &str) -> Result<String, String> {
    let r = agent(Duration::from_secs(8), Duration::from_secs(15), 5)
        .get(url)
        .set("Accept", accept)
        .call()
        .map_err(|e| format!("{url}: {e}"))?;
    let mut s = String::new();
    r.into_reader().take(4 * 1024 * 1024).read_to_string(&mut s).map_err(|e| format!("{url}: {e}"))?;
    Ok(s)
}

/// Newest release for `arch` on `channel`, or `Ok(None)` when there is none.
pub fn fetch_latest(arch: &str, channel: Channel) -> Result<Option<Release>, String> {
    let repo = repo();
    let api = match channel {
        // `latest` is GitHub's own "newest full release"; it never returns a pre-release.
        Channel::Stable => format!("https://api.github.com/repos/{repo}/releases/latest"),
        Channel::Beta => format!("https://api.github.com/repos/{repo}/releases?per_page=30"),
    };
    let first = get_string(&api, "application/vnd.github+json").and_then(|s| serde_json::from_str::<Value>(&s).map_err(|e| e.to_string()));
    let mut rel = match first {
        Ok(v) if channel == Channel::Beta => pick_from_list(&v, arch, channel),
        Ok(v) => parse_api_release(&v, arch, channel)?,
        Err(api_err) => {
            // API blocked / rate limited: the HTML pages do not count against the API limit and need no token.
            crate::diag::log(&format!("update: API failed ({api_err}); trying the release pages"));
            let r = match channel {
                Channel::Stable => fetch_latest_html(arch),
                Channel::Beta => fetch_latest_atom(arch),
            };
            r.map_err(|e| format!("{api_err}; fallback: {e}"))?
        }
    };
    if let Some(r) = rel.as_mut() {
        if r.asset.sha256.is_none() {
            if let Some(u) = r.asset.sha_url.clone() {
                // sidecar file; through a proxy if github.com itself is out of reach
                r.asset.sha256 = get_string(&u, "text/plain").ok().as_deref().and_then(clean_sha);
            }
        }
    }
    Ok(rel)
}

/// Beta without the API: `releases.atom` lists the newest releases (pre-releases too, no API quota). Look at the highest
/// few tags, newest version first, and take the first one that has an installer for `arch`.
fn fetch_latest_atom(arch: &str) -> Result<Option<Release>, String> {
    let repo = repo();
    let xml = get_string(&format!("https://github.com/{repo}/releases.atom"), "application/atom+xml")?;
    let mut tags: Vec<(Version, String)> = parse_atom_tags(&xml).into_iter().filter_map(|t| parse_tag(&t).map(|v| (v, t))).collect();
    tags.sort_by(|a, b| b.0.cmp(&a.0));
    for (version, tag) in tags.into_iter().take(5) {
        let html = get_string(&format!("https://github.com/{repo}/releases/expanded_assets/{tag}"), "text/html")?;
        if let Some(asset) = parse_expanded_assets(&html, &tag, arch) {
            return Ok(Some(Release { version, tag, notes: String::new(), asset }));
        }
    }
    Ok(None)
}

fn fetch_latest_html(arch: &str) -> Result<Option<Release>, String> {
    let url = format!("https://github.com/{}/releases/latest", repo());
    let resp = agent(Duration::from_secs(8), Duration::from_secs(15), 0).get(&url).call().map_err(|e| format!("{url}: {e}"))?;
    let loc = resp.header("location").ok_or("no redirect from releases/latest")?.to_owned();
    let tag = tag_from_location(&loc).ok_or_else(|| format!("cannot read a tag from {loc}"))?;
    let version = parse_tag(&tag).ok_or_else(|| format!("tag {tag:?} is not a version"))?;
    let html = get_string(&format!("https://github.com/{}/releases/expanded_assets/{tag}", repo()), "text/html")?;
    Ok(parse_expanded_assets(&html, &tag, arch).map(|asset| Release { version, tag, notes: String::new(), asset }))
}

// ---------------------------------------------------------------------------------------------------------------
// mirror choice
// ---------------------------------------------------------------------------------------------------------------

/// Fetch the first KB of `url` and require an executable (`MZ`): a proxy's HTML error page with status 200 is not a hit.
fn probe(url: &str) -> Result<Duration, String> {
    let t = Instant::now();
    let r = agent(Duration::from_secs(8), Duration::from_secs(8), 5)
        .get(url)
        .set("Range", "bytes=0-1023")
        .call()
        .map_err(|e| e.to_string())?;
    let mut buf = Vec::new();
    r.into_reader().take(1024).read_to_end(&mut buf).map_err(|e| e.to_string())?;
    if buf.starts_with(b"MZ") {
        Ok(t.elapsed())
    } else {
        Err("not an executable".into())
    }
}

/// Where to download from: `""` = github.com directly, otherwise a proxy prefix. Sources in `excluded` already failed.
/// github.com itself stays the last resort even when its probe failed (slow links time out on the probe yet do
/// download); `None` = everything, including it, has failed.
pub fn choose_source(url: &str, excluded: &[String]) -> Option<String> {
    let usable = |s: &str| !excluded.iter().any(|x| x == s);
    if let Ok(m) = std::env::var("QAI_GITHUB_MIRROR") {
        let m = m.trim();
        if !m.is_empty() && usable(m) {
            return Some(m.to_owned());
        }
    }
    if usable("") {
        match probe(url) {
            Ok(d) => {
                crate::diag::log(&format!("update: direct download ok ({} ms)", d.as_millis()));
                return Some(String::new());
            }
            Err(e) => crate::diag::log(&format!("update: direct probe failed: {e}")),
        }
    }
    let (tx, rx) = mpsc::channel::<(usize, Result<Duration, String>)>();
    for (i, m) in MIRRORS.iter().enumerate().filter(|(_, m)| usable(m)) {
        let (tx, u) = (tx.clone(), with_mirror(m, url));
        std::thread::spawn(move || {
            let _ = tx.send((i, probe(&u)));
        });
    }
    drop(tx);
    // first proxy that really serves bytes wins; the rest are not waited for
    for (i, r) in rx.iter() {
        match r {
            Ok(d) => {
                crate::diag::log(&format!("update: mirror {} ok ({} ms)", MIRRORS[i], d.as_millis()));
                return Some(MIRRORS[i].to_owned());
            }
            Err(e) => crate::diag::log(&format!("update: mirror {} failed: {e}", MIRRORS[i])),
        }
    }
    usable("").then(String::new)
}

/// An attempt that added at least this much to the part file counts as progress: resume from the same source.
const PROGRESS_BYTES: u64 = 256 * 1024;

/// Pauses between rounds: when every source has failed, wait and go through all of them again (a reset connection or a
/// blocked minute on a flaky network must not end the update). The part file is kept, so a new round resumes.
const ROUND_PAUSES: [Duration; 3] = [Duration::from_secs(10), Duration::from_secs(30), Duration::from_secs(60)];

/// Drive the download across sources. A source is dropped after two attempts in a row without progress, or at once
/// when what it delivered fails verification. `fetch` appends to the part file, `have` is that file's length.
fn fetch_from_sources(
    mut pick: impl FnMut(&[String]) -> Option<String>,
    mut fetch: impl FnMut(&str) -> Result<(), String>,
    mut check: impl FnMut() -> Result<(), String>,
    have: impl Fn() -> u64,
    pause: Duration,
    round_pauses: &[Duration],
) -> Result<(), String> {
    let mut excluded: Vec<String> = Vec::new();
    let mut last = String::from("no download source works (github.com and every proxy failed)");
    let mut attempts = 0;
    let mut rounds = round_pauses.iter();
    loop {
        let Some(source) = pick(&excluded) else {
            let Some(wait) = rounds.next() else { return Err(last) };
            if !cfg!(test) {
                crate::diag::log(&format!("update: every source failed; trying again in {} s", wait.as_secs()));
            }
            std::thread::sleep(*wait);
            excluded.clear();
            continue;
        };
        let mut stalls = 0;
        while stalls < 2 {
            attempts += 1;
            if attempts > 100 {
                return Err(last);
            }
            let before = have();
            match fetch(&source) {
                Ok(()) => match check() {
                    Ok(()) => return Ok(()),
                    Err(e) => {
                        last = e;
                        stalls = 2;
                    }
                },
                Err(e) => {
                    last = e;
                    stalls = if have() >= before + PROGRESS_BYTES { 0 } else { stalls + 1 };
                }
            }
            if !cfg!(test) {
                crate::diag::log(&format!("update: attempt {attempts} via {source:?} failed at {} bytes: {last}", have()));
            }
            std::thread::sleep(pause);
        }
        excluded.push(source);
    }
}

// ---------------------------------------------------------------------------------------------------------------
// download + verify
// ---------------------------------------------------------------------------------------------------------------

/// Download `url` into `part`, resuming what is already there. `progress(done, total)`.
fn download_part(url: &str, part: &Path, progress: &mut dyn FnMut(u64, Option<u64>)) -> Result<(), String> {
    let have = std::fs::metadata(part).map(|m| m.len()).unwrap_or(0);
    let mut req = agent(Duration::from_secs(10), Duration::from_secs(30), 8).get(url);
    if have > 0 {
        req = req.set("Range", &format!("bytes={have}-"));
    }
    let resp = match req.call() {
        Ok(r) => r,
        // asked for a range beyond the end: the part file is already complete
        Err(ureq::Error::Status(416, _)) if have > 0 => return Ok(()),
        Err(e) => return Err(e.to_string()),
    };
    let resumed = resp.status() == 206;
    let remaining = resp.header("content-length").and_then(|v| v.parse::<u64>().ok());
    let mut f = if resumed {
        std::fs::OpenOptions::new().append(true).open(part)
    } else {
        std::fs::File::create(part) // the server ignored the Range header: start over
    }
    .map_err(|e| format!("{}: {e}", part.display()))?;
    let mut done = if resumed { have } else { 0 };
    let total = remaining.map(|r| r + done);
    let mut rd = resp.into_reader();
    let mut buf = vec![0u8; 64 * 1024];
    loop {
        let n = rd.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        f.write_all(&buf[..n]).map_err(|e| e.to_string())?;
        done += n as u64;
        progress(done, total);
    }
    f.flush().map_err(|e| e.to_string())?;
    if let Some(t) = total {
        if done < t {
            return Err(format!("connection closed after {done} of {t} bytes"));
        }
    }
    Ok(())
}

pub fn sha256_file(p: &Path) -> Result<String, String> {
    let mut f = std::fs::File::open(p).map_err(|e| e.to_string())?;
    let mut h = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    loop {
        let n = f.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        h.update(&buf[..n]);
    }
    Ok(h.finalize().iter().map(|b| format!("{b:02x}")).collect())
}

/// Folder for downloaded installers: inside the install (same disk the user chose), else the temp folder.
pub fn updates_dir(root: &Path) -> PathBuf {
    let d = root.join("data").join("downloads").join("updates");
    if std::fs::create_dir_all(&d).is_ok() && is_writable(&d) {
        return d;
    }
    let t = std::env::temp_dir().join("QAIAppBuilder-updates");
    let _ = std::fs::create_dir_all(&t);
    t
}

/// Download (resumable, direct -> proxy fallback) and verify `rel`; returns the path of the finished installer.
pub fn download(root: &Path, rel: &Release, progress: &mut dyn FnMut(u64, Option<u64>)) -> Result<PathBuf, String> {
    let dir = updates_dir(root);
    let final_path = dir.join(&rel.asset.name);
    if final_path.is_file() && verify(&final_path, &rel.asset).is_ok() {
        return Ok(final_path); // an earlier run already got it
    }
    let part = dir.join(format!("{}.part", rel.asset.name));
    let have = || std::fs::metadata(&part).map(|m| m.len()).unwrap_or(0);
    fetch_from_sources(
        |excluded| {
            let mut excluded = excluded.to_vec();
            // a proxy without a checksum could hand us anything: only github.com itself is allowed then
            if rel.asset.sha256.is_none() {
                excluded.extend(MIRRORS.iter().map(|m| (*m).to_owned()));
                excluded.extend(std::env::var("QAI_GITHUB_MIRROR").ok().map(|m| m.trim().to_owned()));
            }
            choose_source(&rel.asset.url, &excluded)
        },
        |source| download_part(&with_mirror(source, &rel.asset.url), &part, &mut *progress),
        // a stale or corrupt .part (e.g. resumed from a different proxy's bytes) is dropped and refetched
        || {
            verify(&part, &rel.asset).inspect_err(|_| {
                let _ = std::fs::remove_file(&part);
            })
        },
        have,
        Duration::from_secs(2),
        &ROUND_PAUSES,
    )?;
    let _ = std::fs::remove_file(&final_path);
    std::fs::rename(&part, &final_path).map_err(|e| e.to_string())?;
    Ok(final_path)
}

fn verify(p: &Path, a: &Asset) -> Result<(), String> {
    let len = std::fs::metadata(p).map_err(|e| e.to_string())?.len();
    if let Some(s) = a.size {
        if s != len {
            return Err(format!("size {len} != expected {s}"));
        }
    }
    let mut head = [0u8; 2];
    std::fs::File::open(p).and_then(|mut f| f.read_exact(&mut head)).map_err(|e| e.to_string())?;
    if &head != b"MZ" {
        return Err("not an executable".into());
    }
    if let Some(want) = &a.sha256 {
        let got = sha256_file(p)?;
        if !got.eq_ignore_ascii_case(want) {
            return Err(format!("sha256 mismatch (got {got}, expected {want})"));
        }
    }
    Ok(())
}

// ---------------------------------------------------------------------------------------------------------------
// install location
// ---------------------------------------------------------------------------------------------------------------

#[derive(Debug, PartialEq, Eq)]
pub enum Blocked {
    /// Not an installed copy (dev build, or the folder was copied by hand) - never update in place.
    NotRegistered,
    /// The folder this exe runs from differs from the one Inno Setup registered.
    Mismatch { running: String, registered: String },
    NotWritable(String),
}

/// `C:\X\` / `c:/x` / `\\?\C:\X` -> `c:\x` for comparing two spellings of one folder.
pub fn norm_path(p: &str) -> String {
    let p = p.trim().trim_start_matches(r"\\?\").replace('/', "\\");
    p.trim_end_matches('\\').to_ascii_lowercase()
}

#[cfg(windows)]
fn registered_install_dir() -> Option<String> {
    use windows::core::{w, PCWSTR};
    use windows::Win32::System::Registry::{RegGetValueW, HKEY_CURRENT_USER, RRF_RT_REG_SZ};
    let key: Vec<u16> = format!(r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{INNO_APP_ID}_is1")
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();
    for name in [w!("InstallLocation"), w!("Inno Setup: App Path")] {
        let mut size = 0u32;
        let rc = unsafe { RegGetValueW(HKEY_CURRENT_USER, PCWSTR(key.as_ptr()), name, RRF_RT_REG_SZ, None, None, Some(&mut size)) };
        if rc.0 != 0 || size < 2 {
            continue;
        }
        let mut buf = vec![0u16; (size as usize).div_ceil(2)];
        let rc = unsafe {
            RegGetValueW(HKEY_CURRENT_USER, PCWSTR(key.as_ptr()), name, RRF_RT_REG_SZ, None, Some(buf.as_mut_ptr() as *mut _), Some(&mut size))
        };
        if rc.0 == 0 {
            let s = String::from_utf16_lossy(&buf);
            let s = s.trim_end_matches('\0').to_owned();
            if !s.is_empty() {
                return Some(s);
            }
        }
    }
    None
}

#[cfg(not(windows))]
fn registered_install_dir() -> Option<String> {
    None
}

fn is_writable(dir: &Path) -> bool {
    let f = dir.join(format!(".write_test_{}", std::process::id()));
    let ok = std::fs::write(&f, b"x").is_ok();
    let _ = std::fs::remove_file(&f);
    ok
}

/// May we update the install `root` (= `{app}\app`, what `layout::find_app_root` returns) in place?
/// On success returns the wizard folder (`{app}`, the parent) to pass as `/DIR=`.
pub fn check_install(root: &Path) -> Result<PathBuf, Blocked> {
    let parent = root.parent().ok_or(Blocked::NotRegistered)?.to_path_buf();
    let registered = registered_install_dir().ok_or(Blocked::NotRegistered)?;
    let running = parent.display().to_string();
    if norm_path(&running) != norm_path(&registered) {
        return Err(Blocked::Mismatch { running, registered });
    }
    if !is_writable(root) {
        return Err(Blocked::NotWritable(root.display().to_string()));
    }
    Ok(parent)
}

/// Start the installer detached, silently, into `parent`, then the caller exits. `/UPDATE=1` tells the script this is
/// an in-place update (it restarts the app when it is done).
pub fn launch_installer(installer: &Path, parent: &Path, root: &Path) -> Result<(), String> {
    let log = updates_dir(root).join("install.log");
    let args = format!(
        "/SILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /UPDATE=1 /DIR=\"{}\" /LOG=\"{}\"",
        parent.display(),
        log.display()
    );
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const DETACHED_PROCESS: u32 = 0x0000_0008;
        const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
        std::process::Command::new(installer)
            .raw_arg(&args)
            .creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)
            .spawn()
            .map(|_| ())
            .map_err(|e| format!("{}: {e}", installer.display()))
    }
    #[cfg(not(windows))]
    {
        let _ = (installer, args);
        Err("self-update is Windows only".into())
    }
}

// ---------------------------------------------------------------------------------------------------------------
// state (skipped version, last check, on/off)
// ---------------------------------------------------------------------------------------------------------------

fn state_file(root: &Path) -> PathBuf {
    root.join("data").join("config").join("update-state.json")
}

pub fn load_state(root: &Path) -> Value {
    std::fs::read_to_string(state_file(root))
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .filter(Value::is_object)
        .unwrap_or_else(|| serde_json::json!({}))
}

pub fn save_state(root: &Path, v: &Value) {
    let f = state_file(root);
    if let Some(d) = f.parent() {
        let _ = std::fs::create_dir_all(d);
    }
    let _ = std::fs::write(f, serde_json::to_string_pretty(v).unwrap_or_default());
}

/// `auto_check` in update-state.json (default true); `QAI_NO_UPDATE=1` switches it off from the environment.
pub fn auto_check_enabled(root: &Path) -> bool {
    if std::env::var("QAI_NO_UPDATE").is_ok_and(|v| v == "1") {
        return false;
    }
    load_state(root).get("auto_check").and_then(Value::as_bool).unwrap_or(true)
}

/// `QAI_UPDATE_CHANNEL` (stable|beta) wins; else `channel` in update-state.json; default stable.
pub fn channel(root: &Path) -> Channel {
    if let Some(c) = std::env::var("QAI_UPDATE_CHANNEL").ok().as_deref().and_then(Channel::parse) {
        return c;
    }
    load_state(root).get("channel").and_then(Value::as_str).and_then(Channel::parse).unwrap_or(Channel::Stable)
}

pub fn set_channel(root: &Path, c: Channel) {
    let mut s = load_state(root);
    s["channel"] = Value::String(c.as_str().to_owned());
    // a version skipped on one channel must not hide the other channel's releases
    if let Some(o) = s.as_object_mut() {
        o.remove("skipped_version");
    }
    save_state(root, &s);
}

pub fn skipped_version(root: &Path) -> Option<Version> {
    load_state(root).get("skipped_version").and_then(Value::as_str).and_then(parse_tag)
}

pub fn set_skipped(root: &Path, v: &Version) {
    let mut s = load_state(root);
    s["skipped_version"] = Value::String(v.to_string());
    save_state(root, &s);
}

pub fn now_unix() -> u64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

pub fn last_check(root: &Path) -> u64 {
    load_state(root).get("last_check").and_then(Value::as_u64).unwrap_or(0)
}

pub fn set_last_check(root: &Path) {
    let mut s = load_state(root);
    s["last_check"] = Value::from(now_unix());
    save_state(root, &s);
}

/// Windows paths with non-ASCII characters trip some third-party tools the installer runs (see the iss warning).
pub fn has_non_ascii(p: &Path) -> bool {
    !p.display().to_string().is_ascii()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn v(s: &str) -> Version {
        Version::parse(s).unwrap()
    }

    #[test]
    fn only_a_newer_version_is_an_update() {
        assert!(is_newer(&v("3.2.1"), &v("3.2.2")));
        assert!(is_newer(&v("3.2.9"), &v("3.2.10"))); // numeric, not string, comparison
        assert!(!is_newer(&v("3.2.2"), &v("3.2.2")));
        assert!(!is_newer(&v("3.2.2"), &v("3.2.1"))); // withdrawn release / dev build
        assert!(is_newer(&v("3.3.0-beta.1"), &v("3.3.0")));
        assert!(!is_newer(&v("3.3.0"), &v("3.3.0-beta.1")));
    }

    #[test]
    fn tags() {
        assert_eq!(parse_tag("v3.2.2"), Some(v("3.2.2")));
        assert_eq!(parse_tag("3.2.2"), Some(v("3.2.2")));
        assert_eq!(parse_tag("nightly"), None);
        assert_eq!(tag_from_location("https://github.com/o/r/releases/tag/v3.2.2").as_deref(), Some("v3.2.2"));
        assert_eq!(tag_from_location("https://github.com/o/r/releases"), None);
    }

    #[test]
    fn api_release_picks_the_arch_and_the_digest() {
        let j = serde_json::json!({
            "tag_name": "v3.2.2", "body": " notes ", "draft": false, "prerelease": false,
            "assets": [
                {"name": "QAIAppBuilder-3.2.2-qairt2.48.40-arm64-setup.exe", "browser_download_url": "https://x/arm", "size": 5},
                {"name": "QAIAppBuilder-3.2.2-qairt2.48.40-x64-setup.exe", "browser_download_url": "https://x/x64", "size": 7,
                 "digest": format!("sha256:{}", "AB".repeat(32))},
                {"name": "QAIAppBuilder-3.2.2-qairt2.48.40-x64-setup.exe.sha256", "browser_download_url": "https://x/x64.sha256"}
            ]
        });
        let r = parse_api_release(&j, "x64", Channel::Stable).unwrap().unwrap();
        assert_eq!(r.version, v("3.2.2"));
        assert_eq!(r.notes, "notes");
        assert_eq!(r.asset.url, "https://x/x64");
        assert_eq!(r.asset.size, Some(7));
        assert_eq!(r.asset.sha256.as_deref(), Some("ab".repeat(32).as_str()));
        assert_eq!(r.asset.sha_url.as_deref(), Some("https://x/x64.sha256"));
        assert_eq!(parse_api_release(&j, "arm64", Channel::Stable).unwrap().unwrap().asset.url, "https://x/arm");
    }

    #[test]
    fn api_release_without_installer_or_prerelease_is_no_update() {
        let none = serde_json::json!({"tag_name": "v9.0.0", "assets": []});
        assert_eq!(parse_api_release(&none, "x64", Channel::Stable).unwrap(), None);
        let pre = serde_json::json!({"tag_name": "v9.0.0", "prerelease": true, "assets": []});
        assert_eq!(parse_api_release(&pre, "x64", Channel::Stable).unwrap(), None);
        assert!(parse_api_release(&serde_json::json!({"assets": []}), "x64", Channel::Stable).is_err());
    }

    fn rel_json(tag: &str, pre: bool, with_installer: bool) -> Value {
        let assets = if with_installer {
            serde_json::json!([{"name": format!("QAIAppBuilder-{}-qairt1-x64-setup.exe", tag.trim_start_matches('v')),
                                "browser_download_url": format!("https://x/{tag}")}])
        } else {
            serde_json::json!([])
        };
        serde_json::json!({"tag_name": tag, "prerelease": pre, "draft": false, "assets": assets})
    }

    #[test]
    fn stable_never_offers_a_prerelease_even_when_only_the_tag_says_so() {
        // GitHub flag missing, but the tag has a suffix
        let j = rel_json("v3.3.0-beta.1", false, true);
        assert_eq!(parse_api_release(&j, "x64", Channel::Stable).unwrap(), None);
        assert!(parse_api_release(&j, "x64", Channel::Beta).unwrap().is_some());
        let flagged = rel_json("v3.3.0", true, true);
        assert_eq!(parse_api_release(&flagged, "x64", Channel::Stable).unwrap(), None);
    }

    #[test]
    fn beta_picks_the_highest_version_not_the_newest_publication() {
        // list order = publication order: a 3.2.2 hotfix was published AFTER the betas of 3.3.0
        let list = serde_json::json!([
            rel_json("v3.2.2", false, true),
            rel_json("v3.3.0-beta.2", true, true),
            rel_json("v3.3.0-beta.10", true, true),
            rel_json("v3.3.0-beta.1", true, true),
        ]);
        assert_eq!(pick_from_list(&list, "x64", Channel::Beta).unwrap().tag, "v3.3.0-beta.10"); // numeric, not text
        assert_eq!(pick_from_list(&list, "x64", Channel::Stable).unwrap().tag, "v3.2.2");
    }

    #[test]
    fn beta_users_get_the_final_release_and_skip_releases_without_an_installer() {
        let list = serde_json::json!([rel_json("v3.3.0", false, true), rel_json("v3.3.0-beta.3", true, true)]);
        assert_eq!(pick_from_list(&list, "x64", Channel::Beta).unwrap().tag, "v3.3.0");
        // the newest tag has no installer uploaded yet: offer the next best, not an error
        let list = serde_json::json!([rel_json("v3.3.0-beta.4", true, false), rel_json("v3.3.0-beta.3", true, true)]);
        assert_eq!(pick_from_list(&list, "x64", Channel::Beta).unwrap().tag, "v3.3.0-beta.3");
        assert!(pick_from_list(&serde_json::json!([]), "x64", Channel::Beta).is_none());
        assert!(pick_from_list(&serde_json::json!({"message": "rate limited"}), "x64", Channel::Beta).is_none());
    }

    #[test]
    fn what_a_user_on_each_version_is_offered() {
        let cur = |s: &str| parse_tag(s).unwrap();
        let list = serde_json::json!([rel_json("v3.3.0-beta.2", true, true), rel_json("v3.2.1", false, true)]);
        let beta = pick_from_list(&list, "x64", Channel::Beta).unwrap().version;
        let stable = pick_from_list(&list, "x64", Channel::Stable).unwrap().version;
        assert!(is_newer(&cur("3.2.1"), &beta)); // stable user who opted into beta
        assert!(!is_newer(&cur("3.2.1"), &stable)); // stable channel: nothing new
        assert!(!is_newer(&cur("3.3.0-beta.2"), &stable)); // beta user back on stable: never downgraded
        assert!(is_newer(&cur("3.3.0-beta.1"), &beta));
    }

    /// Runs `fetch_from_sources` over sources "a" then "" (direct); `script` = bytes each attempt adds and whether it
    /// finishes. Returns the result and the sources used, in order.
    fn drive(script: &[(u64, bool)], verified: &[bool]) -> (Result<(), String>, Vec<String>) {
        drive_rounds(script, verified, &[])
    }

    fn drive_rounds(script: &[(u64, bool)], verified: &[bool], rounds: &[Duration]) -> (Result<(), String>, Vec<String>) {
        let size = std::cell::Cell::new(0u64);
        let mut used = Vec::new();
        let mut steps = script.iter();
        let mut checks = verified.iter();
        let r = fetch_from_sources(
            |ex| ["a", ""].iter().find(|s| !ex.iter().any(|x| x == *s)).map(|s| s.to_string()),
            |src| {
                used.push(src.to_string());
                let &(add, done) = steps.next().unwrap_or(&(0, false));
                size.set(size.get() + add);
                done.then_some(()).ok_or_else(|| "eof".to_string())
            },
            || checks.next().copied().unwrap_or(true).then_some(()).ok_or_else(|| "sha256".to_string()),
            || size.get(),
            Duration::ZERO,
            rounds,
        );
        (r, used)
    }

    #[test]
    fn a_failing_mirror_is_dropped_and_direct_is_used() {
        let (r, used) = drive(&[(0, false), (0, false), (10, true)], &[]);
        assert_eq!(r, Ok(()));
        assert_eq!(used, ["a", "a", ""]);
    }

    #[test]
    fn a_source_that_makes_progress_is_resumed_not_dropped() {
        let big = PROGRESS_BYTES;
        let (r, used) = drive(&[(big, false), (big, false), (big, false), (big, true)], &[]);
        assert_eq!(r, Ok(()));
        assert_eq!(used, ["a"; 4]);
    }

    #[test]
    fn bad_content_drops_the_source_at_once_and_all_failing_is_an_error() {
        let (r, used) = drive(&[(5, true), (5, true)], &[false, true]);
        assert_eq!(r, Ok(()));
        assert_eq!(used, ["a", ""]);
        let (r, used) = drive(&[], &[]);
        assert_eq!(r, Err("eof".to_string()));
        assert_eq!(used, ["a", "a", "", ""]);
    }

    #[test]
    fn when_every_source_fails_a_later_round_tries_them_all_again() {
        let fail = (0, false);
        let (r, used) = drive_rounds(&[fail, fail, fail, fail, fail, fail, (9, true)], &[], &[Duration::ZERO]);
        assert_eq!(r, Ok(()));
        assert_eq!(used, ["a", "a", "", "", "a", "a", ""]);
        let (r, used) = drive_rounds(&[], &[], &[Duration::ZERO; 2]);
        assert!(r.is_err());
        assert_eq!(used.len(), 12); // 3 rounds, 2 sources, 2 tries each - then it gives up
    }

    /// Real network: `cargo test --lib -- --ignored real_download --nocapture`
    #[test]
    #[ignore]
    fn real_download() {
        let rel = fetch_latest("arm64", Channel::Stable).unwrap().unwrap();
        let root = std::env::temp_dir().join("qai_upd_real");
        let t = Instant::now();
        let p = download(&root, &rel, &mut |_, _| {}).unwrap();
        println!("downloaded and verified {} in {} s", p.display(), t.elapsed().as_secs());
    }

    #[test]
    fn atom_feed_tags() {
        let xml = r#"<entry><link rel="alternate" href="https://github.com/o/r/releases/tag/v3.3.0-beta.2"/></entry>
            <entry><link href="https://github.com/o/r/releases/tag/v3.2.1"/></entry>
            <entry><link href="https://github.com/o/r/releases/tag/v3.2.1"/></entry>"#;
        assert_eq!(parse_atom_tags(xml), vec!["v3.3.0-beta.2", "v3.2.1"]);
        assert!(parse_atom_tags("<feed/>").is_empty());
    }

    #[test]
    fn channel_names_and_state() {
        assert_eq!(Channel::parse(" Beta "), Some(Channel::Beta));
        assert_eq!(Channel::parse("nightly"), None);
        let d = std::env::temp_dir().join(format!("qai_upd_c_{}", std::process::id()));
        assert_eq!(channel(&d), Channel::Stable);
        set_skipped(&d, &v("3.2.5"));
        set_channel(&d, Channel::Beta);
        assert_eq!(channel(&d), Channel::Beta);
        assert_eq!(skipped_version(&d), None); // cleared when the channel changes
        std::fs::remove_dir_all(&d).ok();
    }

    #[test]
    fn expanded_assets_html() {
        let html = r#"<a href="/qualcomm/qai-appbuilder/releases/download/v3.2.2/QAIAppBuilder-3.2.2-qairt2.48.40-x64-setup.exe" rel="nofollow">x</a>
            <a href="/qualcomm/qai-appbuilder/releases/download/v3.2.2/QAIAppBuilder-3.2.2-qairt2.48.40-x64-setup.exe.sha256">s</a>
            <a href="/qualcomm/qai-appbuilder/releases/download/v3.2.2/other.zip">o</a>"#;
        let a = parse_expanded_assets(html, "v3.2.2", "x64").unwrap();
        assert_eq!(a.name, "QAIAppBuilder-3.2.2-qairt2.48.40-x64-setup.exe");
        assert!(a.url.starts_with("https://github.com/") && a.url.ends_with("x64-setup.exe"));
        assert!(a.sha_url.unwrap().ends_with(".exe.sha256"));
        assert!(parse_expanded_assets(html, "v3.2.2", "arm64").is_none());
    }

    #[test]
    fn sha_parsing() {
        let h = "a".repeat(64);
        assert_eq!(clean_sha(&format!("{h}  file.exe\n")), Some(h.clone()));
        assert_eq!(clean_sha(&format!("sha256:{}", h.to_uppercase())), Some(h));
        assert_eq!(clean_sha("nothex"), None);
    }

    #[test]
    fn path_spellings_compare_equal() {
        assert_eq!(norm_path(r"C:\Users\Me\QAIAppbuilder\"), norm_path(r"c:/users/me/qaiappbuilder"));
        assert_eq!(norm_path(r"\\?\C:\X"), norm_path(r"c:\x"));
        assert_ne!(norm_path(r"C:\A"), norm_path(r"C:\B"));
    }

    #[test]
    fn mirror_prefix() {
        assert_eq!(with_mirror("https://m/", "https://github.com/a"), "https://m/https://github.com/a");
        assert_eq!(with_mirror("", "https://github.com/a"), "https://github.com/a");
    }

    #[test]
    fn verify_checks_size_magic_and_hash() {
        let d = std::env::temp_dir().join(format!("qai_upd_t_{}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        let p = d.join("a.exe");
        std::fs::write(&p, b"MZ-payload").unwrap();
        let sha = sha256_file(&p).unwrap();
        let mut a = Asset { name: "a.exe".into(), url: String::new(), size: Some(10), sha256: Some(sha), sha_url: None };
        assert!(verify(&p, &a).is_ok());
        a.sha256 = Some("0".repeat(64));
        assert!(verify(&p, &a).unwrap_err().contains("mismatch"));
        a.sha256 = None;
        a.size = Some(11);
        assert!(verify(&p, &a).is_err());
        std::fs::write(&p, b"<html>").unwrap();
        a.size = None;
        assert!(verify(&p, &a).is_err());
        std::fs::remove_dir_all(&d).ok();
    }

    #[test]
    fn state_roundtrip() {
        let d = std::env::temp_dir().join(format!("qai_upd_s_{}", std::process::id()));
        assert_eq!(skipped_version(&d), None);
        set_skipped(&d, &v("3.2.5"));
        assert_eq!(skipped_version(&d), Some(v("3.2.5")));
        set_last_check(&d);
        assert!(last_check(&d) > 0);
        assert_eq!(skipped_version(&d), Some(v("3.2.5"))); // kept
        std::fs::remove_dir_all(&d).ok();
    }
}
