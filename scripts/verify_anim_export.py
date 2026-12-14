# -*- coding: utf-8 -*-
"""verify_anim_export.py — 导出后读回核对：工程 JSON 的动画显示/动画按钮 vs 交付 MCP。

为什么要有这个工具（2026-11-27 验证记录）：
  「检查通过」只说明工程JSON字段合法，**不代表导出的 MCP 里真的有这些值**。历史上
  构件级白名单 NK 漏登记 → self_filter 静默剔除 → 导出的动画类构件丢了对齐、
  文字色、填充/边线，浏览器画布却按工程JSON渲染，两边不一致，检查阶段完全看不出来。
  所以每次导出后必须**从交付 MCP 反读**逐字段比对，而不是只看转换报告。

核对项（每个动画显示/动画按钮）：
  填充/边线开关 · 逐态文字色 · 逐态文本 · 水平/垂直对齐 · 字号(lfHeight) · 逐态图片
  2026-11-27 增补：纯文本动画显示（所有 states 都没图）必须**无图片**。MCGS 新建
  模板每态自带一张默认图，转换层若只下发「有图的态」，无图控件的默认图会原样保留，
  浏览器只有文字、MCP 却多一张图。必须显式下发 state_images=[None,...] 清空。

用法：
  python scripts/verify_anim_export.py --spec <工程.json> --mcp <交付.mcp> \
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
from 原生界面样式 import CommonEnvelope as CE, MultiState as MS

RUN_PS1 = SKILL / "run.ps1"


def col(v):
    return [(v >> 0) & 255, (v >> 8) & 255, (v >> 16) & 255]


def run_inspect(mcp: Path, out: Path):
    if out.exists():
        shutil.rmtree(out)
    p = subprocess.run(["pwsh", "-NoProfile", "-File", str(RUN_PS1), "inspect",
                        "-Project", str(mcp), "-Out", str(out)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise RuntimeError("inspect 失败: %s" % ((p.stderr or "")[-1000:] + (p.stdout or "")[-500:]))
    return out


def read_anim(export_dir: Path):
    """从 inspect 导出目录读回所有 0x5028/0x502a 控件的真实写入文件值。"""
    idx = json.loads((export_dir / "index.json").read_text(encoding="utf-8"))
    out = {}
    for r in idx["rows"]:
        if r.get("table") != "WndUser":
            continue
        wname = r.get("strName")
        raw = (export_dir / r["lbObjects"]["file"]).read_bytes()
        for rec in mwa.WindowArchive.parse(raw).controls:
            if rec.type_id not in (0x5028, 0x502A):
                continue
            env = CE.parse(rec)
            brush = struct.unpack_from("<H", env.prefix, env.brush_offset)[0]
            pen = struct.unpack_from("<H", env.prefix, env.pen_offset)[0]
            ms = MS.parse(rec)
            texts, colors, heights = [], [], []
            halign = valign = None
            for grp in ms.texts:
                if not grp:
                    texts.append(None); colors.append(None); heights.append(None)
                    continue
                ch = grp[0]
                texts.append(ch.caption.value if ch.caption else None)
                colors.append(col(struct.unpack_from("<I", ch.tail, 0)[0]))
                try:
                    heights.append(abs(struct.unpack_from("<i", ch.font, 9)[0]))
                except Exception:
                    heights.append(None)
                halign = struct.unpack_from("<H", ch.header, 0)[0]
                valign = struct.unpack_from("<H", ch.header, 2)[0]
            # 参考动画按钮窗口0控件10/13/11：垂直对齐也在每态文本header[2:4]。
            out[(wname, env.name.value)] = {
                "kind": "动画按钮" if rec.type_id == 0x5028 else "动画显示",
                "brush": brush, "pen": pen,
                "texts": texts, "colors": colors, "heights": heights,
                "halign": halign, "valign": valign, "fills": ms.fills,
                "images": [sum(1 for c in grp if c.picture) for grp in ms.images],
            }
    return out


def rgb_eq(a, b):
    if a is None or b is None:
        return a is None and b is None
    return list(a) == list(b) or list(a[::-1]) == list(b)


def compare(spec: dict, got: dict):
    fails, checked = [], 0
    for w in spec.get("windows", []):
        for c in w.get("controls", []):
            if c.get("kind") not in ("动画显示", "动画按钮"):
                continue
            checked += 1
            key = (w["name"], c["name"])
            g = got.get(key)
            if not g:
                fails.append("%s/%s 导出 MCP 里找不到控件" % key)
                continue
            tag = "%s/%s" % key
            # 动画类无边线配置；填充读逐态样式与开关，不能读公共brush/pen标签。
            st = c.get("states") or []
            for i, s in enumerate(st):
                fill=s.get("fill",c.get("fill"));actual=g["fills"][i]
                mode=actual[0]&0xffff;enabled=actual[0]>>16
                if mode!=2 or enabled!=int(fill is not None):
                    fails.append("%s 态%d 填充样式/开关错误: %r" % (tag,i,actual))
                elif fill is not None and col(actual[1])!=fill:
                    fails.append("%s 态%d 填充颜色错误: %r" % (tag,i,actual))
                wc = s.get("color") if isinstance(s, dict) else None
                if wc is None:
                    wc = c.get("color")
                if wc is not None and i < len(g["colors"]) and not rgb_eq(wc, g["colors"][i]):
                    fails.append("%s 态%d 文字色: 工程JSON %s，实际 %s" % (
                        tag, i, wc, g["colors"][i]))
                wt = s.get("text") if isinstance(s, dict) else None
                if wt is not None and i < len(g["texts"]) and g["texts"][i] != wt:
                    fails.append("%s 态%d 文本: 工程JSON %r，实际 %r" % (
                        tag, i, wt, g["texts"][i]))
            if c.get("align") is not None and g["halign"] != int(c["align"]):
                fails.append("%s 水平对齐: 工程JSON %s，实际 %s" % (tag, c["align"], g["halign"]))
            if c.get("valign") is not None and g["valign"] != int(c["valign"]):
                fails.append("%s 垂直对齐: 工程JSON %s，实际 %s" % (tag, c["valign"], g["valign"]))
            if c.get("fontSize") is not None and g["heights"] and g["heights"][0]:
                want_h = max(7, min(128, round(abs(int(c["fontSize"])) * 4 / 3)))
                if g["heights"][0] != want_h:
                    fails.append("%s 字号: 工程JSON %spt → lfHeight %d，实际 %d" % (
                        tag, c["fontSize"], want_h, g["heights"][0]))
            # 2026-11-27：纯文本动画显示（所有 states 都没图）必须把 MCGS 新建模板
            # 自带的默认图片清空，否则浏览器只有文字、MCP 却仍显示一张图。
            want_imgs = [bool(s.get("image")) if isinstance(s, dict) else False for s in st]
            if not any(want_imgs) and any(g["images"]):
                fails.append("%s 纯文本动画显示仍带默认图片（MCP 每态图片数 %s）" % (
                    tag, g["images"]))
            if any(want_imgs) and not any(g["images"]):
                fails.append("%s 逐态图片丢失（工程JSON有 image，MCP 每态图片数 %s）" % (
                    tag, g["images"]))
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
    out = Path(args.out).resolve() if args.out else mcp.parent / ("_verify_%s" % mcp.stem)
    exp = run_inspect(mcp, out)
    got = read_anim(exp)
    checked, fails = compare(spec, got)
    report = {"mcp": str(mcp), "spec": str(args.spec),
              "anim_controls_in_mcp": len(got), "checked": checked,
              "diffs": fails, "ok": not fails}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
