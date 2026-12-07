# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: PLR0912, PLR0915, PLR0917, PLR2004, S310 - ported runtime: HTTP status codes and small limits read better inline; keyword-style skill signatures; net.open_url only opens https:// URLs; one branch per outcome; ported linear flow
"""
skills/diff_download.py - release done -> check Diff -> download Diff (S15)
=================================================================

Flow:
  1) release_diff (check_released + diffStatus) confirms the release and that the Diff is
  downloadable
  2) for every distro of the target build call
       GET /chipSoftware/serviceRequests/{ST}/releases/{build}/distros/{distroId}
           ?downloadType=Diff&downloadEntity=Product&baseBuildId={base}
     to get the pre-signed download link
  3) by default only the links and file sizes (HEAD) are listed, nothing is downloaded;
     files are written only when save_dir is given (a Diff can be large: check the size first).

Security: a pre-signed URL is a temporary credential. The message never shows the full URL; it is
          only in data.
"""

from __future__ import annotations

import os
import re
import urllib.error
import urllib.request

from .. import log, net
from ..config import long_call_timeout
from ..qsc_client import QSCClient, QSCError, get_client
from .cr_skills import release_diff
from .st_skills import SkillResult, _err, _handle_qsc_error, _short


def _human(n: int | None) -> str:
    if not n:
        return "unknown size"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return str(n)


def _head_size(url: str) -> int | None:
    try:
        req = urllib.request.Request(url, method="HEAD")
        with net.open_url(req, timeout=30) as r:
            return int(r.headers.get("Content-Length") or 0) or None
    except Exception as exc:  # noqa: BLE001 - size is only a hint
        # Type only: the message of a failed request can contain the signed URL.
        log.debug("HEAD size lookup failed: %s", type(exc).__name__)
        return None


def _safe_name(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|]+', "_", s)
    if len(s) <= 150:
        return s
    # Too long: cut the middle and keep the end (with the extension)
    return s[:70] + "..." + s[-77:]


def _download(url: str, dest: str) -> int:
    """Stream to dest and return the byte count. Written as .part, renamed when complete."""
    part = dest + ".part"
    total = 0
    with net.open_url(url, timeout=long_call_timeout()) as r, open(part, "wb") as f:
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
            total += len(chunk)
    os.replace(part, dest)
    return total


def download_diff(
    st_id: int,
    target_build: str,
    base_build: str,
    distro_names: list[str] | None = None,
    save_dir: str | None = None,
    client: QSCClient | None = None,
) -> SkillResult:
    """
    Get the download links of the Diff of target_build against base_build; write the files when
    save_dir is given.
    target_build is the full build ID released by the ST (e.g. ...PROD-1.90547.31).
    """
    if not target_build or not base_build:
        return _err("Both target_build and base_build are required.")
    c = client or get_client()

    try:
        dl = c.get(f"/chipSoftware/serviceRequests/{int(st_id)}/releases/{target_build}/distros")
    except QSCError as e:
        return _handle_qsc_error(e, f"listing the distros of build {target_build}")
    distros = dl if isinstance(dl, list) else (dl.get("data") or [])
    if distro_names:
        want = set(distro_names)
        distros = [d for d in distros if d.get("distroName") in want]
    if not distros:
        return _err("No downloadable distro was found.")

    if save_dir:
        os.makedirs(save_dir, exist_ok=True)

    lines = [f"Diff download: {_short(base_build)} -> {_short(target_build)} (ST {st_id})"]
    results, ok_count = [], 0
    for d in distros:
        name, did = d.get("distroName") or "?", d.get("distroId")
        path = f"/chipSoftware/serviceRequests/{int(st_id)}/releases/{target_build}/distros/{did}"
        try:
            r = c.get(
                path,
                {"downloadType": "Diff", "downloadEntity": "Product", "baseBuildId": base_build},
            )
        except QSCError as e:
            body = getattr(e, "body", "") or str(e)
            if "No diffs found" in body:
                lines.append(
                    f"  [!] {name}: the Diff has not been generated yet; trigger its generation "
                    f"on the QPM web page first (the QSC API has no endpoint for that)"
                )
            else:
                lines.append(f"  [x] {name}: {str(e)[:160]}")
            results.append({"distroName": name, "ok": False})
            continue

        # The Diff/Product links are in images[] (one per changed image); the top level may have no
        # downloadUrl
        files = [
            {
                "image": im.get("imageName"),
                "build": im.get("imageBuildId"),
                "url": im.get("downloadUrl"),
            }
            for im in (r.get("images") or [])
            if im.get("downloadUrl")
        ]
        if r.get("downloadUrl"):
            files.insert(0, {"image": "(product)", "build": target_build, "url": r["downloadUrl"]})
        if not files:
            lines.append(f"  [x] {name}: the API returned no downloadUrl")
            results.append({"distroName": name, "ok": False})
            continue

        lines.append(f"  [ok] {name}: {len(files)} Diff package(s)")
        item = {"distroName": name, "ok": True, "aboutUrl": r.get("aboutUrl"), "files": []}
        for f in files:
            url = f["url"]
            size = _head_size(url)
            entry = {"image": f["image"], "build": f["build"], "downloadUrl": url, "size": size}
            if save_dir:
                m = re.search(r"/([^/?]+)\?", url)
                fname = (
                    _safe_name(m.group(1))
                    if m and "." in m.group(1)
                    else _safe_name(
                        f"{f['image']}__{_short(base_build)}_to_{_short(target_build)}.zip"
                    )
                )
                dest = os.path.join(save_dir, fname)
                try:
                    n = _download(url, dest)
                    entry["saved_to"] = dest
                    lines.append(f"       - {f['image']}: downloaded {_human(n)} -> {dest}")
                    ok_count += 1
                except (urllib.error.URLError, OSError) as e:
                    entry["error"] = str(e)
                    lines.append(f"       - {f['image']}: download failed {e}")
            else:
                lines.append(f"       - {f['image']} ({f['build']}): {_human(size)}")
                ok_count += 1
            item["files"].append(entry)
        if not save_dir:
            lines.append("       (nothing was written; pass save_dir to download)")
        results.append(item)

    return SkillResult(ok=ok_count > 0, data={"results": results}, message="\n".join(lines))


def release_diff_download(
    st_id: int,
    base_build: str,
    cr_ids: list[int | str] | None = None,
    distro_names: list[str] | None = None,
    save_dir: str | None = None,
    client: QSCClient | None = None,
) -> SkillResult:
    """Release check -> Diff status -> Diff download in one go.

    If the Diff is not ready only the earlier status is returned.
    """
    c = client or get_client()
    rd = release_diff(
        st_id=st_id, cr_ids=cr_ids, base_build=base_build, distro_names=distro_names, client=c
    )
    target = (rd.data or {}).get("target_build") if isinstance(rd.data, dict) else None
    diff = (rd.data or {}).get("diff") or {}
    if not rd.ok or not target or diff.get("all_available") is not True:
        return rd  # fail closed: release AND all diff availability checks must pass
    dd = download_diff(
        st_id=st_id,
        target_build=target,
        base_build=base_build,
        distro_names=distro_names,
        save_dir=save_dir,
        client=c,
    )
    return SkillResult(
        ok=dd.ok,
        data={"release_diff": rd.data, "download": dd.data},
        message=rd.message + "\n\n" + "-" * 30 + "\n" + dd.message,
    )
