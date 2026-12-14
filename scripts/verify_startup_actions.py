# -*- coding: utf-8 -*-
"""verify_startup_actions.py — 导出后核对启动窗口与标准按钮「打开窗口」动作。

2026-11-27：convert_create.py 原先只注释声称支持 project.startWindow，实际从未写入，
全档导出的工程启动窗口一直是骨架默认的"窗口0"；A99 导航栏四个标准按钮也没有动作。
本工具从交付 MCP 反读 WndControl/1 与 0x5027 动作数组，与工程JSON逐项对照。

用法：python scripts/verify_startup_actions.py --spec <工程.json> --mcp <交付.mcp> [--out <目录>]
"""
from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(HERE / "native"))

import mcs_window_archive as mwa
from mcs_button_control import ButtonArchive
from 原生界面样式 import CommonEnvelope as CE
import wndcontrol_startup as WS

RUN_PS1 = SKILL / "run.ps1"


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
    startup = None
    buttons = {}
    name2id = {}
    for row in idx["rows"]:
        if row.get("table") == "WndUser":
            if row.get("strName"):
                name2id[str(row["strName"])] = int(row["iID"])
        if row.get("table") == "WndControl" and int(row.get("iID") or -1) == 1:
            blob = (export_dir / row["lbObjects"]["file"]).read_bytes()
            startup = WS.parse(blob)
        if row.get("table") != "WndUser":
            continue
        wname = row.get("strName")
        raw = (export_dir / row["lbObjects"]["file"]).read_bytes()
        for rec in mwa.WindowArchive.parse(raw).controls:
            if rec.type_id != 0x5027:
                continue
            env = CE.parse(rec)
            q = ButtonArchive.parse(rec)
            acts = []
            texts, ids, modes = q.action_texts, q.action_ids, q.action_modes
            for i in range(len(texts.items)):
                name = texts.items[i].value
                mode = modes.items[i]
                if name and mode == 1:
                    acts.append({"action": "openWindow", "target": name,
                                 "wid": int(ids.items[i]), "slot": i})
            buttons[(wname, env.name.value)] = acts
    return startup, buttons, name2id


def compare(spec: dict, startup: dict, buttons: dict, mcp_name2id: dict):
    fails = []
    # MCGS 里的窗口 ID 是 WndUser.iID，与工程JSON windows[].wid 不一定相同
    # （骨架"窗口0"占 iID=1，新窗口顺序后移）；启动窗口/按钮动作存的都是 MCP iID。
    win2id = mcp_name2id
    want_start = (spec.get("project") or {}).get("startWindow")
    if want_start:
        if not startup:
            fails.append("MCP 里没有 WndControl/1 启动窗口项")
        else:
            if startup["name"] != want_start:
                fails.append("启动窗口: 工程JSON %s，MCP %s" % (want_start, startup["name"]))
            if startup["wid"] != win2id.get(want_start):
                fails.append("启动窗口 ID: 工程JSON %s，MCP %s" % (
                    win2id.get(want_start), startup["wid"]))
    checked = 0
    for w in spec.get("windows", []):
        for c in w.get("controls", []):
            if c.get("kind") != "标准按钮":
                continue
            acts = [a for a in (c.get("actions") or [])
                    if isinstance(a, dict) and a.get("action") in ("openWindow", "open_window")]
            if not acts:
                continue
            checked += 1
            key = (w["name"], c["name"])
            got = buttons.get(key)
            for a in acts:
                nm = a.get("target")
                eid = a.get("target_id") or win2id.get(nm)
                hit = bool(got) and any(x["target"] == nm and x["wid"] == eid for x in got)
                if not hit:
                    fails.append("%s/%s 打开窗口 %s(id=%s) 未写入文件，MCP 动作 %s" % (
                        key[0], key[1], nm, eid, got))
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
    out = Path(args.out).resolve() if args.out else mcp.parent / ("_verify_startup_%s" % mcp.stem)
    exp = run_inspect(mcp, out)
    startup, buttons, name2id = read_back(exp)
    checked, fails = compare(spec, startup, buttons, name2id)
    report = {"mcp": str(mcp), "spec": str(args.spec), "startup_in_mcp": startup,
              "buttons_with_open_window_checked": checked,
              "diffs": fails, "ok": not fails}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
