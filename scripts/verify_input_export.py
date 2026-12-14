# -*- coding: utf-8 -*-
"""verify_input_export.py — 导出后读回核对：工程 JSON 的输入框 vs 交付 MCP。

为什么要有这个工具（2026-11-27）：
  输入框的三个参数最容易「检查通过但导出不对」：
    1) 背景图：0x5025 的图片有两份镜像（metadata.properties.value 与 appearance），
       新建模板常是「门控=1 但描述符空壳」，转换层若跳过 image 就永远没图。
    2) 垂直对齐：native 同时收到 align(int)+valign(int) 时会做 h=v=al，
       把水平对齐值写进垂直字段（右对齐输入框 → 下对齐），必须合并成 align=[h,v]。
    3) 输入范围：工程JSON没填时必须写 MCGS 属性页默认 -10000000~10000000，
       否则骨架模板的 ±1e10 会残留。
  这些在字段级检查里看不出来，只能从交付 MCP 反读。

核对项：背景图(两镜像门控+容器) · 水平/垂直对齐 · 输入范围 · 两镜像逐字节一致

用法：
  python scripts/verify_input_export.py --spec <工程.json> --mcp <交付.mcp> \
         [--out <临时目录>] [--json <报告.json>]
  有差异 → 退出码 1；全部一致 → 0。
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
import mcs_input_text as MIT
from mcs_button_control import _picture
from 原生界面样式 import CommonEnvelope as CE

RUN_PS1 = SKILL / "run.ps1"
DEFAULT_MIN, DEFAULT_MAX = -10000000.0, 10000000.0


def run_inspect(mcp: Path, out: Path):
    if out.exists():
        shutil.rmtree(out)
    p = subprocess.run(["pwsh", "-NoProfile", "-File", str(RUN_PS1), "inspect",
                        "-Project", str(mcp), "-Out", str(out)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError("inspect 失败: %s" % ((p.stderr or "")[-1000:] + (p.stdout or "")[-500:]))
    return out


def gate(data):
    """输入框图片槽：(门控, 图片容器字节数)。门控=1 但无合法容器 → 空壳，返回 0。"""
    r = mwa.Reader(data, 0)
    r.take(20); r.cstring(); r.u32()
    enabled = r.u32()
    r.take(12); r.cstring(); r.u32()
    begin = r.pos
    if enabled not in (0, 1):
        return (enabled, -1)
    if enabled:
        probe = mwa.Reader(data, begin)
        try:
            _picture(probe)
        except Exception:
            return (1, 0)       # 门控开着但没有图片容器 = 空壳
        return (1, probe.pos - begin)
    return (0, 0)


def read_inputs(export_dir: Path):
    idx = json.loads((export_dir / "index.json").read_text(encoding="utf-8"))
    out = {}
    for row in idx["rows"]:
        if row.get("table") != "WndUser":
            continue
        wname = row.get("strName")
        raw = (export_dir / row["lbObjects"]["file"]).read_bytes()
        for rec in mwa.WindowArchive.parse(raw).controls:
            if rec.type_id != 0x5025:
                continue
            env = CE.parse(rec)
            q = MIT.InputRecord.parse(rec)
            md = MIT.InputMetadata.parse(q.common.metadata, q.appearance)
            out[(wname, env.name.value)] = {
                "binding":q.variable,"binding_id":q.variable_id,"binding_type":q.variable_type,
                "gate": gate(md.properties.value),
                "gate_mirror": gate(q.appearance),
                "mirrors_equal": md.properties.value == q.appearance,
                "valign_meta": struct.unpack_from("<I", md.properties.value, 0)[0],
                "valign_ap": struct.unpack_from("<I", q.appearance, 0)[0],
                "halign": q.properties[3],
                "min": struct.unpack("<f", q.min_raw)[0],
                "max": struct.unpack("<f", q.max_raw)[0],
            }
    return out


def compare(spec: dict, got: dict):
    fails, checked = [], 0
    for w in spec.get("windows", []):
        for c in w.get("controls", []):
            if c.get("kind") != "输入框":
                continue
            checked += 1
            key = (w["name"], c["name"])
            g = got.get(key)
            if not g:
                fails.append("%s/%s 导出 MCP 里找不到控件" % key)
                continue
            tag = "%s/%s" % key
            if g["binding"]!=c.get("inputVar",""):
                fails.append(tag+" 输入变量绑定不一致")
            want_img = bool(c.get("image"))
            has_img = g["gate"][0] == 1 and isinstance(g["gate"][1], int) and g["gate"][1] > 0
            if want_img != has_img:
                fails.append("%s 背景图: 工程JSON %r，MCP 门控 %s（镜像 %s）" % (
                    tag, c.get("image"), g["gate"], g["gate_mirror"]))
            if not g["mirrors_equal"]:
                fails.append("%s 两份外观镜像不一致（metadata.properties.value != appearance）" % tag)
            wv = c.get("valign", 1)
            if g["valign_meta"] != wv or g["valign_ap"] != wv:
                fails.append("%s 垂直对齐: 工程JSON %s，MCP meta=%s ap=%s" % (
                    tag, wv, g["valign_meta"], g["valign_ap"]))
            wa = c.get("align")
            if wa is not None and g["halign"] != int(wa):
                fails.append("%s 水平对齐: 工程JSON %s，MCP %s" % (tag, wa, g["halign"]))
            wmin = float(c.get("minValue", DEFAULT_MIN))
            wmax = float(c.get("maxValue", DEFAULT_MAX))
            if g["binding_type"]!=3 and (abs(g["min"] - wmin) > 1 or abs(g["max"] - wmax) > 1):
                fails.append("%s 输入范围: 工程JSON %s~%s，MCP %s~%s" % (
                    tag, wmin, wmax, g["min"], g["max"]))
    return checked, fails


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("用法：")[0])
    ap.add_argument("--spec", required=True, help="工程 JSON")
    ap.add_argument("--mcp", required=True, help="交付 MCP")
    ap.add_argument("--out", default="", help="inspect 临时目录（缺省用 MCP 同目录）")
    ap.add_argument("--json", default="", help="可选：报告写入该 JSON 文件")
    args = ap.parse_args()

    mcp = Path(args.mcp).resolve()
    spec = json.load(io.open(args.spec, encoding="utf-8-sig"))
    out = Path(args.out).resolve() if args.out else mcp.parent / ("_verify_input_%s" % mcp.stem)
    exp = run_inspect(mcp, out)
    got = read_inputs(exp)
    checked, fails = compare(spec, got)
    report = {"mcp": str(mcp), "spec": str(args.spec),
              "input_controls_in_mcp": len(got), "checked": checked,
              "diffs": fails, "ok": not fails}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
