# Qualcomm Skill Manager

随应用发布的内置扩展。把高通外部技能包（含 README 和 MCP wheel 的 ZIP）安装为 MCP 服务，
并在面板里查看已安装的技能包。

## 使用

1. 在 **Extension ▾** 菜单里选 **高通 Skill 管理**。
2. **快速上手**：按文档编号（DCN）查找技能包的下载说明。
3. **技能包**：填入 ZIP 的完整路径，点“在对话中安装”。安装由助手按
   `qualcomm-skill-import` 技能、用 `mcp_manage` 工具完成，运行前会向你确认。
4. 面板列出所有名字以 `qskill-` 开头的 MCP 服务，可以启停和删除。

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
