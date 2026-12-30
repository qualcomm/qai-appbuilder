# Qualcomm Skill Manager

随应用发布的内置扩展。把高通外部技能包（含 README 和 MCP wheel 的 ZIP）安装为 MCP 服务，
并在面板里查看已安装的技能包。

## 使用

1. 在 **扩展 ▾** 菜单里选 **高通 Skill 管理**。
2. **快速上手**：技能文档清单，可按名称或文档编号（DCN）搜索，每条带下载链接。
3. **技能包**：填入 ZIP 的完整路径，点“在对话中安装”。安装由助手按
   `qualcomm-skill-import` 技能、用 `mcp_manage` 工具完成，运行前会向你确认。
4. 面板列出所有名字以 `qskill-` 开头的 MCP 服务，可以启停和删除。

## 维护技能文档清单

清单在 `frontend/skill-docs.json`，随应用版本发布。每条三个字段：`name`、`dcn`、`url`。
只显示 `https://` 开头的链接，`url` 留空则不显示“下载”。文档升版后链接里的版本号
（如 `REV_1.1`）会变，需要同步更新。

## 实现

- `skills/qualcomm-skill-import/SKILL.md`：安装流程与命名约定（`qskill-` 前缀）。
- `frontend/index.js`：两个浮层面板，只用两个宿主共有的前端接口和 `/api/chat/mcp/*`。
- `python/qai_ext_qualcomm_skill_manager/`：只注册 appbuilder 的两个模式按钮。

## ModelBuilder

MB 没有 `mcp_manage` 工具，所以面板上不提供安装，只能查看、启停和删除；
另外用一个输入框按钮打开面板。

## 从 1.x 升级

1.x 自己用 pip 安装的包（`<data>/extensions-data/qualcomm-skill-manager/`）不再被加载，
需要重新安装；旧目录可以手动删除。
