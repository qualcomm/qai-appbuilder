# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLR0912, PLR0915, PLR0917 - ported runtime: keyword-style skill signatures; one branch per outcome; ported linear flow
"""
skills/tool_skills.py - tool lookups
=========================================

Covers:
  S07  tool download (find a tool by name / OS / architecture, return the download link)
  S17  tool license check (check_tool_license)

Endpoints (the official OpenAPI is authoritative):
  GET /tools?name=                          server-side filter by name (once wrongly judged invalid)
  GET /tools/{id}/releases                  filterable by targetOperatingSystem / targetArchitecture
  / branch
  GET /tools/{id}/download                  needs version + targetOperatingSystem, optional
  targetArchitecture
                                            returns {"downloadURL": "..."}
  GET /tools/{id}/features/{featureId}/checkLicense   returns {"entitled": true|false}

Past problems (fixed):
  - The old download passed releaseId, which the API rejects with a 500 that was mistaken for a
  "known API issue".
  - The old version scanned the first 300 /tools rows on the client; it now filters by name on the
  server.
  - The response field is downloadURL (upper-case URL); the old code only read downloadUrl.
"""

from __future__ import annotations

from ..qsc_client import QSCClient, QSCError, get_client
from .st_skills import SkillResult, _err, _handle_qsc_error

# Names users often write -> the API's targetOperatingSystem values
_OS_ALIASES = {
    "windows": "Windows",
    "win": "Windows",
    "linux": "Linux",
    "ubuntu": "Ubuntu",
    "mac": "macOS",
    "macos": "macOS",
    "osx": "macOS",
    "android": "LinuxAndroid",
    "linuxandroid": "LinuxAndroid",
    "qnx7": "QNX7",
    "qnx8": "QNX8",
}
_ARCH_ALIASES = {
    "x64": "x64",
    "amd64": "x64",
    "x86": "x86",
    "arm64": "ARM64",
    "aarch64": "ARM64",
    "arm32": "ARM32",
    "arm": "ARM32",
    "any": "Any",
}


def _norm_os(v: str | None) -> str | None:
    return _OS_ALIASES.get(v.strip().lower(), v.strip()) if v else None


def _norm_arch(v: str | None) -> str | None:
    return _ARCH_ALIASES.get(v.strip().lower(), v.strip()) if v else None


def _find_tools(c: QSCClient, name: str, limit: int = 5) -> list[dict]:
    """
    First filter by name on the server (it matches the internal tool name such as qpm, not the
    display name).
    Observed: on no match the server answers 403 instead of an empty list, so both an error and an
              empty
    result fall back to a client-side scan (about 661 tools, 100 per page) matching display and
    internal
    names by substring.
    """
    try:
        resp = c.get("/tools", {"name": name, "pageSize": 100})
        items = (resp.get("data") if isinstance(resp, dict) else resp) or []
        if items:
            return items[:limit]
    except QSCError:
        pass
    low = name.lower().strip()
    out: list[dict] = []
    for page in range(8):
        resp = c.get("/tools", {"pageSize": 100, "pageNumber": page})
        rows = (resp.get("data") if isinstance(resp, dict) else resp) or []
        for t in rows:
            if low in (t.get("displayName") or "").lower() or low in (t.get("name") or "").lower():
                out.append(t)
        if out or not rows:
            break
    return out[:limit]


# ------------------------------------------------------------------------------
# S07 - tool download
# ------------------------------------------------------------------------------
def find_and_download_tool(
    name: str,
    platform: str | None = None,
    version: str | None = None,
    architecture: str | None = None,
    branch: str | None = None,
    latest_only: bool = True,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    Find tools by name and return their download links.

    Arguments:
        name         : tool name keyword (e.g. "qpm", "Package Manager")
        platform     : target OS (windows / linux / ubuntu / macos / android / qnx7 / qnx8)
        version      : version (exact match with "1.0.121.1"; a prefix such as "1.0.121" also
                       filters)
        architecture : target architecture (x64 / x86 / arm64 / arm32 / any)
        branch       : release branch (e.g. Production)
        latest_only  : when True keep only the newest version per (OS, architecture)
    """
    if not name or not name.strip():
        return _err("A tool name keyword is required.")
    c = client or get_client()
    os_name, arch = _norm_os(platform), _norm_arch(architecture)

    try:
        tools = _find_tools(c, name)
    except QSCError as e:
        return _handle_qsc_error(e, "listing tools")
    if not tools:
        return SkillResult(
            ok=True,
            data={"tools": []},
            message=(
                f"No tool whose name contains '{name}' was found; "
                "try a broader keyword (e.g. 'qpm', 'sdk')."
            ),
        )

    results: list[dict] = []
    errors: list[str] = []
    for tool in tools:
        tid = tool.get("id") or tool.get("toolId")
        tname = tool.get("displayName") or tool.get("name") or tid
        if not tid:
            continue

        params: dict = {"pageSize": 100}
        if os_name:
            params["targetOperatingSystem"] = os_name
        if arch:
            params["targetArchitecture"] = arch
        if branch:
            params["branch"] = branch
        try:
            resp = c.get(f"/tools/{tid}/releases", params)
        except QSCError as e:
            errors.append(f"{tname}: could not list versions ({str(e)[:80]})")
            continue
        rels = (resp.get("data") if isinstance(resp, dict) else resp) or []

        if version:
            exact = [r for r in rels if r.get("version") == version]
            rels = exact or [r for r in rels if (r.get("version") or "").startswith(version)]
        # The list is newest first; keep only the newest per (OS, architecture)
        if latest_only:
            seen, picked = set(), []
            for r in rels:
                k = (
                    r.get("targetOperatingSystem"),
                    r.get("targetArchitecture"),
                    r.get("operatingSystemDistributionType"),
                )
                if k not in seen:
                    seen.add(k)
                    picked.append(r)
            rels = picked
        rels = rels[:6]

        for r in rels:
            item = {
                "toolId": tid,
                "toolName": tname,
                "version": r.get("version"),
                "branch": r.get("releaseBranch"),
                "os": r.get("targetOperatingSystem"),
                "arch": r.get("targetArchitecture"),
                "distro": r.get("operatingSystemDistributionType"),
                "releaseDate": (r.get("releaseDate") or "")[:10],
                "downloadUrl": "",
            }
            q = {
                "version": r.get("version"),
                "targetOperatingSystem": r.get("targetOperatingSystem"),
            }
            if r.get("targetArchitecture"):
                q["targetArchitecture"] = r["targetArchitecture"]
            try:
                d = c.get(f"/tools/{tid}/download", q)
                item["downloadUrl"] = (
                    (d.get("downloadURL") or d.get("downloadUrl") or "")
                    if isinstance(d, dict)
                    else ""
                )
            except QSCError as e:
                errors.append(
                    f"{tname} v{item['version']} [{item['os']}]: could not get the download link "
                    f"({str(e)[:80]})"
                )
            results.append(item)

    if not results:
        return _err("No version matches." + (("\n" + "\n".join(errors)) if errors else ""))

    lines = [f"Found {len(results)} tool version(s) matching '{name}':"]
    for r in results:
        tag = "/".join(x for x in (r["os"], r["arch"], r["distro"]) if x)
        lines.append(
            f"  - {r['toolName']}  v{r['version']}  [{tag}]  {r['releaseDate']}  ({r['branch']})"
        )
        lines.append(
            "     link: "
            + (
                r["downloadUrl"].split("?")[0] + "?... (the pre-signed link is in data)"
                if r["downloadUrl"]
                else "[!] download link not available"
            )
        )
    if errors:
        lines.append("\n[!] Some lookups failed: " + "; ".join(errors))
    return SkillResult(ok=True, data={"tools": results}, message="\n".join(lines))


# ------------------------------------------------------------------------------
# S17 - tool license check
# ------------------------------------------------------------------------------
def check_tool_license(
    feature_id: str,
    tool_id: str | None = None,
    tool_name: str | None = None,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    Check whether you are licensed for a feature of a tool (GET
    /tools/{id}/features/{featureId}/checkLicense).

    Arguments:
        feature_id : feature UUID (the API offers no feature list; get it elsewhere)
        tool_id    : tool UUID; if unknown pass tool_name to look it up in /tools by name
        tool_name  : tool name keyword (used only when it matches exactly one tool)
    """
    if not feature_id:
        return _err("feature_id (the feature UUID) is required.")
    c = client or get_client()

    if not tool_id:
        if not tool_name:
            return _err("tool_id or tool_name is required.")
        try:
            hits = _find_tools(c, tool_name, limit=10)
        except QSCError as e:
            return _handle_qsc_error(e, "listing tools")
        if len(hits) != 1:
            names = (
                ", ".join((t.get("displayName") or t.get("name") or "?") for t in hits) or "(none)"
            )
            return _err(
                f"The name '{tool_name}' matches {len(hits)} tool(s): {names}. Use tool_id instead."
            )
        tool_id = hits[0]["id"]
        tool_name = hits[0].get("displayName") or hits[0].get("name")

    try:
        r = c.get(f"/tools/{tool_id}/features/{feature_id}/checkLicense")
    except QSCError as e:
        return _handle_qsc_error(e, "checking the license")

    entitled = bool(r.get("entitled")) if isinstance(r, dict) else False
    label = tool_name or tool_id
    return SkillResult(
        ok=True,
        data={"toolId": tool_id, "featureId": feature_id, "entitled": entitled},
        message=(
            f"{'[licensed]' if entitled else '[not licensed]'} tool {label}, feature {feature_id}"
        ),
    )
