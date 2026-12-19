# Mcgs Studio

**面向昆仑通态 McgsPro 3.3.6 的 HMI 可视化组态工具。** 在 Windows 本地浏览器中编辑触摸屏画面，从零创建 MCP 工程，或在已有工程上重设计界面、优化交互。

Mcgs Studio 由 Ranchen 独立开发，是第三方工具，与昆仑通态官方无隶属关系。使用本工具无需原厂账号或授权码。新建工程模板适配 **McgsPro 3.3.6.6354 SP1.3**。

[V1.1.2 更新说明](CHANGELOG.md#v112) · [运行依赖](references/editor-workflow.md#运行依赖) · [支持范围](references/capabilities.md)

## 核心能力

| 能力 | 使用方式 |
| --- | --- |
| 可视化编辑 | 在画布上摆放构件，通过属性面板配置文本、图片、变量绑定、按钮动作和可见条件，实时预览布局。 |
| 界面重设计与 UI 优化 | 导入已有 MCP，调整配色、布局和导航，保留已有设备配置、变量和策略。 |
| 生成全新 MCP | 选择目标分辨率，制作窗口和构件，完整导出时直接生成对应尺寸的工程。 |
| 增量更新原生工程 | 将核对后的改动写入工程副本，回读验证后更新 MCP。具体范围见[构件能力清单](references/capabilities.md)。 |
| 多分辨率建库 | 支持 480×272、800×480、1024×600、1024×768、1920×1080。 |

## 工程保存与导出

编辑器将修改保存到 JSON。首次生成 MCP 时选择完整重建。已有工程需要保留通讯、策略或其他原生设置时，优先使用增量更新。导出前核对目标路径、删除清单和同名换型项。建议保留原工程备份。

打开时若提示 JSON 与 MCP 不一致，先检查差异方向。需要从 MCP 取回改动时，勾选对应内容再同步。其他待导出的 JSON 修改会继续保留。

## 快速开始

### 独立使用可视化编辑器

1. 下载 `mcgs-studio-v1.1.2.zip` 和 `SHA256SUMS.txt`，用 PowerShell 运行 `Get-FileHash .\mcgs-studio-v1.1.2.zip -Algorithm SHA256`，核对摘要后解压。
2. 在 Windows 上安装 Python 3.11+、PowerShell 7、Access ODBC 和位数匹配的 ACE OLEDB，运行 `python -m pip install pyodbc Pillow`。详见[运行依赖](references/editor-workflow.md#运行依赖)。
3. 进入 `mcgs-studio` 目录，双击 `editor/start_editor.bat` 或运行 `python editor/launch.py`，在浏览器打开 <http://127.0.0.1:8888/>。第二个工程可使用备用端口 8889。两个端口都占用时，请先在编辑器中保存并关闭一个工程。同一工程不能重复打开。
4. 新建工程或导入 MCP。编辑内容保存为 `mcgs-studio/v2` 工程 JSON。核对画面和绑定后，在编辑器中选择完整导出或增量更新。

### 作为 AI Skill 使用

将完整的 `mcgs-studio` 目录放入宿主支持的 Skill 目录，按上面的步骤安装运行依赖。告诉 AI 目标分辨率、画面需求，或提供待优化工程及需要保留的功能。按 [Skill 工作流程](SKILL.md)审阅预览、确认设计，再在编辑器中导出 MCP。

浏览器用于检查布局和属性。工程编译、模拟运行及真机验收请在 McgsPro 和相应设备上完成。

## 验证与反馈

在工具目录运行 `python -B scripts/check_repository.py` 检查发布清单，运行 `python -B scripts/check_full_creation_features.py` 验证输出格式与可见度。反馈问题时请附版本、复现步骤和脱敏最小示例。

[更新日志](CHANGELOG.md) · [维护说明](references/maintenance.md) · [资源说明](references/asset-provenance.md)

## 许可与归属

Copyright (c) 2026 Ranchen。项目代码、文档、工程模板、数据记录和构件默认图片均采用 [MIT 许可](LICENSE)。模板由作者自行创建的二进制 MCP 工程整理生成，默认图片从这些工程中提取。昆仑通态和 McgsPro 名称仅用于说明兼容范围。
