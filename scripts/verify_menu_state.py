# -*- coding: utf-8 -*-
"""Verify optional bitmask-based navigation in an exported project.
The source JSON identifies participating buttons and variable bindings.
"""
from __future__ import annotations

import argparse
import io
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(HERE / "native"))

import mcs_window_archive as mwa
from 原生界面样式 import CommonEnvelope as CE, MultiState, MultiButtonTail

RUN_PS1 = SKILL / "run.ps1"
CATEGORY = {"bool": 0, "bit": 1, "value": 2}
OPS = {"switch_segment": 0, "set_const": 1, "add": 2, "sub": 3,
       "inc": 4, "dec": 5, "cycle_add": 6, "cycle_sub": 7}


def run_inspect(mcp: Path, out: Path):
    if out.exists():
        shutil.rmtree(out)
    p = subprocess.run(["pwsh", "-NoProfile", "-File", str(RUN_PS1), "inspect",
                        "-Project", str(mcp), "-Out", str(out)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError("inspect 失败: %s" % ((p.stderr or "")[-1000:] + (p.stdout or "")[-500:]))
    return out


def read_back(export_dir: Path):
    idx = json.loads((export_dir / "index.json").read_text(encoding="utf-8"))
    out = {}
    for row in idx["rows"]:
        if row.get("table") != "WndUser":
            continue
        wname = row.get("strName")
        raw = (export_dir / row["lbObjects"]["file"]).read_bytes()
        for rec in mwa.WindowArchive.parse(raw).controls:
            if rec.type_id != 0x5028:
                continue
            env = CE.parse(rec)
            ms = MultiState.parse(rec)
            mt = MultiButtonTail.parse(ms.tail)
            rest = mt.rest
            out[(wname, env.name.value)] = {
                "display": mt.input_expression.value,
                "display_id": mt.input_words[0],
                "display_mode": mt.input_words[1],
                "display_bit": mt.input_words[3],
                "output": mt.output_expression.value,
                "output_id": mt.output_words[0],
                "output_category": mt.output_words[1],
                "same_variable": struct.unpack_from("<I", rest, 0)[0],
                "op": struct.unpack_from("<I", rest, 8)[0],
                "operand": struct.unpack_from("<f", rest, 12)[0],
            }
    return out


def compare(spec: dict, got: dict):
    fails, checked = [], 0
    for w in spec.get("windows", []):
        for c in w.get("controls", []):
            if c.get("kind") != "动画按钮" or c.get("binding") is None:
                continue
            checked += 1
            key = (w["name"], c["name"])
            g = got.get(key)
            if not g:
                fails.append("%s/%s 导出 MCP 里找不到动画按钮" % key)
                continue
            tag = "%s/%s" % key
            pairs = [
                ("显示变量", c.get("binding"), g["display"]),
                ("显示模式", 1 if str(c.get("display_mode")) in ("bit", "位", "位显示") else 0, g["display_mode"]),
                ("位号", c.get("display_bit"), g["display_bit"]),
                ("设置变量", c.get("output_binding"), g["output"]),
                ("操作类别", CATEGORY.get(str(c.get("output_category")), None), g["output_category"]),
                ("同变量开关", 1 if c.get("same_variable") else 0, g["same_variable"]),
                ("操作", OPS.get(str(c.get("op")), None), g["op"]),
            ]
            for label, want, have in pairs:
                if want is not None and want != have:
                    fails.append("%s %s: 工程JSON %s，MCP %s" % (tag, label, want, have))
            if c.get("operand") is not None and abs(float(c["operand"]) - g["operand"]) > 0.01:
                fails.append("%s 设置常量: 工程JSON %s，MCP %s" % (
                    tag, c["operand"], g["operand"]))
            if c.get("same_variable") and g["display_id"] != g["output_id"]:
                fails.append("%s 显示/设置变量 ID 不一致：%s vs %s" % (
                    tag, g["display_id"], g["output_id"]))
    return checked, fails


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("用法：")[0])
    ap.add_argument("--spec", required=True)
    ap.add_argument("--mcp", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--json", default="")
    args = ap.parse_args()
    mcp = Path(args.mcp).resolve()
    spec = json.load(io.open(args.spec, encoding="utf-8-sig"))
    out = Path(args.out).resolve() if args.out else mcp.parent / ("_verify_menu_%s" % mcp.stem)
    exp = run_inspect(mcp, out)
    got = read_back(exp)
    checked, fails = compare(spec, got)
    report = {"mcp": str(mcp), "spec": str(args.spec),
              "menu_buttons_checked": checked, "diffs": fails, "ok": not fails}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
