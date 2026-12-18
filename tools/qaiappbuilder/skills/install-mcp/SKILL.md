---
name: install-mcp
description: Install, register, test and manage MCP (Model Context Protocol) servers - a local Python .whl, or a prebuilt program (an .exe, or a .zip / .tar archive that contains one). Use the mcp_manage tool.
tags: mcp, install, wheel, whl, exe, zip, tar, server, model context protocol
use_for: Installing an MCP server from a local .whl file or from a downloaded .exe / .zip / .tar package, adding or removing an MCP server, enabling or disabling an MCP server, checking why an MCP server is not connected, turning the MCP master switch on
---

# Install / manage an MCP server

Use the **`mcp_manage`** tool for everything here. Do NOT hand-edit `mcp_servers.json`,
do NOT `pip install` into the host environment yourself, and do NOT call the
`/api/chat/mcp/...` HTTP endpoints with `exec` / `web_fetch` — `mcp_manage` does all of
that correctly (own venv, entry-point lookup, registration, connection test).

## Installing a local `.whl` as an MCP server

1. **Confirm with the user** (use the `question` tool) before installing anything:
   - the full path of the `.whl` file, and
   - the server name to register it under (suggest one derived from the package name,
     letters / digits / `_` `.` `-` only, e.g. `quts_skill_validator`).
   Installing a package runs third-party code on the user's machine — never skip this.
2. **Find the documented launch command.** Look for a README next to the `.whl`
   (`read` the folder / `README*.md`) and note the `command` + `args` of its MCP config
   example. Many stdio servers only work when started with a flag — typically
   **`--stdio`** — and registering without it is the most common reason a freshly
   installed server "does not connect". If the README simply is not there, try `--stdio`
   first. If reading it is **blocked** (`[FileGuard]`), follow the "blocked" rule in
   *When something goes wrong* below — stop and ask the user to authorize the folder.
3. `mcp_manage(action="status")` — see whether the MCP master switch is ON and whether a
   server with that name already exists (re-installing the same name upgrades it).
4. `mcp_manage(action="install_wheel", name="<server name>", wheel_path="<absolute path to .whl>", args=["--stdio"])`
   - Use the `args` you found in the README (not always `--stdio`); environment variables
     the server needs go in `env={...}`.
   - **Environments:** by default every server you install goes into ONE shared Python
     environment (`shared`), so servers that depend on each other — for example a validator
     that imports the catalog package that owns the ids it is given — just work, and common
     dependencies are stored once. The result tells you which environment was used and which
     other packages it already holds. The versions already installed there are kept fixed, so
     one install cannot silently break another server.
   - **If installing fails because this server needs different versions** of packages the
     shared environment already holds, do NOT force it: install it again into its own
     environment with `environment="<some-new-name>"` and tell the user why.
   - **Companion packages:** when the README or an error says this server needs another
     package "in the same Python environment", install that package's `.whl` as its own
     server with `install_wheel` (it lands in the same shared environment). Do not use
     `PYTHONPATH` tricks, and do not copy that package's contents by hand.
   - **Large results:** results over the model's normal per-result budget (30K characters
     for qwen/deepseek/glm, 50K for claude/gpt) are cut head+tail and the full text is saved to
     a file named in the footer (`[full_output_saved] path=...` -> `read` it). For a server whose
     tools return whole documents, pass `max_result_chars=<n>` (10000-2000000) so they arrive
     intact; leave it unset otherwise.
   - **Timeout:** the server is registered with `timeout_s=600` (the maximum): each request may
     stay silent that long, so long-running tools are fine. Connecting / listing tools is always
     cut off at 120s, so a server that starts but does not speak MCP (e.g. missing `--stdio`)
     fails within about two minutes, not ten. Only pass `timeout_s` yourself if the README says
     otherwise.
   - A wheel can ship several console scripts (a server, a REST API, a CLI, ...). The tool
     picks the obvious MCP server itself; if it answers that the choice is ambiguous, ask
     the user which one, then repeat with `entry="<script>"`.
5. **If the result says the master switch is OFF**, the server was saved but not started.
   Explain that MCP is disabled by default for safety, then **ask the user** (`question`)
   whether to turn it on. Only if they agree: `mcp_manage(action="set_global_enabled", enabled=true)`.
   Never turn it on without asking.
6. `mcp_manage(action="test", name="<server name>")` — confirm it connected and list its tools.
7. Tell the user the result. **A newly connected server's tools become callable from the
   NEXT turn**, not this one — say so, and use them in the following message.

## Installing a prebuilt program (`.exe`, or a `.zip` / `.tar` that contains one)

Many MCP servers ship as a program, not a wheel. It follows the wheel flow: **confirm once up
front, then do the rest without asking again.**

1. **Confirm with the user** (use the `question` tool), in ONE question:
   - the path of the `.exe` / archive, and
   - the server name to register it under (suggest one from the package's product name, e.g.
     `qualcomm-skills-mcp-sm8975`; letters / digits / `_` `.` `-` only).
   Installing a program runs third-party code on the user's machine — never skip this. After this
   answer, do **not** ask again about where to unpack, which architecture, the launch arguments,
   the data files, whether to run the program's own setup, or "shall I continue": decide those
   from the files and tell the user what you chose. Ask again only when the master switch is OFF
   (step 7), the package holds several different products and nothing says which one, a path is
   blocked (`[FileGuard]`), or an error you cannot fix yourself.
2. **Unpack it where it can stay**, e.g. `<working directory>/mcp/<name>` — not a temp folder.
   `mcp_manage(action="inspect_package", path=..., dest="<working directory>/mcp/<name>")` does the
   unpacking of every nested layer for you, always into a NEW folder (nothing that exists is
   overwritten; it prints where), and lists what is inside; prefer it to unpacking by hand. Give a
   short `dest` like that one: these packages nest deep folders, and some programs fail to start from a
   path near Windows' 260-character limit. Register the program from the folder it reports.
   The registration points at the program where it sits, and these packages keep data files (a
   database, `manifest.json`) next to it, so keep their layout unchanged. Archives are often
   nested (a zip inside a zip, or a `.tar`): keep unpacking until you can see the README /
   QUICKSTART and the programs. Use `exec` with what the machine has (`unzip`, `tar`, or
   PowerShell `Expand-Archive`).
3. **Pick the program for this machine.** `system_info` gives the CPU architecture; folders are
   usually named like `windows_x64` / `windows_arm64` / `linux_x64`.
4. **Find the launch command and make sure it can find its data.** Read the README / QUICKSTART
   for the stdio command, its arguments (commonly `serve` or `--stdio`) and any environment
   variable; `<program> --help` confirms a subcommand.
   **The README often describes the launch *after* the program's own setup has run** (the setup
   copies the data to a central folder and sets a variable such as `QUALCOMM_MCP_PATH`, so a
   bare `serve` finds it). You do not run that setup (step 5), so run `<program> serve --help`
   and point the server at the data files in the unpacked package with the option it lists (for
   example `--database <alias>=<absolute path to the .sqlite3>`; use the product name from
   `manifest.json` as the alias). Before registering, check it with the program's read-only
   `doctor` using the same option (`<program> doctor --database <alias>=<path>`): it must say
   the database is valid and how many skills were loaded.
5. **Do NOT run the program's own setup** — its `configure`, `install` or `harness add ...`
   subcommands, or anything like them. Those typically add the program to the user's `PATH`,
   create folders in the user profile and write into other clients' configs (Claude Code,
   Codex): nothing the user asked for, since this app registers the server itself. Read-only
   commands such as `--help`, `--version` and `doctor` are fine; skip `harness ...` entirely.
6. **Register it**: `mcp_manage(action="add", name="<name>", transport="stdio",
   command="<absolute path of the program>", args=["serve", "--database", "<alias>=<path>"],
   env={...})` (the `args` from step 4).
7. **If the result says the master switch is OFF**, the server was saved but not started: ask the
   user (`question`) whether to turn it on, and only if they agree
   `mcp_manage(action="set_global_enabled", enabled=true)`. Never turn it on without asking.
8. `mcp_manage(action="test", name="<name>")` must show it **connected, with its tools listed**
   (a server that cannot load its data exits at start, so "connected" also proves the data was
   found). If it says `NOT connected`, show the `error:` line, fix the `args` / data path with
   `add` under the same name and test again — do not report success until it connects.
   Then tell the user its tools become callable from the **NEXT** turn.

## A `.zip` / `.tar` that holds a `.whl` plus skill documents (a "skill bundle")

Some vendor packages are a bundle: a `.whl` (the MCP server), a folder of `SKILL.md` documents, PDFs and a
README, often inside a zip that is inside another zip. **Finding `SKILL.md` files does not mean "this is
only a skill package".** If the bundle contains a `.whl`, it contains an MCP server, and the request to
install the MCP is answered by the wheel flow above:

1. **Start with `mcp_manage(action="inspect_package", path="<the .zip / .tar>", dest="<working
   directory>/mcp/<name>")`** (`dest` is optional; without it a new folder under the app's data folder
   is used, which gives long paths). It unpacks every layer (nested archives too) and lists the `.whl` files (with their
   console scripts), `.exe` programs, `manifest.json`, README / QUICKSTART files, databases and
   `SKILL.md` documents, with absolute paths, plus a verdict. It installs nothing. Decide what kind of
   package it is from that list, **not** from the first `SKILL.md` you happen to see. (Without the
   tool, unpack by hand and search the whole tree for `*.whl`, `*.exe`, `manifest.json`.)
2. Found a `.whl` -> `mcp_manage(action="install_wheel", ...)` with the `args` the README gives (usually
   `--stdio`), then `test`. Ask the one confirmation question from the wheel flow, not a second one.
3. The `SKILL.md` documents are *not* installed by `mcp_manage`. If the server exposes them (its tools list
   or fetch skills) nothing more is needed. Only if the user also asked to import those documents as
   skills, use the `install-skill` skill for that part, and say so.
4. Found neither a `.whl` nor a program -> then it really has no MCP server: tell the user that, and offer
   the skill import. Do not stop at "this is a skill package" before the search in step 1 is done.

**Do not install helper packages just to read the documentation.** No `pip install` / `uv pip install`
(for example PDF readers) into the app's Python or any shared environment. Read Markdown / text with
`read`; for a PDF that you cannot open, say so and rely on the README and the `SKILL.md` files instead of
installing tools.

## Other actions

| Goal | Call |
|---|---|
| See everything | `mcp_manage(action="status")` |
| Register a server by hand | `mcp_manage(action="add", name=..., transport="stdio", command=..., args=[...])` (or `transport="http"/"sse"` with `url=...`) |
| Reconnect / diagnose | `mcp_manage(action="test", name=...)` |
| Turn one server off / on | `mcp_manage(action="disable"/"enable", name=...)` |
| Look inside a downloaded `.zip` / `.tar` first | `mcp_manage(action="inspect_package", path=...)` (unpacks into a new folder, overwrites nothing) |
| Uninstall | `mcp_manage(action="remove", name=...)` (a server installed from a wheel also has its own wheel taken out of the shared environment - never its dependencies, and not when another installed package still requires it; the reply says what was kept and why) |

## When something goes wrong

- **`[FileGuard]` / "blocked" / permission message while reading the `.whl`** — the file is
  outside the folders the app may access. **Stop.** Tell the user which path was blocked and
  ask them to authorize it in *Security → Allow Lists*, then retry. Do not copy the file
  elsewhere or use another tool to get around the block.
- **`install_wheel FAILED at step 'install_wheel'`** — read the quoted pip/uv output. Typical
  causes: a dependency has no wheel for this platform (e.g. native code on ARM64), or no
  network access to the package index. Report the actual error; do not guess.
- **`install_wheel FAILED at step 'resolve_entry'`** — either the wheel ships several console
  scripts and it is unclear which starts the MCP server (the message lists them: ask the user,
  then retry with `entry="<script>"`), or the `entry` you gave does not exist. Nothing was
  installed or registered yet.
- **`ModuleNotFoundError` / "install … in the same Python environment"** (from a tool call or
  `test`) — the server imports a package that is not in its environment. If the result of
  `install_wheel` said the server kept an older per-server environment, install it again with
  `environment="shared"`; otherwise find that package's `.whl` and run `install_wheel` for it
  too (it joins the same shared environment). If a tool takes a skill /
  document reference, prefer the **reference the server documents** (an id or a path to the
  original file) over re-typing the document's text into a new file — re-typing is slow and
  silently alters the content.
- **Registered but `NOT connected`, with an `error:` line** — show the user that error. A
  handshake timeout usually means the program started but is not in MCP stdio mode (missing
  `--stdio`-style flag — re-run `install_wheel` with the right `args`), or it crashed on
  start (it may need an external program installed, which the README will mention);
  re-check with `action="test"`.
- **`tool call timed out after ...s` / `session was reset`** — the call ran longer than the
  server's `timeout_s`. The session was reset and the tool was **not** retried, because it may
  already have done part of its work. Tell the user, ask whether to check the result or run it
  again, and do not re-run it on your own.
- **Status shows `(disabled)`** — the per-server switch is off: `action="enable"`.
- **A registered program does not connect, or its search/list tools return nothing** — check
  the `args` against the README (a missing subcommand such as `serve` is the usual cause) and
  that its data files (database, `manifest.json`) are still next to it. A bare `serve` that
  prints `database ... not found` is looking for data the package's setup would have installed:
  pass the data path explicitly (see `serve --help`, e.g. `--database <alias>=<path>`). Fix with
  `add` using the same name; do not run the package's `configure`.
