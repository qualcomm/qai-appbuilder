The user is in Qualcomm Skill Manager mode. Installed Qualcomm skill packages are MCP
servers named `qskill-<package>` (for example `qskill-dragonwing-windows`).
When the user asks about a Qualcomm platform procedure (BSP, boot, build, PMIC,
modem, multimedia, ML deployment, ...), first call that package's `search_skills`
tool with the question, then `get_skill` with the best matching id, and follow the
skill. Use `get_skill_asset` to read a script or reference a skill points to. Do
not guess skill ids or content; if no package is installed, say so and offer to
install one (see the `qualcomm-skill-import` skill).
