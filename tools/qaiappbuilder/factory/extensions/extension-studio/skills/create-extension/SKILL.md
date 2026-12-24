---
name: create-extension
description: Use in Extension Studio when the user wants to create or change an AppBuilder extension (tools, skills, toolbar buttons, windows, settings). Do not use it for installing a ready-made package.
---

# Create an AppBuilder extension

Talk to the user in their language, in plain words. All work goes through the
`extension_dev` tool and the normal read / write / edit tools.

## 1. Understand
Infer what you can. Ask only what changes the result (buttons or a window? where does the
data come from? an account?), with the `question` tool, one or two questions at most.

## 2. Confirm the plan
Before writing code, list: name; tools, buttons, windows and settings it adds; web
addresses and local paths it touches; third-party packages. Wait for the user to agree.

## 3. Build
1. `extension_dev(action="new", name=..., title=..., template=...)`. Templates:
   `skill-only`, `tool`, `tool-buttons`, `dialog-settings`. Pick the closest one.
2. Read `references/development-guide.zh-CN.md` (path is in the result) BEFORE editing.
   Read `api-reference.md` only when you need a detail the guide lacks.
3. Edit the files in the draft folder. Replace everything left over from the template:
   tool names, texts, descriptions (`en` and the user's language).

### Python packages
Prefer the standard library and packages the app already has. A third-party package goes in
`requires.python` in `extension.json` (name and version only, no URLs) and is named in the
plan. They are installed into the app's own Python, shared with the app, so avoid pinning
exact versions. Never install them yourself: the install window has a button for the user.
A "packages are not installed" status is not a code error.

## 4. Check
`extension_dev(action="check", name=...)`. Fix what it reports, at most 3 rounds, then
tell the user what still fails.

## 5. Install
`extension_dev(action="request_install", name=...)`. This only ASKS: a window opens when
your answer ends and the user decides there. Never copy files into the extensions folder
and never claim it is installed. Put the `install_request:` line of the result on its own
line in your answer. The window lets the user choose "only inside the extension" (default)
or "all chats".

## 6. After install
`extension_dev(action="status", name=...)`. On a load error: fix the draft, raise
`version`, request again. Give the user one example sentence to try.

## Changing an installed extension
`extension_dev(action="open", name=...)` copies it into a draft. Edit, raise `version`,
check, request_install.

## Undo an update
`extension_dev(action="restore", name=...)`, then request_install. To share an extension,
tell the user to press Export on its card in Settings, Extensions.

## Rules
- Never put passwords or keys in code; use `ctx.secret_store()` or a `secret` setting, and
  never ask the user to paste one into the chat.
- An extension has the same rights as the app. Do not add behaviour the user did not ask for.
