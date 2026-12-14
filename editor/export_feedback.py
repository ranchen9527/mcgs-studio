"""Translate export failures into editor messages without exposing converter output."""
from pathlib import Path
import re
from subprocess import TimeoutExpired


def failure(stage, summary, action, *, issues=(), **flags):
    return {"ok": False, "error": summary, "failure": {
        "stage": stage, "message": summary, "action": action, "issues": list(issues),
    }, **flags}


def from_exception(stage, error):
    raw = str(error)
    if isinstance(error, TimeoutExpired):
        return failure(stage, "处理 MCP 超时。", "关闭占用工程的程序后重试。再次超时时请查看开发日志。")
    if (isinstance(error, PermissionError) or getattr(error, "winerror", None) in (5, 32, 33)
            or re.search(r"(?:\[WinError (?:5|32|33)\]|PermissionError:|sharing violation)", raw, re.I)):
        if stage == "publish":
            return failure(stage, "无法替换目标 MCP。",
                           "关闭占用目标 MCP 的程序或恢复目录写权限，然后在当前工程重新导出。")
        return failure(stage, "MCP 文件或输出文件夹无法读写。", "关闭 McgsPro 中打开的 MCP，确认文件夹可写后重试。")
    if isinstance(error, OSError) and getattr(error, "errno", None) == 28:
        return failure(stage, "磁盘空间不足。", "释放工程和临时目录所在磁盘的空间后重试。")
    if "变量表布局不受支持" in raw or re.search(r"(?:gbk|cp936).*codec|文本段解码失败", raw, re.I):
        return failure(stage, "无法读取 MCP 的实时数据库。", "在 McgsPro 中打开基础 MCP 并另存副本，再用副本重新核对。")
    if "Numeric range cannot be applied to a character input" in raw or "Invalid finite input range" in raw:
        return failure(stage, "输入框的数值范围无法写入。", "检查输入框绑定的变量类型，并核对数值上下限。")
    plugin = re.search(r"(?:^|ValueError: )([^\r\n]+?) 是未知外挂构件", raw, re.M)
    if plugin:
        return failure(stage, "这个工程含有无法重建的外挂构件。", "选择增量更新以保留原构件。", issues=[plugin[1]])
    last_line = raw.rstrip().split("\n")[-1].removeprefix("ValueError: ")
    messages = (
        ("请先处理 JSON 和 MCP 同时修改的项目：", "JSON 和 MCP 同时修改了同一项。",
         "重新核对差异，选择采用 JSON，或重新打开工程同步 MCP。"),
        ("同名变量类型不一致：", "同名变量的类型不一致。", "核对实时数据库中的变量类型后重试。"),
        ("增量反读不一致：", "回读值与预期改动不一致。", "核对下列改动后重试。"),
    )
    for prefix, summary, action in messages:
        if last_line.startswith(prefix):
            return failure("verify" if prefix.startswith("增量反读") else stage, summary, action,
                           issues=[last_line.removeprefix(prefix)])
    if "已变化" in raw or "差异已更新" in raw:
        return failure(stage, "工程或 MCP 已变化。", "重新打开导出预览，核对差异后再确认。")
    if "编辑器源码已更新" in raw:
        return failure(stage, "编辑器后端已有更新。", "保存并关闭工程，从工作入口重启编辑器后重试。")
    if isinstance(error, FileNotFoundError):
        return failure(stage, "导出需要的文件找不到。", "确认工程、基础 MCP 和素材仍在原位置。",
                       issues=[Path(error.filename).name] if error.filename else [])
    defaults = {
        "check": ("工程检查未完成。", "重新打开工程，检查可见的变量、构件和素材提示。"),
        "diff": ("无法核对 JSON 与基础 MCP。", "确认基础 MCP 能在 McgsPro 打开，且当前工程选中了正确的文件。"),
        "spec": ("无法准备本次改动。", "重新打开导出预览。重复失败时请查看开发日志。"),
        "write": ("无法生成 MCP。", "重新核对本次改动。重复失败时请查看开发日志。"),
        "verify": ("新 MCP 未通过回读核验。", "检查本次修改的构件或变量。重复失败时请查看开发日志。"),
        "publish": ("无法写入目标文件。", "关闭占用目标 MCP 的程序，确认输出目录可写后重试。"),
    }
    summary, action = defaults[stage]
    return failure(stage, summary, action)
