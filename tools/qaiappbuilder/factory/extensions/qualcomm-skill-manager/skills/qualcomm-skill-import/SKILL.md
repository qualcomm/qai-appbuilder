---
name: qualcomm-skill-import
description: Use when the user wants to install or remove a Qualcomm external skill package (a ZIP with a README and an MCP server wheel, e.g. a Qraft Skill) with the mcp_manage tool.
---

# Import a Qualcomm skill package

Follow the `install-mcp` skill for how to use `mcp_manage`. On top of it:

1. `mcp_manage(action="inspect_package", path="<zip>")`. Deliveries nest ZIPs; this unpacks them all.
   Read the README it lists and take the wheel that embeds the MCP server.
2. Name the server `qskill-<package>` (the wheel's distribution name, lower case, e.g.
   `qskill-dragonwing-windows`). **The `qskill-` prefix is required**: the Skill packages panel
   only shows servers that have it. To upgrade, reuse the existing name.
3. `mcp_manage(action="install_wheel", name="qskill-...", wheel_path="...", args=[...])`, with the
   arguments the README gives (often `--stdio`).
4. `mcp_manage(action="test", name="qskill-...")`. These wheels may ship no console script and run
   as `python -m <module>.server`; if the test fails for that reason, register the same name with
   `action="add"`, the environment's Python as `command` and
   `args=["-m", "<module>.server", "--stdio"]`, then test again.

To remove a package: `mcp_manage(action="remove", name="qskill-...")`.
