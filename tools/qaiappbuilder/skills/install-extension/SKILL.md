---
name: install-extension
description: Install an app extension the user supplies (a local folder or .zip containing an extension.json), and list, enable, disable or remove extensions. Use the extension_manage tool (install = stage, then commit).
tags: extension, install, import, zip, folder, extension.json
use_for: Installing, adding or importing the user's own extension from a local folder or .zip file; upgrading an extension that is already installed; listing, enabling, disabling or uninstalling extensions
---

# Install and manage extensions

Use the **`extension_manage`** tool. Do NOT copy files, `mkdir`, `unzip` or edit the app's
extensions folder yourself — the tool validates the package, refuses unsafe archives and
installs the same way the Extensions page does.

An extension can run **backend Python code** and sometimes **JavaScript inside the app's page**,
and may add tools, skills and MCP servers. So installing is a two-step flow and the user decides.

## Steps

1. **Get the source** from the user (use the `question` tool if unclear): the full path of the
   extension **folder or `.zip`** (it must contain `extension.json`; one wrapping folder inside a
   zip is fine). Only install extensions the user trusts.
2. `extension_manage(action="stage", source="<path exactly as the user gave it>")` — no quotes or
   escape characters; spaces and non-ASCII are fine. Staging only copies and validates; **nothing
   runs**. It returns a summary and a `token`.
3. **Show the summary and ask** (use the `question` tool): name/version, whether it **runs backend
   code** or **frontend JavaScript**, its tools, skills, MCP servers, required Python packages,
   warnings. Never skip this step and never commit on your own initiative.
4. If the user agrees: `extension_manage(action="commit", token="<token>")`.
   If not: `extension_manage(action="discard", token="<token>")`.
5. Report the result (state, tools/skills/MCP servers). **New tools and skills are available from
   the NEXT turn**, not this one. Say so.

## Listing, enabling, disabling, removing

- `extension_manage(action="list")` — every extension, its state, and whether it is built-in or user-added.
- `action="enable"` / `"disable"` with `name="<extension>"` — works for built-in and user-added
  extensions alike; persisted. Disabling stops its tools and MCP servers.
- `action="remove"` with `name="<extension>"` — uninstalls. **Ask the user first** (use the
  `question` tool). Only user-added extensions can be removed; built-in ones are refused (offer
  to disable instead). Its data and settings are kept unless the user explicitly wants them gone,
  then pass `purge_data=true`.

## Upgrading

If stage says it **REPLACES** an installed copy, tell the user the old and new versions (its data
and settings are kept) and ask. Only if they agree, commit with `replace=true`. Never replace
without asking. Built-in extensions cannot be replaced.

## When something goes wrong

- **`no_manifest` / `invalid manifest`** — no valid `extension.json` at the top level. Tell the
  user; do not create or edit one unless they ask.
- **`not_a_folder` / `bad_archive` / `not_found_path`** — wrong path or not a zip. Ask for the right one.
- **`already_in_place`** — the folder is already inside the extensions directory; it needs a
  reload on the Extensions page, not an install.
- **`exists`** — see *Upgrading*.
- **`unsafe_archive` / `too_large`** — the zip has paths that escape its folder, links, or exceeds
  the limits (5000 files, 200 MB unpacked). Do not work around it; tell the user.
- **`builtin` / "ships with the app"** — built-in extensions cannot be replaced or removed; they can be disabled.
- **unknown extension** — the `name` is wrong; call `list` and use the exact name.
- **`unknown_token`** — the staged copy expired (1 hour) or was discarded. Stage again.
- **Load error after commit** — report the error text verbatim; the user can fix it and reload.
