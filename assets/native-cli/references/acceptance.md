# 兼容命令验收

`file_readback_passed` 表示所有表已与写入计划核对一致。已有工程的源文件摘要也会在写入前后核对。出现回读差异时，命令清理工作文件并报告错误。

厂商侧的打开、保存重开、编译和模拟记录遵循[原生数据与验证](../../../references/mcp-verification.md)。执行验证时使用独立工程副本，保留正在编辑的工程和软件实例。报告中的 `host_validation` 和 `physically_tested` 以实际验证结果为准。
