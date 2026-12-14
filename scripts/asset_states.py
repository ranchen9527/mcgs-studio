# -*- coding: utf-8 -*-
"""asset_states.py — 按工程 JSON 从设计稿派生多状态素材（每个状态一张 PNG）。

以设计稿裁切图为「状态 0」基准，按构件语义重绘其余状态：
  · 标准按钮 2 态：0=原样（抬起），1=整体压暗 ×0.75（按下）
  · 动画按钮 2 态：0=原样（未选中），1=背景重着色为选中蓝 (22,119,210)
  · 动画显示/动画按钮 n 态：按状态语义色重着色
    2 态 [灰,绿]；3 态 [灰,蓝,红]；4 态 [灰,橙,绿,红]；5 态 [绿,橙,蓝,红,紫]
覆盖物避让：完全落在控件 rect 内的 圆角矩形/椭圆/标签/位图（角标、徽标、状态点）
不烘焙进素材，用底层主色抹掉。

用法：
  python asset_states.py --spec <项目名>.json --mockups <设计图目录> --out <输出目录>
                         [--only-window A00_生产总览] [--dry-run]

输出：<out>/asset_states_report.json + 控制台摘要
"""
import argparse
import collections
import json
import math
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

try:
    from PIL import Image, ImageDraw
except ImportError:
    sys.exit("需要 Pillow：pip install pillow")

KINDS = ("动画按钮", "动画显示", "标准按钮")
OVERLAY = ("圆角矩形", "椭圆", "标签", "位图")
PAL2 = [(148, 163, 184), (82, 196, 26)]
PAL3 = [(148, 163, 184), (22, 119, 210), (224, 82, 82)]
PAL4 = [(148, 163, 184), (255, 159, 67), (82, 196, 26), (224, 82, 82)]
PAL5 = [(82, 196, 26), (255, 159, 67), (22, 119, 210), (224, 82, 82), (139, 92, 246)]
NAV_BLUE = (22, 119, 210)
DARKEN = 0.75


def die(msg, code=2):
    print("[错误] " + msg)
    sys.exit(code)


def load_spec(path):
    if not os.path.isfile(path):
        die("找不到工程JSON文件：%s" % path)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def rect_of(c):
    r = c.get("rect")
    if isinstance(r, (list, tuple)) and len(r) == 4:
        try:
            return [int(v) for v in r]
        except (TypeError, ValueError):
            return None
    return None


def pixels(img):
    """Pillow 14 起 getdata 废弃，这里做兼容取像素序列。"""
    try:
        return list(img.get_flattened_data())
    except (AttributeError, TypeError):
        return list(img.getdata())


def dominant(img):
    cnt = collections.Counter(p[:3] for p in pixels(img) if p[3] > 200)
    return cnt.most_common(1)[0][0] if cnt else (0, 0, 0)


def recolor(img, target, tol=48):
    base = dominant(img)
    px = img.load()
    for y in range(img.height):
        for x in range(img.width):
            r, g, b, a = px[x, y]
            if a > 200 and abs(r - base[0]) <= tol and abs(g - base[1]) <= tol and abs(b - base[2]) <= tol:
                px[x, y] = (target[0], target[1], target[2], a)
    return img


def darken(img, k):
    px = img.load()
    for y in range(img.height):
        for x in range(img.width):
            r, g, b, a = px[x, y]
            if a:
                px[x, y] = (int(r * k), int(g * k), int(b * k), a)
    return img


def erase(img, box):
    c = dominant(img)
    ImageDraw.Draw(img).rectangle(box, fill=(c[0], c[1], c[2], 255))
    return img


def overlays_of(ctrls, target, x, y, w, h, scale=1.0):
    """完全落在目标 rect 内的覆盖物，返回相对坐标盒（已乘倍率）。"""
    out = []
    for o in ctrls:
        if o is target or o.get("kind") not in OVERLAY:
            continue
        if str(o.get("name") or "").endswith("_背景图"):
            continue
        r = rect_of(o)
        if not r:
            continue
        ox, oy, ow, oh = r
        if ow <= 0 or oh <= 0:
            continue
        if x <= ox and y <= oy and ox + ow <= x + w and oy + oh <= y + h:
            out.append((int(round((ox - x) * scale)), int(round((oy - y) * scale)),
                        int(round((ox - x + ow) * scale)), int(round((oy - y + oh) * scale))))
    return out


def main():
    ap = argparse.ArgumentParser(description="工程 JSON → 多状态素材派生")
    ap.add_argument("--spec", required=True, help="工程 JSON 路径")
    ap.add_argument("--mockups", required=True, help="设计图目录（预览_<窗口名>.png）")
    ap.add_argument("--out", default=None, help="输出目录（默认 <spec目录>/素材/ai）")
    ap.add_argument("--only-window", help="只处理指定窗口名")
    ap.add_argument("--scale", default="auto",
                    help="输出倍率：auto=按设计图可用倍率 / 数字如 1、2。比例始终等于 rect")
    ap.add_argument("--dry-run", action="store_true", help="只报计划，不写文件")
    args = ap.parse_args()

    want = None
    if str(args.scale).lower() not in ("auto", "", "none"):
        try:
            want = max(0.5, float(args.scale))
        except ValueError:
            die("--scale 只能是 auto 或数字（如 1、2）")

    spec = load_spec(args.spec)
    root = os.path.dirname(os.path.abspath(args.spec))
    out_dir = os.path.abspath(args.out or os.path.join(root, "素材", "ai"))
    if not args.dry_run:
        os.makedirs(out_dir, exist_ok=True)

    report, done, bad = [], 0, 0

    for w in spec.get("windows") or []:
        win = str(w.get("name") or "")
        if args.only_window and win != args.only_window:
            continue
        ctrls = [c for c in (w.get("controls") or []) if isinstance(c, dict)]
        mock_path = None
        for cand in (os.path.join(args.mockups, "预览_%s.png" % win),
                     os.path.join(args.mockups, "%s.png" % win)):
            if os.path.exists(cand):
                mock_path = cand
                break
        if mock_path is None:
            continue
        mock = Image.open(mock_path).convert("RGBA")

        # 本窗输出倍率：设计图是几倍图就派生几倍，与 asset_crop 一致
        scale = 1.0
        try:
            ws = w.get("size") or (spec.get("project") or {}).get("resolution") or [0, 0]
            avail = min(mock.width * 1.0 / int(ws[0]), mock.height * 1.0 / int(ws[1])) \
                if ws[0] and ws[1] else 1.0
            scale = max(1.0, math.floor(avail * 2) / 2.0)
        except (TypeError, ValueError, ZeroDivisionError):
            scale = 1.0
        if want is not None and want <= scale:
            scale = want
        elif want is not None:
            print("[提示] 窗 %s 的设计图只有 %.1f 倍，请求 %.1f 倍会放大模糊 → 按 %.1f 倍"
                  % (win, scale, want, scale))

        for c in ctrls:
            kind = c.get("kind")
            if kind not in KINDS:
                continue
            sts = [s for s in (c.get("states") or []) if isinstance(s, dict)]
            imgs = [(i, s.get("image"), s.get("value", i)) for i, s in enumerate(sts)]
            imgs = [(i, fn, v) for i, fn, v in imgs if isinstance(fn, str) and fn]
            if len(imgs) < 2:
                continue
            r = rect_of(c)
            if not r:
                report.append({"window": win, "control": c.get("name"), "status": "error",
                               "msg": "rect 缺失"})
                bad += 1
                continue
            x, y, rw, rh = r
            if rw <= 0 or rh <= 0:
                continue
            box = (int(round(x * scale)), int(round(y * scale)),
                   int(round((x + rw) * scale)), int(round((y + rh) * scale)))
            if box[0] < 0 or box[1] < 0 or box[2] > mock.width or box[3] > mock.height:
                report.append({"window": win, "control": c.get("name"), "status": "error",
                               "msg": "rect %s ×%.1f 超出设计图 %dx%d"
                                      % (r, scale, mock.width, mock.height)})
                bad += 1
                continue
            base = mock.crop(box)
            for ob in overlays_of(ctrls, c, x, y, rw, rh, scale):
                base = erase(base, ob)

            for idx, (i, fn, v) in enumerate(imgs):
                img = base.copy()
                if kind == "标准按钮":
                    if idx == 1:
                        img = darken(img, DARKEN)
                elif idx == 1 and len(imgs) == 2:
                    img = recolor(img, NAV_BLUE)
                elif len(imgs) >= 3:
                    pal = {3: PAL3, 4: PAL4, 5: PAL5}.get(len(imgs))
                    if pal and idx < len(pal):
                        img = recolor(img, pal[idx])
                out_path = os.path.join(out_dir, fn)
                if not args.dry_run:
                    img.save(out_path)
                done += 1
                report.append({"window": win, "control": c.get("name"), "kind": kind,
                               "state": v, "asset": fn,
                               "size": [base.width, base.height],
                               "rect": [rw, rh], "scale": scale,
                               "status": "ok", "out": out_path})

    print("多状态素材：生成 %d 张，失败 %d%s"
          % (done, bad, "（dry-run 未写文件）" if args.dry_run else ""))
    for row in report:
        if row["status"] != "ok":
            print("  ! %s %s / %s  %s" % (row["status"], row["window"], row["control"], row.get("msg", "")))
    if not args.dry_run:
        rp = os.path.join(out_dir, "asset_states_report.json")
        with open(rp, "w", encoding="utf-8") as f:
            json.dump({"ok": done, "bad": bad, "spec": os.path.abspath(args.spec), "rows": report},
                      f, ensure_ascii=False, indent=1)
        print("报告：" + rp)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
