# -*- coding: utf-8 -*-
"""check_layout.py — 工程 JSON 布局静态检查（不渲染、不改文件）。

检查项：
  1. rect 越界（超出窗口尺寸；直线 w/h 为 0 属正常）
  2. 控件两两重叠 —— 完全包含记 info（有意堆叠），部分相交记 warning；
     白名单放行：垫底位图（name 以 _背景图 结尾）、透明覆盖层（无填充+无边线+无图 的标准按钮）
  3. 触摸热区过小（可点击构件边长 < --min-touch 提示，< 16 报错）
  4. 同窗口控件重名
  5. image 引用的素材文件缺失（@sys: 系统图库与空值跳过）

用法：
  python check_layout.py --spec <项目名>.json [--assets <素材目录>] [--out 报告.json]

退出码：有 error 返回 1，否则 0。
"""
import argparse
import json
import os
import struct
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

CLICKABLE = ("标准按钮", "动画按钮", "组合框", "输入框")
EDGE_TOL = 4          # 相交边长 ≤4px 视为擦边（框线/内边距误差），降级为 info
IMAGE_SKIP_PREFIX = ("@sys:", "@", "")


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
    if not isinstance(r, (list, tuple)) or len(r) != 4:
        return None
    try:
        return [int(r[0]), int(r[1]), int(r[2]), int(r[3])]
    except (TypeError, ValueError):
        return None


def png_size(path):
    """读 PNG 的 IHDR 宽高（不依赖 PIL）。"""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        w, h = struct.unpack(">II", head[16:24])
        return (w, h) if w > 0 and h > 0 else None
    except Exception:
        return None


def images_of(c):
    """收集控件引用的全部素材名（主图 + 各状态图）。"""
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


def is_backdrop(c):
    return c.get("kind") == "位图" and str(c.get("name") or "").endswith("_背景图")


def is_transparent_button(c):
    if c.get("kind") != "标准按钮":
        return False
    if c.get("fill") is not None or c.get("border") is not None:
        return False
    return not images_of(c)


TEXTUAL = ("标签", "动画显示")


def is_textual(c):
    """纯文本件：文字只占 rect 的一部分，相邻两件轻微交叠通常无害。"""
    return c.get("kind") in TEXTUAL and c.get("fill") is None and c.get("border") is None


def area(r):
    return max(0, r[2]) * max(0, r[3])


def inter(a, b):
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[0] + a[2], b[0] + b[2])
    y2 = min(a[1] + a[3], b[1] + b[3])
    if x2 <= x1 or y2 <= y1:
        return None
    return [x1, y1, x2 - x1, y2 - y1]


def contains(outer, inner):
    return (inner[0] >= outer[0] and inner[1] >= outer[1]
            and inner[0] + inner[2] <= outer[0] + outer[2]
            and inner[1] + inner[3] <= outer[1] + outer[3])


def default_asset_dirs(spec_path):
    root = os.path.dirname(os.path.abspath(spec_path))
    return [os.path.join(root, "素材", "user"),
            os.path.join(root, "素材", "ai"),
            os.path.join(root, "素材")]


def check(spec, asset_dirs, min_touch):
    problems = []
    stat = {"windows": 0, "controls": 0}
    usage = {}      # 素材名 -> [(窗口, 控件, (w,h))]，用于查同名多尺寸冲突

    def add(level, win, name, rule, msg, detail=None):
        p = {"level": level, "window": win, "control": name, "rule": rule, "message": msg}
        if detail is not None:
            p["detail"] = detail
        problems.append(p)

    asset_set = set()
    asset_size = {}
    for d in asset_dirs:
        if d and os.path.isdir(d):
            for fn in os.listdir(d):
                asset_set.add(fn)
                if fn.lower().endswith(".png") and fn not in asset_size:
                    sz = png_size(os.path.join(d, fn))
                    if sz:
                        asset_size[fn] = sz

    for w in spec.get("windows") or []:
        wname = w.get("name") or "?"
        size = w.get("size") or (spec.get("project") or {}).get("resolution") or [0, 0]
        try:
            W, H = int(size[0]), int(size[1])
        except (TypeError, ValueError, IndexError):
            W = H = 0
        ctrls = [c for c in (w.get("controls") or []) if isinstance(c, dict)]
        stat["windows"] += 1
        stat["controls"] += len(ctrls)

        names = {}
        rects = []
        for c in ctrls:
            nm = str(c.get("name") or "")
            names[nm] = names.get(nm, 0) + 1
            r = rect_of(c)
            if r is None:
                add("error", wname, nm, "rect", "rect 字段缺失或格式非法")
                continue
            if W and H and (r[2] > 0 and r[3] > 0):
                if r[0] < 0 or r[1] < 0 or r[0] + r[2] > W or r[1] + r[3] > H:
                    add("warning", wname, nm, "out_of_bounds",
                        "超出窗口 %dx%d：rect=%s" % (W, H, r))
            elif W and H:
                if r[0] < 0 or r[1] < 0 or r[0] > W or r[1] > H:
                    add("warning", wname, nm, "out_of_bounds",
                        "直线端点超出窗口 %dx%d：rect=%s" % (W, H, r))
            if c.get("kind") in CLICKABLE and (r[2] > 0 and r[3] > 0):
                if min(r[2], r[3]) < 16:
                    add("error", wname, nm, "touch_too_small",
                        "可点击构件边长为 %d，小于 16px 无法可靠触摸" % min(r[2], r[3]))
                elif min(r[2], r[3]) < min_touch:
                    add("warning", wname, nm, "touch_small",
                        "可点击构件边长为 %d，建议不小于 %dpx" % (min(r[2], r[3]), min_touch))
            rects.append((c, r))

        for nm, n in names.items():
            if n > 1:
                add("error", wname, nm, "duplicate_name",
                    "同窗口内有 %d 个同名控件（导出时无法区分）" % n)

        for i in range(len(rects)):
            ci, ri = rects[i]
            if area(ri) <= 0:
                continue
            for j in range(i + 1, len(rects)):
                cj, rj = rects[j]
                if area(rj) <= 0:
                    continue
                it = inter(ri, rj)
                if it is None:
                    continue
                if is_backdrop(ci) or is_backdrop(cj):
                    continue
                if is_transparent_button(ci) or is_transparent_button(cj):
                    continue
                if contains(ri, rj) or contains(rj, ri):
                    add("info", wname, "%s / %s" % (ci.get("name"), cj.get("name")),
                        "stacked", "完全包含（有意堆叠请确认层级）")
                elif min(it[2], it[3]) <= EDGE_TOL:
                    add("info", wname, "%s / %s" % (ci.get("name"), cj.get("name")),
                        "edge_touch",
                        "擦边 %dx%d@(%d,%d)，相交边长 ≤%dpx 视为框线误差" % (it[2], it[3], it[0], it[1], EDGE_TOL))
                elif is_textual(ci) and is_textual(cj):
                    ratio = (it[2] * it[3]) * 1.0 / max(1, min(area(ri), area(rj)))
                    if ratio >= 0.5:
                        add("warning", wname, "%s / %s" % (ci.get("name"), cj.get("name")),
                            "text_collision",
                            "两个文本件重叠 %.0f%%（%dx%d@(%d,%d)），文字会互相打架"
                            % (ratio * 100, it[2], it[3], it[0], it[1]))
                    else:
                        add("info", wname, "%s / %s" % (ci.get("name"), cj.get("name")),
                            "text_edge",
                            "文本件轻微交叠 %.0f%%（%dx%d），文字区留白重叠通常无害"
                            % (ratio * 100, it[2], it[3]))
                else:
                    add("warning", wname, "%s / %s" % (ci.get("name"), cj.get("name")),
                        "overlap",
                        "部分重叠 %dx%d@(%d,%d)" % (it[2], it[3], it[0], it[1]))

        if asset_set:
            for c in ctrls:
                r = rect_of(c)
                for img in images_of(c):
                    if r and r[2] > 0 and r[3] > 0:
                        usage.setdefault(img, []).append((wname, str(c.get("name") or ""), (r[2], r[3])))
                    if img not in asset_set:
                        add("warning", wname, str(c.get("name") or ""), "asset_missing",
                            "素材文件不存在：%s" % img)
                        continue
                    # 图片比例与 rect 比例不一致 → 运行时会被拉伸变形
                    sz = asset_size.get(img)
                    if not sz or not r or r[2] <= 0 or r[3] <= 0:
                        continue
                    iw, ih = sz
                    if iw <= 4 and ih <= 4:
                        continue          # 纯色/占位小图，拉伸无观感差异
                    if min(r[2], r[3]) <= 12:
                        continue          # 细条/进度条类，拉伸无所谓
                    ar_img = iw * 1.0 / ih
                    ar_rect = r[2] * 1.0 / r[3]
                    dev = abs(ar_img - ar_rect) / ar_rect
                    if dev > 0.03:
                        add("warning", wname, str(c.get("name") or ""), "asset_aspect",
                            "素材 %s 是 %dx%d（比例 %.2f），控件 %dx%d（比例 %.2f）——"
                            "运行时会被拉伸变形 %.0f%%，按 rect 比例重出图"
                            % (img, iw, ih, ar_img, r[2], r[3], ar_rect, dev * 100),
                            {"asset": img, "asset_size": [iw, ih], "rect": r,
                             "deviation": round(dev, 4)})

    # 同名素材被多个控件共用：比例一致就能共用，只有比例不同或尺寸悬殊才要拆
    for img, hits in sorted(usage.items()):
        sizes = {}
        for win, ctl, sz in hits:
            sizes.setdefault(sz, []).append("%s/%s" % (win, ctl))
        if len(sizes) < 2:
            continue
        ratios = [k[0] * 1.0 / k[1] for k in sizes if k[1] > 0]
        if not ratios:
            continue
        spread = max(ratios) / min(ratios) if min(ratios) > 0 else 99
        desc = "；".join("%dx%d(比例%.2f) ← %s" % (k[0], k[1], k[0] * 1.0 / k[1], "、".join(v[:3]))
                         for k, v in sorted(sizes.items(), key=lambda kv: -len(kv[1])))
        wins = "/".join(sorted({h[0] for h in hits}))[:40] or "-"
        if spread > 1.03:
            add("warning", wins, img, "asset_size_conflict",
                "同一素材被比例差 %.0f%% 的控件共用：%s。比例不一致无法共用一张图，"
                "拆成两个文件名（如 _图标 / _横幅）" % ((spread - 1) * 100, desc),
                {("%dx%d" % k): v for k, v in sizes.items()})
        else:
            # 比例一致 → 共用不会变形；只有尺寸悬殊时才值得拆（清晰度/体积）
            area_ratio = max(s[0] for s in sizes) / max(1, min(s[0] for s in sizes))
            if area_ratio > 1.5:
                add("info", wins, img, "asset_share_scale",
                    "同一素材被尺寸差 %.1f 倍的控件共用：%s。比例一致不会变形，"
                    "共用可以；若在意清晰度或体积，可拆成两张" % (area_ratio, desc),
                    {("%dx%d" % k): v for k, v in sizes.items()})

    return problems, stat


def main():
    ap = argparse.ArgumentParser(description="工程 JSON 布局静态检查")
    ap.add_argument("--spec", required=True, help="工程 JSON 路径")
    ap.add_argument("--assets", action="append", default=None,
                    help="素材目录（可多次指定；默认取 spec 同目录 素材/user、素材/ai）")
    ap.add_argument("--min-touch", type=int, default=24, help="触摸热区建议下限，默认 24")
    ap.add_argument("--out", default=None, help="报告输出路径（可选）")
    ap.add_argument("--quiet", action="store_true", help="只输出摘要")
    args = ap.parse_args()

    spec = load_spec(args.spec)
    asset_dirs = args.assets if args.assets else default_asset_dirs(args.spec)
    problems, stat = check(spec, asset_dirs, args.min_touch)

    order = {"error": 0, "warning": 1, "info": 2}
    problems.sort(key=lambda p: (order.get(p["level"], 3), p["window"], p["control"]))
    cnt = {"error": 0, "warning": 0, "info": 0}
    for p in problems:
        cnt[p["level"]] = cnt.get(p["level"], 0) + 1

    if not args.quiet:
        for p in problems:
            if p["level"] == "info":
                continue
            print("[%s] %s / %s  %s" % (p["level"].upper(), p["window"], p["control"], p["message"]))
        if cnt["info"]:
            print("（另有 %d 条 info：完全包含的堆叠，不逐个列出）" % cnt["info"])

    print("\n布局检查：%d 窗 / %d 控件 → error %d，warning %d，info %d"
          % (stat["windows"], stat["controls"], cnt["error"], cnt["warning"], cnt["info"]))

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"checker": "layout", "spec": os.path.abspath(args.spec),
                       "stat": stat, "count": cnt, "problems": problems},
                      f, ensure_ascii=False, indent=2)
        print("报告：" + args.out)

    return 1 if cnt["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
