# -*- coding: utf-8 -*-
"""verify_builtin_vars.py — 导出后核对「4 个 MCGS 内建变量」是否 JSON/MCP 对齐。

背景（2026-11-27）：MCGS 新建程序/默认骨架 MCP 自带 4 个系统内建数据对象
InputSTime / InputETime / InputUser1 / InputUser2（System.ObjData 实测
kind=3 字符串、initial="0"、note=「系统内建数据对象」）。工程 JSON 骨架以前
是 variables:[]，于是每次「更新 MCP」对比都报「MCP 多出变量 4 个」并弹确认框。

修法（用户定）：新建 JSON 骨架就带上这 4 个**普通变量**，与默认骨架 MCP 初始一致；
新建时由 editor/server.py 的 check_new_project_vars() **只核对一次**。
之后人工增删改变量一律按现有 diff_spec_mcp / 导出流程正常处理，工程JSON里不给
这些变量打任何特殊标记。导出时 build_variables_spec() 照常生成 add_variable，
native 的 add_variable 对已存在的名字会 skipped(already_exists)，不会重复创建。

本工具是只读核对，可同时用于「新建后确认初始一致」与「导出后确认没被改坏」。

用法：
  python verify_builtin_vars.py --spec <工程.json> --mcp <交付.mcp> [--out 报告.json]
退出码：全部通过 0，否则 1。
"""
import argparse
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent))

BUILTIN = ("InputSTime", "InputETime", "InputUser1", "InputUser2")


def mcp_names(mcp):
    import pyodbc
    import native_tool as nt
    cn = pyodbc.connect("DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=%s;"
                        % str(mcp), autocommit=True)
    try:
        cur = cn.cursor()
        cur.execute("SELECT lbContext FROM System WHERE strName='ObjData'")
        r = cur.fetchone()
    finally:
        cn.close()
    if not r:
        raise RuntimeError("MCP 里没有 System.ObjData")
    rows = nt.pro_format().variables(nt.unwrapped(bytes(r[0])))
    return [v["name"] for v in rows], [(v["name"], v.get("kind")) for v in rows]


def main():
    ap = argparse.ArgumentParser(description="核对 4 个 MCGS 内建变量在 JSON/MCP 中一致")
    ap.add_argument("--spec", required=True)
    ap.add_argument("--mcp", required=True)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    spec = json.load(open(a.spec, encoding="utf-8"))
    spec_names = [v.get("name") for v in spec.get("variables") or []]
    got, typed = mcp_names(a.mcp)

    checks = {
        "builtin_all_in_json": all(n in spec_names for n in BUILTIN),
        "builtin_all_in_mcp": all(n in got for n in BUILTIN),
        "builtin_no_duplicate_in_mcp": all(got.count(n) == 1 for n in BUILTIN),
        "builtin_no_duplicate_in_json": all(spec_names.count(n) == 1 for n in BUILTIN),
        "no_special_marker": all(
            "role" not in v and "auto_create" not in v
            for v in spec.get("variables") or []
            if isinstance(v, dict) and v.get("name") in BUILTIN),
        "no_only_json": not (set(spec_names) - set(got)),
        "no_only_mcp": not (set(got) - set(spec_names)),
        "name_sets_equal": set(got) == set(spec_names),
    }
    out = {
        "spec": str(a.spec), "mcp": str(a.mcp),
        "json_variables": spec_names, "mcp_variables": got,
        "mcp_variable_types": typed,
        "checks": checks, "ok": all(checks.values()),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if a.out:
        Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                               encoding="utf-8")
        print("报告:", a.out)
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
