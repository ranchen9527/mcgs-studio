# -*- coding: utf-8 -*-
"""用默认参数模板新建构件（组合框/实时曲线/历史曲线/存盘浏览/配方/输入框/报警条）。

原理：模板 = 构件展示工程（336）里原厂生成的真实 payload → 克隆 → 改名 + 定位 → 追加到目标窗口。
     不猜字节、不自造参数；写入文件仍走 manifest + apply 事务（不直接改数据库）。

用法：
  python add_control_from_template.py --mcp 工程.mcp --export 导出目录 --window 窗口0 \
      --kind 组合框 --name 组合框_0 --rect 40,60,200,120 --out 工作目录
  然后：
  pwsh <offline-skill>/run.ps1 apply -Project 工程.mcp -Manifest <out>/manifest.json -Out 新.mcp -Commit
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import path_resolve as PR  # noqa: E402

TEMPLATE_DIR = HERE.parent / "assets" / "defaults" / "templates336"


def _native():
    sk = PR.find_offline_skill()
    sys.path.insert(0, str(sk / "scripts" / "native"))
    sys.path.insert(0, str(sk / "scripts"))
    return {
        "mwa": importlib.import_module("mcs_window_archive"),
        "zip": importlib.import_module("mcgs_native_zip"),
        "style": importlib.import_module("原生界面样式"),
        "nt": importlib.import_module("native_tool"),
    }


def load_template(kind: str) -> tuple[bytes, dict]:
    meta = json.loads((TEMPLATE_DIR / "templates.json").read_text(encoding="utf-8"))
    tpl = meta.get("templates") or {}
    info = tpl.get(kind)
    if not info:
        raise ValueError("没有该构件模板：%s（可用：%s）" % (kind, "、".join(tpl.keys())))
    return (TEMPLATE_DIR / (kind + ".bin")).read_bytes(), info


def run_inspect(mcp: Path, out: Path) -> Path:
    import subprocess
    sk = PR.find_offline_skill()
    subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-File", str(sk / "run.ps1"), "inspect",
                    "-Project", str(mcp), "-Out", str(out)],
                   capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if not (out / "index.json").exists():
        raise RuntimeError("inspect 失败")
    return out


def build(mcp: Path, export: Path, window: str, kind: str, name: str,
          rect_xywh, out: Path, force_rebase=False) -> dict:
    M = _native()
    template, info = load_template(kind)
    tid = int(info["type_id"], 16)

    cur_sha = hashlib.sha256(mcp.read_bytes()).hexdigest()
    idx = json.loads((export / "index.json").read_text(encoding="utf-8-sig"))
    rebased = False
    if force_rebase or idx.get("sha256") != cur_sha:
        export = run_inspect(mcp, out / "exp_rebase")
        idx = json.loads((export / "index.json").read_text(encoding="utf-8-sig"))
        rebased = True

    row = next((r for r in idx["rows"]
                if r.get("table") == "WndUser" and r.get("strName") == window), None)
    if not row:
        raise ValueError("窗口不存在：%s（现有：%s）" % (
            window, "、".join(str(r.get("strName")) for r in idx["rows"] if r.get("table") == "WndUser")))
    key = str(row["row_key"])

    raw = (export / row["lbObjects"]["file"]).read_bytes()
    if raw.startswith(getattr(M["zip"], "MARKER", b"")):
        raw = M["zip"].unpack(raw)
    w = M["mwa"].WindowArchive.parse(raw)
    if w.to_bytes() != raw:
        raise ValueError("窗口原始往返不一致，停止")

    if any(M["style"].CommonEnvelope.parse(c).name.value == name for c in w.controls):
        raise ValueError("控件名已存在：%s" % name)

    # 用空白记录承载模板 payload，再改名字与坐标
    # length_prefix 必须与实际 payload 长度匹配（写回时 to_bytes 还会复核）
    try:
        prefix = M["mwa"].write_count(len(template))
    except AttributeError:
        prefix = len(template).to_bytes(4, "little")
    rec = M["mwa"].ControlRecord(tid, template, prefix, 0)
    env = M["style"].CommonEnvelope.parse(rec)
    from label_create import rename_control
    env = rename_control(env, name)
    x, y, wd, ht = rect_xywh
    env.set_rect((x, y, x + wd, y + ht))          # native rect 是 (l,t,r,b)
    new_rec = env.to_record()

    # 校验：新记录可复解析且单位不变
    env2 = M["style"].CommonEnvelope.parse(new_rec)
    if env2.name.value != name:
        raise ValueError("改名未生效")

    w.controls.append(new_rec)
    after = w.to_bytes()
    if M["mwa"].WindowArchive.parse(after).to_bytes() != after:
        raise ValueError("新增后窗口往返不一致")

    nt = M["nt"]
    blob_name = "window-%s.bin" % key
    wrapped = nt.wrapped_like(raw, after) if hasattr(nt, "wrapped_like") else after
    (out / blob_name).write_bytes(wrapped)
    fp_doc = json.loads((export / "fingerprints.json").read_text(encoding="utf-8-sig"))
    fp = fp_doc["fingerprints"]["WndUser"][key]["lbObjects"]   # native 要求用导出指纹（独立文件）
    op = {"action": "update", "table": "WndUser", "key_column": "iID", "key": int(key),
          "before": {"lbObjects": fp},
          "values": {"lbObjects": {"blob": blob_name,
                                   "sha256": hashlib.sha256(wrapped).hexdigest()}}}
    if len(wrapped) == len(raw):
        (out / ("before-" + blob_name)).write_bytes(raw)
        op["before_blob"] = "before-" + blob_name
    manifest = {"format": "mcgs-native-bounded-update-v1",
                "input_sha256": idx["sha256"], "operations": [op]}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "kind": kind, "type_id": info["type_id"],
            "template_bytes": len(template), "new_payload_bytes": len(new_rec.payload),
            "window": window, "window_key": key, "controls_after": len(w.controls),
            "rebased": rebased, "manifest": str(out / "manifest.json")}


def main() -> int:
    ap = argparse.ArgumentParser(description="按模板新建构件")
    ap.add_argument("--mcp", required=True)
    ap.add_argument("--export", required=True)
    ap.add_argument("--window", required=True)
    ap.add_argument("--kind", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--rect", required=True, help="x,y,w,h")
    ap.add_argument("--out", required=True)
    ap.add_argument("--rebase", action="store_true")
    a = ap.parse_args()
    rect = [int(v) for v in a.rect.split(",")]
    if len(rect) != 4:
        raise ValueError("--rect 需要 x,y,w,h")
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    r = build(Path(a.mcp).resolve(), Path(a.export).resolve(), a.window, a.kind,
              a.name, rect, out, a.rebase)
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
