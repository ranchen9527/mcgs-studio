# Mcgs Studio

**面向昆仑通态 McgsPro 3.3.6 的 HMI 可视化组态工具。** 在 Windows 本地浏览器里编辑触摸屏画面，用画布完成窗口、构件、变量绑定、按钮动作与可见条件的配置，导出可直接在 McgsPro 中编译的 `.mcp` 工程。

适配目标 **McgsPro 3.3.6**，新建底库对应 **3.3.6.6354 SP1.3**。**第三方辅助工具，非昆仑通态官方产物。** 由 Ranchen 独立开发，自有代码与文档采用 [MIT 许可](LICENSE)。

## 核心能力

| 能力 | 说明 |
|---|---|
| **可视化编辑界面** | 浏览器内的画布式编辑器：拖放构件、实时预览、属性面板逐项配置，改完立即可见，不必记字段名 |
| **界面重设计与 UI 优化** | 导入既有 MCP，在保留设备配置、变量、策略与原生数据的前提下重做布局、样式与导航 |
| **生成全新 MCP** | 选择目标分辨率，从表结构一次创建底库，导出可直接编译的完整工程 |
| **原生工程增量更新** | 在工程副本上写入已核对的改动，回读验证后交付，保留原生字段与工程版本 |
| **多分辨率底库** | 480×272 / 800×480 / 1024×600 / 1024×768 / 1920×1080，按目标分辨率直接建库 |

## 怎么用

### 作为独立工具

1. 下载 Release 中的 `mcgs-studio-v1.1.1.zip` 与 `SHA256SUMS.txt`，先核对哈希再解压。
2. 安装 Python 3.11+、PowerShell 7、Access ODBC 与位数匹配的 ACE OLEDB，执行 `python -m pip install pyodbc Pillow`。
3. 双击 `editor/start_editor.bat`，或运行 `python editor/launch.py`，打开 <http://127.0.0.1:8888/>。
4. 新建工程或导入既有 `.mcp`，在画布上编辑，最后在浏览器内点击导出。

编辑器操作与排错见[编辑器操作与交付](references/editor-workflow.md#运行依赖)。

### 作为 AI Skill

把整个 `mcgs-studio` 目录放进宿主支持的 Skill 目录，即可在对话里驱动组态：说清设备与画面需求，AI 负责选型、绑定与写入，你在浏览器里复核。完整工作流见 [SKILL.md](SKILL.md)。

## 支持的构件与属性

覆盖标签、输入框、标准按钮、动画按钮、动画显示、位图、矩形、椭圆、圆角矩形、直线、组合框、百分比填充、实时曲线、历史曲线、存盘浏览、报警条、报警浏览、配方等。

属性、事件、可见度、安全属性与脚本绑定的支持范围见[构件能力清单](references/capabilities.md)；界面设计规则见[设计规则](references/ui-design.md)。

## 边界

- **新建、编辑与导出均在本工具内完成，无需安装 McgsPro。** 底库生成、增量写入与反读验证同样在本工具内完成。
- **编译、模拟运行与设备烧录需在 McgsPro 及实际设备中进行。** 开发阶段会用本机 McgsPro 打开导出的 MCP，核对显示与运行结果。
- 工程数据格式为 `mcgs-studio/v2` JSON，不提供旧版 JSON 迁移。

## 验证

```powershell
python -B scripts/check_repository.py              # 文件清单、文档链接、发布内容与脱敏
python -B scripts/check_full_creation_features.py  # 公开最小用例：新建、导出、反读
```

反馈请附版本号、复现步骤与脱敏的最小示例。见[更新日志](CHANGELOG.md)、[维护说明](references/maintenance.md)。

## 许可与归属

自有代码与文档采用 [MIT 许可](LICENSE)，Copyright (c) 2026 Ranchen。

昆仑通态、McgsPro 为各自权利人的产品名称，此处仅用于说明兼容范围。工程记录的组成与运行角色见[资源说明](references/asset-provenance.md)。
