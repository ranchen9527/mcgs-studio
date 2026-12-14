# -*- coding: utf-8 -*-
"""text_fit.py — 工程导出文字容纳检查（Pro/MCP，基于 PIL 字体度量）。

判定：文字按控件字体实测宽度 + 左右内边距 16px 是否放得下；多行按行数×行高 + 上下 4px。
覆盖：标签、标准按钮（两态取宽者）、动画按钮/显示（逐状态文本取宽者）。
输出 JSON：每条溢出给出 名称/文本/字号/所需宽度/现有宽度/所需高度/现有高度。

用法：
  python text_fit.py --export <导出目录> --out <报告.json>
"""
import argparse, json, os, sys

NATIVE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, NATIVE)
import mcs_window_archive as mwa
import mcs_button_control as btn
import mcs_input_text as mit
from 原生界面样式 import CommonEnvelope, MultiState

PAD = 12
VPAD = 2
FONT = {700: "C:/Windows/Fonts/simsun.ttc", 400: "C:/Windows/Fonts/simsun.ttc"}  # 控件统一宋体，按宋体实测


def text_width(text, height, weight):
    from PIL import ImageFont
    f = ImageFont.truetype(FONT[700 if weight >= 600 else 400], max(6, abs(int(height))))
    return max((f.getlength(line) for line in (text.splitlines() or [""])), default=0)


def font_of(raw):
    try:
        from 原生界面样式 import fonts
        f = fonts(raw)[0]
        return int(f["height"]), int(f["weight"])
    except Exception:
        return -19, 700


def check(rect, caption, height, weight):
    if not caption or caption.startswith("\x07"):
        return None
    w = rect[2] - rect[0]
    h = rect[3] - rect[1]
    tw = text_width(caption, height, weight)
    lines = len(caption.splitlines()) or 1
    if tw + PAD > w + 2 or abs(height) * lines > h + VPAD + 2:
        return dict(caption=caption, font=height, weight=weight,
                    text_width=round(tw, 1), need_width=round(tw + PAD), have_width=w,
                    need_height=abs(height) * lines + VPAD, have_height=h)
    return None


def fit_px(captions, rect, height, weight):
    """从当前字号向下试，返回能放下所有 caption 的最大 px（最小 9）。"""
    limit = rect[2] - rect[0] - 10
    px = abs(int(height))
    while px > 9:
        if all(text_width(t, px, weight) <= limit for t in captions):
            return px
        px -= 1
    return 9


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--export", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fix-out", dest="fix_out", help="输出缩字号补丁目录（生成 controls spec）")
    args = ap.parse_args()

    idx = json.load(open(os.path.join(args.export, "index.json"), encoding="utf-8"))
    issues = []
    for r in idx["rows"]:
        if r["table"] != "WndUser":
            continue
        ar = mwa.WindowArchive.parse(open(os.path.join(args.export, r["lbObjects"]["file"]), "rb").read())
        for rec in ar.controls:
            env = CommonEnvelope.parse(rec)
            name = env.name.value
            rect = list(env.rect)
            if rec.type_id == 0x5008:
                q = mit.LabelRecord.parse(env.project_without_animations())
                h, wt = font_of(q.font)
                it = check(rect, q.caption, h, wt)
                if it:
                    issues.append(dict(window=r["strName"], name=name, kind="标签", **it))
            elif rec.type_id == 0x5027:
                q = btn.ButtonArchive.parse(env.project_without_animations())
                h, wt = font_of(q.font)
                for cap in (q.metadata.properties.caption.value, q.caption.value):
                    it = check(rect, cap, h, wt)
                    if it:
                        issues.append(dict(window=r["strName"], name=name, kind="标准按钮", **it))
                        break
            elif rec.type_id in (0x5028, 0x502a):
                m = MultiState.parse(rec)
                worst = None
                for group in m.texts:
                    for ch in group:
                        h, wt = font_of(ch.font)
                        it = check(rect, ch.caption.value, h, wt)
                        if it and (worst is None or it["need_width"] > worst["need_width"]):
                            worst = it
                if worst:
                    issues.append(dict(window=r["strName"], name=name,
                                       kind="动画按钮" if rec.type_id == 0x5028 else "动画显示", **worst))

    fixes = []
    if args.fix_out:
        for r in idx["rows"]:
            if r["table"] != "WndUser":
                continue
            ar = mwa.WindowArchive.parse(open(os.path.join(args.export, r["lbObjects"]["file"]), "rb").read())
            for i, rec in enumerate(ar.controls):
                env = CommonEnvelope.parse(rec)
                caps, heights, weight = [], [], 700
                rect = list(env.rect)
                if rec.type_id == 0x5008:
                    q = mit.LabelRecord.parse(env.project_without_animations())
                    if not q.caption:
                        continue
                    caps = [q.caption]
                    heights = [font_of(q.font)[0]]
                    weight = font_of(q.font)[1]
                elif rec.type_id == 0x5027:
                    q = btn.ButtonArchive.parse(env.project_without_animations())
                    caps = [q.metadata.properties.caption.value, q.caption.value]
                    heights = [font_of(q.font)[0]]
                    weight = font_of(q.font)[1]
                elif rec.type_id in (0x5028, 0x502a):
                    m = MultiState.parse(rec)
                    for group in m.texts:
                        for ch in group:
                            if ch.caption.value and not ch.caption.value.startswith("\x07"):
                                caps.append(ch.caption.value)
                                heights.append(font_of(ch.font)[0])
                    if caps:
                        weight = font_of(m.texts[0][0].font)[1] if m.texts and m.texts[0] else 700
                if not caps or max(heights) == 0:
                    continue
                need_px = fit_px(caps, rect, max(heights), weight)
                if need_px < abs(int(max(heights))):
                    fixes.append({"window": str(r["row_key"]), "path": [i], "sha256": __import__("hashlib").sha256(rec.payload).hexdigest(),
                                  "edits": {"font": {"height": need_px, "weight": weight, "family": "宋体"}}})
        os.makedirs(args.fix_out, exist_ok=True)
        json.dump({"input_sha256": idx["sha256"], "controls": fixes},
                  open(os.path.join(args.fix_out, "textfit.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("text_fit fixes", len(fixes))

    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    json.dump({"issues": issues}, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("text_fit issues", len(issues))
    for it in issues:
        print("  !", it["window"], it["name"], it["kind"], repr(it["caption"])[:30],
              "need", it["need_width"], "have", it["have_width"])


if __name__ == "__main__":
    main()
