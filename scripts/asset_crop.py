# -*- coding: utf-8 -*-
"""asset_crop.py — 按工程 JSON 产出素材 PNG（比例与控件 rect 一致，分辨率可高于 rect）。

为什么要"高一点"：现场人员后面很可能把控件改大，图做小了放大会糊；比例对了缩小则无损。
所以输出尺寸 = rect × scale，scale 默认 auto（设计图是几倍就裁几倍，无设计图时 2 倍）。

两种来源（按控件自动选择）：
1. 组件图：--src 目录里有同名独立素材 → 等比缩放居中（contain，透明补边，不拉伸）
2. 整图裁切：--mockups 目录里有该窗口整幅设计图（预览_<窗口名>.png）→ 按 rect×scale 裁出

规则：
- 控件的 image / states[].image 全部逐个产出；@sys: 系统图库跳过
- **长宽比必须等于 rect 长宽比**（这是防变形的唯一硬约束），像素尺寸不必相等
- 同名素材被比例不一致的控件共用 → 报冲突，要求拆名；比例一致则共用一张（按最大的裁）
- 输出一律 RGBA PNG

用法：
  python asset_crop.py --spec <项目名>.json [--src <组件图目录>] [--mockups <整图目录>]
                       [--out <输出目录>] [--scale auto|1|1.5|2] [--only-window A00_业务名]

输出：<out>/asset_crop_report.json + 控制台摘要
"""
import argparse
import json
import math
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

try:
    from PIL import Image
except ImportError:
    sys.exit("需要 Pillow：pip install pillow")

DEFAULT_SCALE = 2.0     # 没有设计图可用时，按 rect 的 2 倍出图（留人工改大的余量）


def die(msg, code=2):
    print("[错误] " + msg)
    sys.exit(code)


def load_spec(path):
    if not os.path.isfile(path):
        die("找不到工程JSON文件：%s" % path)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def images_of(c):
    """控件的全部素材名（主图 + 各状态图），保序去重，跳过系统图库。"""
    out = []

    def add(v):
        if isinstance(v, str):
            if v and not v.startswith("@"):
                out.append(v)
        elif isinstance(v, (list, tuple)):
            for x in v:
                add(x)

    add(c.get("image"))
    for st in c.get("states") or []:
        if isinstance(st, dict):
            add(st.get("image"))
    down = c.get("down")
    if isinstance(down, dict):
        add(down.get("image"))
    return list(dict.fromkeys(out))


def fit_contain(img, w, h):
    """等比缩放居中到 w×h，透明补边，不拉伸。"""
    iw, ih = img.size
    scale = min(w / iw, h / ih)
    nw, nh = max(1, round(iw * scale)), max(1, round(ih * scale))
    im = img.convert("RGBA").resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    canvas.paste(im, ((w - nw) // 2, (h - nh) // 2), im)
    return canvas


def main():
    ap = argparse.ArgumentParser(description="工程 JSON → 按 rect 产出素材 PNG")
    ap.add_argument("--spec", required=True, help="工程 JSON 路径")
    ap.add_argument("--src", help="组件图目录（有同名独立素材就优先生用）")
    ap.add_argument("--mockups", help="整幅设计图目录（预览_<窗口名>.png）")
    ap.add_argument("--out", default=None, help="输出目录（默认 <spec目录>/素材/ai）")
    ap.add_argument("--scale", default="auto",
                    help="输出倍率：auto=按设计图可用倍率（最高 2 倍）/ 数字如 1、1.5、2。"
                         "比例始终等于 rect，倍率只影响清晰度（大一点人工改大不糊）")
    ap.add_argument("--only-window", help="只处理指定窗口名")
    ap.add_argument("--dry-run", action="store_true", help="只报计划，不写文件")
    args = ap.parse_args()

    want = None
    if str(args.scale).lower() not in ("auto", "", "none"):
        try:
            want = max(0.5, float(args.scale))
        except ValueError:
            die("--scale 只能是 auto 或数字（如 1、1.5、2）")

    spec = load_spec(args.spec)
    root = os.path.dirname(os.path.abspath(args.spec))
    out_dir = os.path.abspath(args.out or os.path.join(root, "素材", "ai"))
    if not args.dry_run:
        os.makedirs(out_dir, exist_ok=True)

    # 先扫一遍同名素材被哪些尺寸引用：一个名字只能对应一个尺寸，否则必有一处变形
    size_map = {}
    for w in spec.get("windows") or []:
        for c in (w.get("controls") or []):
            if not isinstance(c, dict):
                continue
            r = c.get("rect")
            if not isinstance(r, (list, tuple)) or len(r) != 4:
                continue
            try:
                sz = (int(r[2]), int(r[3]))
            except (TypeError, ValueError):
                continue
            if sz[0] <= 0 or sz[1] <= 0:
                continue
            for img in images_of(c):
                size_map.setdefault(img, {}).setdefault(sz, []).append(
                    "%s/%s" % (w.get("name"), c.get("name")))

    # 同名素材被多个尺寸引用：比例一致可以共用（按最大的裁），比例不一致才必须拆名
    conflicts = {}
    for k, v in size_map.items():
        if len(v) < 2:
            continue
        ratios = [s[0] * 1.0 / s[1] for s in v if s[1] > 0]
        if ratios and max(ratios) / min(ratios) > 1.03:
            conflicts[k] = v

    report, n_ok, n_bad = [], 0, 0
    for img, sizes in sorted(conflicts.items()):
        desc = "；".join("%dx%d(比例%.2f) ← %s" % (k[0], k[1], k[0] * 1.0 / k[1], "、".join(v[:3]))
                         for k, v in sizes.items())
        print("[冲突] %s 被比例不一致的控件共用：%s" % (img, desc))
        print("       比例不同没法共用一张图，请拆成不同文件名（_图标 / _横幅）后再裁。")
        report.append({"asset": img, "status": "conflict",
                       "sizes": {"%dx%d" % k: v for k, v in sizes.items()}})
        n_bad += 1

    for w in spec.get("windows") or []:
        win = str(w.get("name") or "")
        if args.only_window and win != args.only_window:
            continue
        mock_path = None
        if args.mockups:
            for cand in (os.path.join(args.mockups, "预览_%s.png" % win),
                         os.path.join(args.mockups, "%s.png" % win)):
                if os.path.exists(cand):
                    mock_path = cand
                    break

        # 本窗输出倍率：设计图是几倍图就裁几倍；没有设计图时按 DEFAULT_SCALE
        scale = DEFAULT_SCALE
        if mock_path:
            try:
                ms = Image.open(mock_path).size
                ws = w.get("size") or (spec.get("project") or {}).get("resolution") or [0, 0]
                avail = min(ms[0] * 1.0 / int(ws[0]), ms[1] * 1.0 / int(ws[1])) if ws[0] and ws[1] else 1.0
                avail = max(1.0, math.floor(avail * 2) / 2.0)      # 0.5 步进，且不低于 1
            except (TypeError, ValueError, ZeroDivisionError):
                avail = 1.0
            scale = avail
            if want is not None and want > avail:
                print("[提示] 窗 %s 的设计图只有 %.1f 倍，请求 %.1f 倍会放大模糊 → 按 %.1f 倍裁"
                      % (win, avail, want, avail))
            elif want is not None:
                scale = want
        elif want is not None:
            scale = want
        if abs(scale - round(scale)) < 1e-6:
            scale = float(int(round(scale)))

        for c in (w.get("controls") or []):
            if not isinstance(c, dict):
                continue
            names = images_of(c)
            if not names:
                continue
            r = c.get("rect")
            if not isinstance(r, (list, tuple)) or len(r) != 4:
                report.append({"window": win, "control": c.get("name"), "asset": names,
                               "status": "error", "msg": "rect 缺失或格式非法"})
                n_bad += 1
                continue
            try:
                x, y, rw, rh = [int(v) for v in r]
            except (TypeError, ValueError):
                report.append({"window": win, "control": c.get("name"), "asset": names,
                               "status": "error", "msg": "rect 非整数"})
                n_bad += 1
                continue
            if rw <= 0 or rh <= 0:
                report.append({"window": win, "control": c.get("name"), "asset": names,
                               "status": "skip", "msg": "rect 宽或高为 0（直线等），不产素材"})
                continue

            tw, th = max(1, int(round(rw * scale))), max(1, int(round(rh * scale)))
            for asset in names:
                out_path = os.path.join(out_dir, asset)
                src_path = os.path.join(args.src, asset) if args.src else None
                try:
                    if src_path and os.path.exists(src_path):
                        im = Image.open(src_path)
                        out = fit_contain(im, tw, th)
                        how = "contain %dx%d → %dx%d" % (im.width, im.height, tw, th)
                    elif mock_path:
                        mock = Image.open(mock_path).convert("RGBA")
                        box = (int(round(x * scale)), int(round(y * scale)),
                               int(round((x + rw) * scale)), int(round((y + rh) * scale)))
                        if box[0] < 0 or box[1] < 0 or box[2] > mock.width or box[3] > mock.height:
                            raise ValueError("rect %s ×%.1f 超出设计图 %dx%d"
                                             % ([x, y, rw, rh], scale, mock.width, mock.height))
                        out = mock.crop(box)
                        how = "crop%s ×%.1f" % (box, scale)
                    else:
                        report.append({"window": win, "control": c.get("name"), "asset": asset,
                                       "size": [tw, th], "status": "missing",
                                       "msg": "src 与 mockups 都没有可用来源"})
                        n_bad += 1
                        continue
                    if out.size != (tw, th):
                        raise ValueError("输出尺寸 %s != 目标 %s（rect %s ×%.1f）"
                                         % (out.size, (tw, th), (rw, rh), scale))
                    if not args.dry_run:
                        out.save(out_path)
                    n_ok += 1
                    report.append({"window": win, "control": c.get("name"), "asset": asset,
                                   "size": [tw, th], "rect": [rw, rh], "scale": scale,
                                   "status": "ok", "how": how, "out": out_path})
                except Exception as e:
                    report.append({"window": win, "control": c.get("name"), "asset": asset,
                                   "size": [tw, th], "status": "error", "msg": str(e)})
                    n_bad += 1

    print("素材裁切：ok %d，missing/error %d%s" % (n_ok, n_bad, "（dry-run 未写文件）" if args.dry_run else ""))
    for row in report:
        if row["status"] in ("error", "missing"):
            print("  ! %s %s / %s → %s  %s" % (row["status"], row["window"], row["control"],
                                               ",".join(row["asset"]), row.get("msg", "")))
    if not args.dry_run:
        rp = os.path.join(out_dir, "asset_crop_report.json")
        with open(rp, "w", encoding="utf-8") as f:
            json.dump({"ok": n_ok, "bad": n_bad, "spec": os.path.abspath(args.spec), "rows": report},
                      f, ensure_ascii=False, indent=1)
        print("报告：" + rp)
    return 1 if any(r["status"] in ("error", "conflict") for r in report) else 0


if __name__ == "__main__":
    sys.exit(main())
