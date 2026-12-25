# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Shell snippets about the install directory on the remote host.

``install_dir`` is spliced in unquoted (so ``~`` expands); callers validate it.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "REINSTALL_MODES",
    "Installation",
    "health_command",
    "install_script",
    "parse_probe",
    "probe_command",
    "stop_command",
]

#: ``keep_data`` replaces the program only; ``clean`` deletes the whole directory.
REINSTALL_MODES = ("", "keep_data", "clean")

# PIDs of the app's server processes whose working directory is the installation.
_PIDS = r"""_D=$(cd {dir} && pwd -P)
qai_pids() {{
  [ -n "$_D" ] || return 0
  for p in /proc/[0-9]*; do
    if [ "$(readlink "$p/cwd" 2>/dev/null)" = "$_D" ] \
       && tr '\0' ' ' 2>/dev/null < "$p/cmdline" | grep -q 'apps\.\(cli\|api\){port}'; then
      echo "${{p#/proc/}}"
    fi
  done
}}
"""

_STOP = r"""_P=$(qai_pids)
if [ -n "$_P" ]; then
  echo "Stopping the running service ..."
  kill $_P 2>/dev/null || true
  for _i in $(seq 1 20); do [ -z "$(qai_pids)" ] && break; sleep 1; done
  _P=$(qai_pids)
  if [ -n "$_P" ]; then kill -9 $_P 2>/dev/null || true; sleep 1; fi
  if [ -n "$(qai_pids)" ]; then echo "The service could not be stopped."; exit 1; fi
fi
"""


def _pids(install_dir: str, port: int = 0) -> str:
    """``qai_pids``: of this installation, of one port only when ``port`` is given."""
    return _PIDS.format(dir=install_dir, port=f".*--port {port}\\b" if port else "")


def health_command(port: int) -> str:
    return (
        f"curl -sf http://localhost:{port}/api/system/health > /dev/null 2>&1 "
        "&& echo HEALTHY; true"
    )


# Every AppBuilder process on the host, whatever its directory and port: one
# ``PROC <pid> <port> <working directory>`` line each. The directory is empty for
# another user's process.
_ALL = r"""qai_all() {
  for p in /proc/[0-9]*; do
    _c=$(tr '\0' ' ' 2>/dev/null < "$p/cmdline")
    printf '%s\n' "$_c" | grep -Eq '^[^ ]*python[0-9.]* (.* )?-m apps\.(api|cli\.serve)( |$)' || continue
    _port=$(printf '%s\n' "$_c" | sed -n 's/.*--port[ =]\([0-9][0-9]*\).*/\1/p')
    echo "PROC ${p#/proc/} ${_port:-0} $(readlink "$p/cwd" 2>/dev/null)"
  done
}
"""


@dataclass(frozen=True, slots=True)
class Process:
    pid: int
    port: int  # 0: not on its command line
    directory: str  # "": not readable (another user's)


def find_command() -> str:
    return _ALL + "qai_all\n"


def parse_processes(out: str) -> list[Process]:
    found = []
    for line in out.splitlines():
        parts = line.strip().split(" ", 3)
        if len(parts) >= 3 and parts[0] == "PROC" and parts[1].isdigit() and parts[2].isdigit():
            found.append(Process(int(parts[1]), int(parts[2]), parts[3] if len(parts) > 3 else ""))
    return found


def sockets_command(port: int) -> str:
    """Every TCP socket whose local end is ``port``, whatever its state."""
    return f"ss -Htan 'sport = :{port}' 2>/dev/null; true"


def wait_port_command(port: int) -> str:
    """Wait for connections left over from a stopped service (TIME_WAIT lasts 60 s).

    The service's own start-up check refuses the port while any of them remain.
    """
    return (
        "for _i in $(seq 1 75); do "
        f"[ -z \"$(ss -Htan 'sport = :{port}' 2>/dev/null)\" ] && echo FREE && break; "
        "sleep 1; done"
    )


def stop_command(port: int) -> str:
    """Stop every AppBuilder on the host; prints DEAD, or what is left and STILL_ALIVE."""
    return (
        _ALL
        + "_P=$(qai_all | awk '{print $2}')\n"
        "if [ -n \"$_P\" ]; then\n"
        "  kill $_P 2>/dev/null\n"
        "  for _i in $(seq 1 10); do [ -z \"$(qai_all)\" ] && break; sleep 1; done\n"
        "  _P=$(qai_all | awk '{print $2}')\n"
        "  if [ -n \"$_P\" ]; then kill -9 $_P 2>/dev/null; sleep 1; fi\n"
        "fi\n"
        "_L=$(qai_all)\n"
        "if [ -n \"$_L\" ] "
        f"|| curl -sf http://localhost:{port}/api/system/health > /dev/null 2>&1; "
        "then echo \"$_L\"; echo STILL_ALIVE; else echo DEAD; fi\n"
    )


@dataclass(frozen=True, slots=True)
class Installation:
    state: str  # "EMPTY" | "INSTALLED" | "OCCUPIED"
    version: str = ""
    running: bool = False


def probe_command(install_dir: str) -> str:
    return (
        f"if [ -f {install_dir}/start.sh ]; then echo INSTALLED\n"
        f"sed -n 's/.*\"version\" *: *\"\\([^\"]*\\)\".*/version=\\1/p' "
        f"{install_dir}/build_info.json 2>/dev/null\n"
        + _pids(install_dir)
        + '[ -n "$(qai_pids)" ] && echo running=1\n'
        f"elif [ -e {install_dir} ] && [ -n \"$(ls -A {install_dir} 2>&1)\" ]; "
        "then echo OCCUPIED\n"
        "else echo EMPTY\n"
        "fi\ntrue\n"
    )


def parse_probe(output: str) -> Installation:
    lines = output.split()
    state = next((s for s in ("INSTALLED", "EMPTY") if s in lines), "OCCUPIED")
    version = next((w[8:] for w in lines if w.startswith("version=")), "")
    return Installation(state, version, "running=1" in lines)


def install_script(install_dir: str, archive: str, sha256: str, reinstall: str = "") -> str:
    """Verify and unpack ``archive`` next to ``install_dir``, then move it in place.

    A directory is only removed when ``reinstall`` asks for it and it is a
    release installation (not a source checkout), and only after the new
    package has been unpacked. ``keep_data`` deletes nothing: the old directory
    is renamed and everything the package does not ship is moved back.
    """
    head = (
        "set -e\n"
        f"trap 'rm -rf \"$_TMP\" {archive}' EXIT\n"
        # next to the target, so the final ``mv`` is a rename: an interrupted
        # install never leaves a half-filled directory that looks installed
        f"mkdir -p \"$(dirname {install_dir})\"\n"
        f"_TMP=$(mktemp -d \"$(dirname {install_dir})/.qai_ssh_toolkit_XXXXXX\")\n"
        f"echo '{sha256}  {archive}' | sha256sum -c -\n"
        f"tar -xzf {archive} -C \"$_TMP\" --strip-components=1\n"
        "test -f \"$_TMP/start.sh\"\n"
        'chmod 755 "$_TMP"\n'
    )
    if not reinstall:
        return (
            head
            + f"if [ -d {install_dir} ]; then rmdir {install_dir}; fi\n"
            + f"mv \"$_TMP\" {install_dir}\n"
            + "echo 'Extract complete.'\n"
        )
    guard = (
        f"if [ -L {install_dir} ] || [ -e {install_dir}/.git ] "
        f"|| [ ! -f {install_dir}/build_info.json ]; then\n"
        "  echo 'Not a release installation (link, source checkout or no build_info.json); "
        "nothing was removed.'; exit 1\n"
        "fi\n"
    )
    script = head + guard + _pids(install_dir) + _STOP
    if reinstall == "clean":
        return (
            script
            + f"rm -rf {install_dir}\n"
            + f"mv \"$_TMP\" {install_dir}\n"
            + "echo 'Previous installation removed. Extract complete.'\n"
        )
    return (
        script
        + f"_OLD={install_dir}.previous-$(date +%Y%m%d-%H%M%S)\n"
        + f"mv {install_dir} \"$_OLD\"\n"
        + f"mv \"$_TMP\" {install_dir}\n"
        + 'echo "Moving your data over from $_OLD ..."\n'
        + 'for _e in "$_OLD"/* "$_OLD"/.[!.]*; do\n'
        + '  [ -e "$_e" ] || [ -L "$_e" ] || continue\n'
        + "  _n=${_e##*/}\n"
        + f"  if [ \"$_n\" = memory ]; then rm -rf {install_dir}/memory; fi\n"
        + f"  if [ ! -e {install_dir}/\"$_n\" ]; then mv \"$_e\" {install_dir}/; "
        + 'echo "kept $_n"; fi\n'
        + "done\n"
        + 'echo "The previous program files are kept in $_OLD (delete it when no longer needed)."\n'
        + "echo 'Extract complete.'\n"
    )
