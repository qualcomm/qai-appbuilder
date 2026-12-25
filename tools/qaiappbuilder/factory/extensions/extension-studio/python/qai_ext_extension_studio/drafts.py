# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Drafts of extensions: create, copy, check, stage. Nothing here runs draft code."""

from __future__ import annotations

import io
import json
import re
import shutil
import time
import zipfile
from pathlib import Path
from typing import Any

from qai.platform.user_extensions.installer import ExtensionInstaller

TEMPLATES = ("skill-only", "tool", "tool-buttons", "dialog-settings")
_NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
_MAX_NAME = 40
#: Files bigger than this are listed in the install window without their text.
_MAX_SHOWN = 64 * 1024
#: The licence header of the template files: it is ours, not the user's extension's.
_HEADER = re.compile(r"\A(?:(?:#|//) .*\n)*?(?:#|//) SPDX-License-Identifier.*\n(?:#|//) -+\n\n?")
_IGNORE = shutil.ignore_patterns("__pycache__", ".git")
_SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(sk|ghp|AKIA)[-_A-Za-z0-9]{16,}"
    r"|(?i:password|passwd|secret|api_key|token)[\"']?\s*[:=]\s*[\"'][^\"'\s]{8,}[\"']"
)


class DraftError(ValueError):
    """A message for the assistant / the user."""


class Drafts:
    def __init__(self, data_root: Path, extension_root: Path) -> None:
        self._root = data_root / "extension" / "drafts"
        self._installed = data_root / "extension" / "installed"
        self._state = data_root / "extension" / "data" / "extension-studio"
        self._backups = self._state / "previous"
        self._studio = extension_root

    def run(self, action: str, name: str, *, title: str = "", template: str = "") -> str:
        if action == "list":
            return json.dumps({
                "drafts": _folders(self._root), "installed": _folders(self._installed),
            })
        folder = self._folder(name)
        simple = {
            "new": lambda: self._new(folder, name, title, template),
            "open": lambda: self._open(folder, name),
            "status": lambda: self._status(name),
            "restore": lambda: self._restore(folder, name),
        }
        if action in simple:
            return simple[action]()
        if action not in ("check", "request_install"):
            raise DraftError(f"unknown action {action!r}")
        summary = self.stage(name, keep=False)
        if action == "check":
            return json.dumps({"ok": True, "warnings": summary["warnings"],
                               "requires_python": summary["requires_python"],
                               "files": [f["path"] for f in summary["sources"]]})
        (self._state / f"{name}.json").unlink(missing_ok=True)
        return (
            "The user is asked to install it when your answer ends. It is NOT installed yet.\n"
            f"install_request: {name}@{time.time_ns()}"
        )

    def _status(self, name: str) -> str:
        out = {}
        for key, path in (("install", self._state / f"{name}.json"),
                          ("frontend_error", self._state / f"{name}.frontend.txt")):
            if path.is_file():
                out[key] = path.read_text(encoding="utf-8")
        if "install" not in out:
            out["install"] = "No install has been decided yet (the user may not have answered)."
        return json.dumps(out, ensure_ascii=False)

    def stage(self, name: str, *, keep: bool = True) -> dict[str, Any]:
        """Run every install check on the draft; ``keep`` leaves it staged (with a token)."""
        folder = self._folder(name)
        if not folder.is_dir():
            raise DraftError(f"there is no draft {name!r}")
        installer = ExtensionInstaller(self._installed)
        try:
            summary = installer.stage_folder(folder).summary()
        except (ValueError, OSError) as exc:
            raise DraftError(str(exc)) from None
        if summary["name"] != name:
            installer.discard(summary["token"])
            raise DraftError(f"extension.json name must be {name!r}")
        try:
            sources = _sources(folder)
            _compile(folder)
        except DraftError:
            installer.discard(summary["token"])
            raise
        if not keep:
            installer.discard(summary["token"])
        else:
            # About to be offered to the user: keep the version it would replace.
            self._backup(name)
            (self._state / f"{name}.frontend.txt").unlink(missing_ok=True)
        summary["warnings"] = [*summary["warnings"], *_secrets(folder)]
        # Warnings about another host are of no use to someone creating an extension here.
        summary["warnings"] = [
            w for w in summary["warnings"] if not w.startswith("ModelBuilder:")
        ]
        summary["sources"] = sources
        return summary

    def export(self, name: str) -> bytes:
        """The installed user extension as a ``.zip``; refused when it seems to hold a secret."""
        self._folder(name)
        installed = self._installed / name
        if not installed.is_dir():
            raise DraftError(f"no installed user extension {name!r}")
        found = _secrets(installed)
        if found:
            raise DraftError("; ".join(found))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(installed.rglob("*")):
                if path.is_file() and not {"__pycache__", ".git"} & set(path.parts):
                    archive.write(path, f"{name}/{path.relative_to(installed).as_posix()}")
        return buffer.getvalue()

    def frontend_error(self, name: str, message: str) -> None:
        self._folder(name)
        if (self._installed / name).is_dir():
            self._state.mkdir(parents=True, exist_ok=True)
            (self._state / f"{name}.frontend.txt").write_text(message[:2000], encoding="utf-8")

    def _backup(self, name: str) -> None:
        installed = self._installed / name
        if installed.is_dir():
            shutil.rmtree(self._backups / name, ignore_errors=True)
            shutil.copytree(installed, self._backups / name, ignore=_IGNORE)

    def _restore(self, folder: Path, name: str) -> str:
        previous = self._backups / name
        if not previous.is_dir():
            raise DraftError(f"there is no previous version of {name!r}")
        shutil.rmtree(folder, ignore_errors=True)
        shutil.copytree(previous, folder)
        return (self._describe(folder)
                + "\nThe previous version is now the draft: call request_install.")

    def record(self, name: str, outcome: dict[str, Any]) -> None:
        self._folder(name)
        self._state.mkdir(parents=True, exist_ok=True)
        (self._state / f"{name}.json").write_text(
            json.dumps(outcome, ensure_ascii=False), encoding="utf-8"
        )

    def _folder(self, name: str) -> Path:
        if not _NAME.fullmatch(name) or len(name) > _MAX_NAME:
            raise DraftError("name must be kebab-case, e.g. word-counter (max 40 characters)")
        if (self._studio.parent / name).exists():
            raise DraftError(f"{name!r} is a built-in extension; choose another name")
        return self._root / name

    def _new(self, folder: Path, name: str, title: str, template: str) -> str:
        if template not in TEMPLATES:
            raise DraftError(f"template must be one of {', '.join(TEMPLATES)}")
        if folder.exists() or (self._installed / name).exists():
            raise DraftError(f"{name!r} exists already: use action open, or another name")
        # The title goes into JSON and JS strings: no quotes, backslashes or line breaks.
        title = "".join(c for c in title if c not in '"\\' and c.isprintable()).strip()
        snake = name.replace("-", "_")

        def fill(text: str) -> str:
            text = text.replace("tpl-ext", name).replace("tpl_ext", snake)
            return text.replace("Tpl Title", title or name)

        source = self._studio / "templates" / template
        for path in sorted(p for p in source.rglob("*") if p.is_file()):
            if "__pycache__" in path.parts:
                continue
            target = folder / fill(path.relative_to(source).as_posix())
            target.parent.mkdir(parents=True, exist_ok=True)
            content = fill(_HEADER.sub("", path.read_text(encoding="utf-8")))
            target.write_text(content, encoding="utf-8", newline="\n")
        return self._describe(folder)

    def _open(self, folder: Path, name: str) -> str:
        installed = self._installed / name
        if not installed.is_dir():
            raise DraftError(f"no installed user extension {name!r}")
        if folder.exists():
            return self._describe(folder) + "\n(An existing draft was kept.)"
        shutil.copytree(installed, folder, ignore=_IGNORE)
        return self._describe(folder)

    def _describe(self, folder: Path) -> str:
        references = self._studio / "skills" / "create-extension" / "references"
        return json.dumps({
            "draft_folder": str(folder),
            "files": sorted(
                p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()
            ),
            "guide": str(references / "development-guide.zh-CN.md"),
            "api_reference": str(references / "api-reference.md"),
        }, ensure_ascii=False)


def _folders(root: Path) -> list[str]:
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))


def _sources(folder: Path) -> list[dict[str, Any]]:
    """Every file of the draft, with its text, for the user to read before installing."""
    out: list[dict[str, Any]] = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        size = path.stat().st_size
        text = None
        if size <= _MAX_SHOWN:
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                text = None
        out.append({"path": path.relative_to(folder).as_posix(), "size": size, "text": text})
    return out


def _secrets(folder: Path) -> list[str]:
    out = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.stat().st_size > _MAX_SHOWN:
            continue
        if _SECRET.search(path.read_text(encoding="utf-8", errors="ignore")):
            rel = path.relative_to(folder).as_posix()
            out.append(f"{rel}: looks like it contains a password or key")
    return out


def _compile(folder: Path) -> None:
    """Python syntax errors, found without importing anything."""
    for path in sorted(folder.rglob("*.py")):
        rel = path.relative_to(folder).as_posix()
        try:
            compile(path.read_text(encoding="utf-8"), rel, "exec")
        except (SyntaxError, ValueError, UnicodeDecodeError) as exc:
            raise DraftError(f"{rel}: {exc}") from None
