# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""``mcp_manage inspect_package`` (nested zip -> what is inside) and the package cleanup on ``remove``."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import tarfile

import pytest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from qai.chat.adapters import mcp_wheel_installer as wi
from qai.chat.adapters.mcp_manage_tool import MCP_MANAGE_TOOL_SCHEMA, McpManageToolHandler
from qai.chat.adapters.mcp_package_inspector import format_report, inspect_package
from qai.chat.application.ports import McpServerStatus
from qai.chat.domain.mcp_server import McpServerConfig, McpTransport


def _wheel_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("demo_mcp-1.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: demo-mcp\nVersion: 1.0\n")
        z.writestr("demo_mcp-1.0.dist-info/entry_points.txt", "[console_scripts]\ndemo-mcp = demo_mcp:main\n")
        z.writestr("demo_mcp-1.0.dist-info/top_level.txt", "demo_mcp\n")
        z.writestr("demo_mcp/__init__.py", "def main():\n    pass\n")
    return buf.getvalue()


def _zip_of(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)
    return buf.getvalue()


def _bundle(tmp: Path) -> Path:
    """zip -> zip -> {wheel in mcp/, 3 SKILL.md, README, PDF}: the shape of the real Qraft package."""
    inner = _zip_of({
        "pkg/mcp/demo_mcp-1.0-py3-none-any.whl": _wheel_bytes(),
        "pkg/README.md": b"run: demo-mcp --stdio",
        "pkg/skills/a/SKILL.md": b"# a",
        "pkg/skills/b/SKILL.md": b"# b",
        "pkg/catalog.pdf": b"%PDF",
    })
    outer = tmp / "bundle.zip"
    outer.write_bytes(_zip_of({"Cover.pdf": b"%PDF", "inner.zip": inner}))
    return outer


def test_nested_zip_is_opened_and_the_wheel_next_to_skill_documents_is_found(tmp_path: Path) -> None:
    rep = inspect_package(_bundle(tmp_path), tmp_path / "out")
    assert rep.ok
    assert len(rep.wheels) == 1 and rep.wheels[0][1] == "demo-mcp" and rep.wheels[0][3] == ("demo-mcp",)
    assert len(rep.skill_md) == 2 and rep.pdfs == 2 and rep.readmes
    text = format_report(rep)
    assert "install_wheel" in text and "demo_mcp-1.0-py3-none-any.whl" in text
    assert "CONTAINS an MCP server" in text
    assert "NOT an MCP server" in text   # the SKILL.md notice


def test_a_package_without_wheel_or_program_says_there_is_no_mcp_server(tmp_path: Path) -> None:
    z = tmp_path / "docs.zip"
    z.write_bytes(_zip_of({"x/SKILL.md": b"# s", "x/ref.md": b"r"}))
    text = format_report(inspect_package(z, tmp_path / "o"))
    assert "NO .whl and NO .exe" in text and "install-skill" in text


def test_a_program_package_points_at_add(tmp_path: Path) -> None:
    z = tmp_path / "prog.zip"
    z.write_bytes(_zip_of({"windows_arm64/tool.exe": b"MZ", "manifest.json": b"{}", "data/s.sqlite3": b"x"}))
    text = format_report(inspect_package(z, tmp_path / "o"))
    assert 'action="add"' in text and "tool.exe" in text and "manifest.json" in text and "databases" in text


def test_the_upload_id_of_a_chat_attachment_is_left_out_of_the_folder_name(tmp_path: Path) -> None:
    for name, folder in (
        ("01MAJY8VG6KHMNARG1FA51MP88_HS11-70030-3.zip", "HS11-70030-3"),
        ("HS11-70030-3.zip", "HS11-70030-3-2"),  # same package again: nothing is overwritten
        ("release_2026_tools.zip", "release_2026_tools"),  # an ordinary underscore name is kept
    ):
        package = tmp_path / name
        package.write_bytes(_zip_of({"a.txt": b"x"}))
        inspect_package(package, default_parent=tmp_path / "out")
        assert (tmp_path / "out" / folder / "a.txt").is_file()


def test_tar_archives_are_opened_too(tmp_path: Path) -> None:
    t = tmp_path / "p.tar"
    with tarfile.open(t, "w") as tf:
        data = _wheel_bytes()
        ti = tarfile.TarInfo("mcp/demo_mcp-1.0-py3-none-any.whl")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    assert len(inspect_package(t, tmp_path / "o").wheels) == 1


def test_zip_slip_members_are_skipped_not_written(tmp_path: Path) -> None:
    z = tmp_path / "evil.zip"
    z.write_bytes(_zip_of({"../escaped.txt": b"x", "ok/SKILL.md": b"# ok"}))
    rep = inspect_package(z, tmp_path / "o")
    assert rep.ok and not (tmp_path / "escaped.txt").exists()
    assert any("unsafe path" in w for w in rep.warnings) and len(rep.skill_md) == 1


def test_a_missing_or_broken_package_is_a_readable_failure_not_an_exception(tmp_path: Path) -> None:
    assert "does not exist" in format_report(inspect_package(tmp_path / "nope.zip"))
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    assert "FAILED" in format_report(inspect_package(bad, tmp_path / "o"))


def test_a_bare_wheel_and_an_unpacked_folder_work(tmp_path: Path) -> None:
    w = tmp_path / "demo_mcp-1.0-py3-none-any.whl"
    w.write_bytes(_wheel_bytes())
    assert len(inspect_package(w).wheels) == 1
    assert len(inspect_package(tmp_path).wheels) == 1


def _run(handler: McpManageToolHandler, **arguments: Any) -> str:
    return asyncio.run(handler.execute(SimpleNamespace(arguments=arguments)))  # type: ignore[arg-type]


class _Reg:
    def __init__(self, cfgs: list[McpServerConfig]) -> None:
        self.cfgs = {c.name: c for c in cfgs}

    def global_enabled(self) -> bool:
        return True

    async def list_servers(self) -> tuple[McpServerStatus, ...]:
        return tuple(McpServerStatus(config=c, connected=True, tool_count=1, tool_names=("t",), error="") for c in self.cfgs.values())

    async def remove_server(self, name: str) -> bool:
        return self.cfgs.pop(name, None) is not None


def test_tool_inspect_package_action_and_schema(tmp_path: Path) -> None:
    props = MCP_MANAGE_TOOL_SCHEMA["function"]["parameters"]["properties"]
    assert "inspect_package" in props["action"]["enum"] and "path" in props and "dest" in props
    h = McpManageToolHandler(registry=_Reg([]), data_dir=tmp_path)
    assert "needs 'path'" in _run(h, action="inspect_package")
    out = _run(h, action="inspect_package", path=str(_bundle(tmp_path)), dest=str(tmp_path / "o"))
    assert "install_wheel" in out and "demo_mcp-1.0-py3-none-any.whl" in out


# ── remove: the wheel leaves the shared environment ─────────────────────────


def _env(tmp_path: Path, members: list[dict[str, str]]) -> tuple[Path, Path]:
    env_dir = tmp_path / "mcp_packages" / "_envs" / "shared"
    scripts = env_dir / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    exe = scripts / "demo-mcp.exe"
    exe.write_bytes(b"")
    (env_dir / "env.json").write_text(json.dumps({"wheels": members}), encoding="utf-8")
    return env_dir, exe


def _fake_runner(calls: list[list[str]], rc: int = 0, required_by: dict[str, list[str]] | None = None,
                 query_rc: int = 0):
    """Records the uninstall commands; answers the dependency query (``python -c <script> <dists>``)
    with ``required_by`` (default: nothing depends on anything)."""
    def run(cmd: list[str], timeout: int) -> tuple[int, str]:
        if len(cmd) > 2 and cmd[1] == "-c":
            if query_rc:
                return query_rc, "boom"
            names = cmd[3:]
            return 0, json.dumps({n: (required_by or {}).get(n, []) for n in names})
        calls.append(cmd)
        return rc, "err" if rc else ""
    return run


def test_remove_uninstalls_only_this_servers_wheel_and_updates_the_manifest(tmp_path: Path) -> None:
    env_dir, exe = _env(tmp_path, [
        {"dist": "demo-mcp", "version": "1.0", "path": "x.whl", "server": "demo"},
        {"dist": "other-mcp", "version": "2", "path": "y.whl", "server": "other"},
    ])
    calls: list[list[str]] = []
    note = asyncio.run(wi.uninstall_wheel_for_server("demo", str(exe), data_dir=tmp_path, runner=_fake_runner(calls), uv_path=None))
    assert "demo-mcp" in note and len(calls) == 1 and "uninstall" in calls[0] and "demo-mcp" in calls[0]
    assert [m["dist"] for m in wi._read_manifest(env_dir)] == ["other-mcp"]


def test_a_wheel_another_server_also_lists_is_kept(tmp_path: Path) -> None:
    _, exe = _env(tmp_path, [
        {"dist": "demo-mcp", "version": "1.0", "path": "x.whl", "server": "a"},
        {"dist": "demo_mcp", "version": "1.0", "path": "x.whl", "server": "b"},
    ])
    calls: list[list[str]] = []
    note = asyncio.run(wi.uninstall_wheel_for_server("a", str(exe), data_dir=tmp_path, runner=_fake_runner(calls), uv_path=None))
    assert calls == [] and "another server" in note


def test_a_failed_uninstall_is_reported_and_stays_in_the_manifest(tmp_path: Path) -> None:
    env_dir, exe = _env(tmp_path, [{"dist": "demo-mcp", "version": "1.0", "path": "x.whl", "server": "demo"}])
    note = asyncio.run(wi.uninstall_wheel_for_server("demo", str(exe), data_dir=tmp_path, runner=_fake_runner([], rc=1), uv_path=None))
    assert "could not uninstall" in note
    assert [m["dist"] for m in wi._read_manifest(env_dir)] == ["demo-mcp"]


def test_an_old_manifest_without_server_names_says_so_instead_of_guessing(tmp_path: Path) -> None:
    _, exe = _env(tmp_path, [{"dist": "demo-mcp", "version": "1.0", "path": "x.whl"}])
    calls: list[list[str]] = []
    note = asyncio.run(wi.uninstall_wheel_for_server("demo", str(exe), data_dir=tmp_path, runner=_fake_runner(calls), uv_path=None))
    assert calls == [] and "stays installed" in note


def test_programs_and_remote_servers_are_not_touched(tmp_path: Path) -> None:
    for cmd in ("C:/WoS_AI/mcp/tool.exe", ""):
        assert asyncio.run(wi.uninstall_wheel_for_server("x", cmd, data_dir=tmp_path, runner=_fake_runner([]), uv_path=None)) == ""


def test_remove_action_adds_the_package_note_but_still_removes(tmp_path: Path) -> None:
    _, exe = _env(tmp_path, [{"dist": "demo-mcp", "version": "1.0", "path": "x.whl", "server": "demo"}])
    reg = _Reg([McpServerConfig(name="demo", transport=McpTransport.STDIO, command=str(exe))])
    out = _run(McpManageToolHandler(registry=reg, data_dir=tmp_path), action="remove", name="demo")
    assert "Removed MCP server 'demo'" in out and "demo" not in reg.cfgs
    assert "Package:" in out


def test_remove_of_a_program_server_keeps_the_plain_message(tmp_path: Path) -> None:
    reg = _Reg([McpServerConfig(name="p", transport=McpTransport.STDIO, command="C:/x/tool.exe")])
    out = _run(McpManageToolHandler(registry=reg, data_dir=tmp_path), action="remove", name="p")
    assert out == "Removed MCP server 'p'."


def test_a_wheel_another_package_requires_is_kept_and_the_reply_says_by_whom(tmp_path: Path) -> None:
    # the companion-package case: 'catalog' was installed as its own server, 'validator' imports it
    env_dir, exe = _env(tmp_path, [
        {"dist": "catalog", "version": "1", "path": "c.whl", "server": "catalog"},
        {"dist": "validator", "version": "1", "path": "v.whl", "server": "validator"},
    ])
    calls: list[list[str]] = []
    note = asyncio.run(wi.uninstall_wheel_for_server(
        "catalog", str(exe), data_dir=tmp_path, uv_path=None,
        runner=_fake_runner(calls, required_by={"catalog": ["validator"]}),
    ))
    assert calls == []                                    # nothing uninstalled
    assert "catalog (required by validator)" in note
    assert {m["dist"] for m in wi._read_manifest(env_dir)} == {"catalog", "validator"}  # still recorded


def test_when_the_dependency_check_fails_the_wheel_is_kept(tmp_path: Path) -> None:
    env_dir, exe = _env(tmp_path, [{"dist": "demo-mcp", "version": "1.0", "path": "x.whl", "server": "demo"}])
    calls: list[list[str]] = []
    note = asyncio.run(wi.uninstall_wheel_for_server(
        "demo", str(exe), data_dir=tmp_path, uv_path=None, runner=_fake_runner(calls, query_rc=1),
    ))
    assert calls == [] and "could not check" in note
    assert [m["dist"] for m in wi._read_manifest(env_dir)] == ["demo-mcp"]


def test_only_the_servers_own_wheel_is_named_to_pip_never_its_dependencies(tmp_path: Path) -> None:
    _, exe = _env(tmp_path, [{"dist": "demo-mcp", "version": "1.0", "path": "x.whl", "server": "demo"}])
    calls: list[list[str]] = []
    asyncio.run(wi.uninstall_wheel_for_server("demo", str(exe), data_dir=tmp_path, uv_path=None, runner=_fake_runner(calls)))
    (cmd,) = calls
    assert cmd[-1] == "demo-mcp" and "-r" not in cmd and "--all" not in cmd


def test_the_dependency_query_reads_real_package_metadata(tmp_path: Path) -> None:
    # runs the query script in THIS interpreter: pytest requires pluggy, so pluggy is "required by" pytest
    import sys

    got = wi._required_by(Path(sys.executable), ["pluggy", "no-such-dist-xyz"], wi._default_runner)
    assert got is not None
    assert "pytest" in [d.lower() for d in got["pluggy"]]
    assert got["no-such-dist-xyz"] == []


# ── inspect_package never overwrites what is already there ────────────────────


def test_a_dest_that_already_has_content_gets_a_new_sub_folder_and_nothing_is_overwritten(tmp_path: Path) -> None:
    dest = tmp_path / "mine"
    (dest / "pkg").mkdir(parents=True)
    (dest / "pkg" / "README.md").write_text("the user's own file", encoding="utf-8")
    rep = inspect_package(_bundle(tmp_path), dest)
    assert rep.ok and Path(rep.root).parent == dest and Path(rep.root).name.startswith("bundle")
    assert (dest / "pkg" / "README.md").read_text(encoding="utf-8") == "the user's own file"
    assert any("new sub-folder" in w for w in rep.warnings)


def test_an_empty_or_missing_dest_is_used_as_is(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert Path(inspect_package(_bundle(tmp_path), empty).root) == empty
    missing = tmp_path / "new" / "place"
    assert Path(inspect_package(_bundle(tmp_path), missing).root) == missing


def test_inspecting_twice_never_mixes_the_two_unpacks(tmp_path: Path) -> None:
    parent = tmp_path / "data"
    z = _bundle(tmp_path)
    r1 = inspect_package(z, default_parent=parent)
    r2 = inspect_package(z, default_parent=parent)
    assert r1.root != r2.root and Path(r1.root).parent == Path(r2.root).parent == parent


def test_a_nested_archive_does_not_merge_into_a_same_named_folder(tmp_path: Path) -> None:
    # the outer zip ships a folder 'inner' AND an archive 'inner.zip'
    outer = tmp_path / "o.zip"
    outer.write_bytes(_zip_of({
        "inner/keep.txt": b"from the outer zip",
        "inner.zip": _zip_of({"keep.txt": b"from the inner zip"}),
    }))
    rep = inspect_package(outer, tmp_path / "x")
    root = Path(rep.root)
    assert (root / "inner" / "keep.txt").read_bytes() == b"from the outer zip"
    assert (root / "inner-2" / "keep.txt").read_bytes() == b"from the inner zip"


@pytest.mark.skipif(sys.platform != "win32", reason="the 260-character limit is a Windows limit")
def test_a_package_nested_beyond_260_characters_is_fully_unpacked_and_found(tmp_path: Path) -> None:
    # seen with the real Qraft package: the inner zip's deep skill folders failed half-way with
    # "path not found", the error was reported as a warning, and the wheel was never found
    deep_member = "/".join(["a_rather_long_folder_name_x"] * 8) + "/SKILL.md"
    inner = _zip_of({deep_member: b"# deep", "mcp/demo_mcp-1.0-py3-none-any.whl": _wheel_bytes()})
    outer = tmp_path / "deep.zip"
    outer.write_bytes(_zip_of({"inner.zip": inner}))
    parent = tmp_path / ("long_parent_" * 6)
    rep = inspect_package(outer, default_parent=parent)
    longest = max(len(p) for p in rep.skill_md) if rep.skill_md else 0
    assert longest > 260, "the test did not build a path past the limit"
    assert not rep.warnings, rep.warnings
    assert [w[1] for w in rep.wheels] == ["demo-mcp"] and len(rep.skill_md) == 1
    assert not rep.root.startswith("\\\\?\\") and not rep.wheels[0][0].startswith("\\\\?\\")  # shown without the prefix


def test_without_dest_the_tool_unpacks_under_the_app_data_folder(tmp_path: Path) -> None:
    h = McpManageToolHandler(registry=_Reg([]), data_dir=tmp_path / "appdata")
    out = _run(h, action="inspect_package", path=str(_bundle(tmp_path)))
    assert "NEW folder" in out
    assert str(tmp_path / "appdata" / "mcp_packages" / "_unpacked") in out


def test_the_manifest_records_which_server_each_wheel_was_installed_for(tmp_path: Path) -> None:
    env = tmp_path / "e"
    env.mkdir()
    assert wi._write_manifest(env, [{"dist": "d", "version": "1", "path": "p", "server": "s"}])
    assert wi._read_manifest(env)[0]["server"] == "s"


# ── remove: the unpacked package folder goes with the server ─────────────────


def _unpacked(tmp_path: Path, name: str) -> tuple[Path, Path]:
    pkg = tmp_path / "mcp_packages" / "_unpacked" / name
    exe = pkg / "inner" / "windows_arm64" / "tool.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    db = pkg / "inner" / "skills.sqlite3"
    db.write_bytes(b"db")
    return pkg, exe


def test_remove_deletes_the_unpacked_folder_the_server_ran_from(tmp_path: Path) -> None:
    pkg, exe = _unpacked(tmp_path, "sm-1")
    zip_ = tmp_path / "original.zip"
    zip_.write_bytes(b"zip")
    db = exe.parent.parent / "skills.sqlite3"
    reg = _Reg([McpServerConfig(name="sm", transport=McpTransport.STDIO, command=str(exe), args=("serve", "--database", f"sm={db}"))])
    out = _run(McpManageToolHandler(registry=reg, data_dir=tmp_path), action="remove", name="sm")
    assert "sm" not in reg.cfgs and not pkg.exists() and "deleted its unpacked folder" in out
    assert zip_.exists() and (tmp_path / "mcp_packages" / "_unpacked").is_dir()


def test_remove_keeps_a_folder_another_server_still_uses(tmp_path: Path) -> None:
    pkg, exe = _unpacked(tmp_path, "shared-1")
    reg = _Reg([
        McpServerConfig(name="a", transport=McpTransport.STDIO, command=str(exe)),
        McpServerConfig(name="b", transport=McpTransport.STDIO, command=str(exe)),
    ])
    out = _run(McpManageToolHandler(registry=reg, data_dir=tmp_path), action="remove", name="a")
    assert pkg.exists() and "kept unpacked folder" in out


def test_remove_never_deletes_outside_the_unpacked_folder(tmp_path: Path) -> None:
    outside = tmp_path / "user" / "tool.exe"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"x")
    (tmp_path / "mcp_packages" / "_unpacked").mkdir(parents=True)
    reg = _Reg([McpServerConfig(name="o", transport=McpTransport.STDIO, command=str(outside))])
    out = _run(McpManageToolHandler(registry=reg, data_dir=tmp_path), action="remove", name="o")
    assert outside.exists() and out == "Removed MCP server 'o'."
    # a path that only LOOKS like it is inside (.. escape) is not deleted either
    sneaky = tmp_path / "mcp_packages" / "_unpacked" / ".." / ".." / "user" / "tool.exe"
    reg = _Reg([McpServerConfig(name="s", transport=McpTransport.STDIO, command=str(sneaky))])
    _run(McpManageToolHandler(registry=reg, data_dir=tmp_path), action="remove", name="s")
    assert outside.exists()


def test_a_failed_delete_is_reported_not_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg, exe = _unpacked(tmp_path, "locked-1")

    def boom(_p: Path) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(wi, "_remove_tree", boom)
    reg = _Reg([McpServerConfig(name="l", transport=McpTransport.STDIO, command=str(exe))])
    out = _run(McpManageToolHandler(registry=reg, data_dir=tmp_path), action="remove", name="l")
    assert "Removed MCP server 'l'" in out and "could NOT delete" in out and pkg.exists()
