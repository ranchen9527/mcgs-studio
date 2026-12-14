# 运行环境

本目录是工程文件读写的底层适配层与通用模板，随 skill 一起分发，不单独注册为技能。

## 依赖

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows |
| 脚本宿主 | PowerShell 7 |
| 数据库组件 | 与进程位数一致的 ACE 16.0 或 12.0，含 ADOX |
| Python | 3.11 及以上，仅标准库 |

不需要 pip 安装任何包。不要用 32 位 PowerShell 5.1 配 Jet 宿主，位数不一致会直接连不上库。

新建工程与 `create` 命令均用 ADOX 建立 Access 工程库，再通过 ACE OLEDB 创建模板中的表、索引和初始行。分辨率在初始化前写入种子记录，底库写入完成后整表反读。

## 入口

- 主入口与安装说明见 [编辑器操作与交付](../../../references/editor-workflow.md)
- JSON 计划格式见 [editing.md](editing.md)
- 交付验收见 [acceptance.md](acceptance.md)

`run.cmd` 与 `setup.ps1` 是兼容入口，和主入口共用同一套连接层。可用环境变量 `MCGS_PYTHON`、`MCGS_PWSH` 指定本机已有的解释器路径。

## 能力边界

工程版本从数据库的 MCGSVER 读取，归档能力按实际结构核对。当前新建基础是 McgsPro 3.3.6.6354 SP1.3，变量使用 ObjData 12.0 的已验证布局。

`edit` 只有在整表回读与计划完全一致时才返回 `file_readback_passed`；`host_validation=pending` 表示原厂侧检查与本机验证还没做。
