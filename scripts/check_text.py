# -*- coding: utf-8 -*-
"""Measure text containment using the system SimSun font.

Read-only check: width includes PAD on both sides; height includes LINE_FACTOR
and VPAD. Multi-state controls use the largest relevant text extent. Numeric
square badges use compact padding and a two-digit reserve. These are layout
heuristics, not native component attributes. Missing Pillow uses an estimate.
"""
import argparse
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

TEXT_KINDS = ("标签", "输入框", "标准按钮", "动画按钮", "动画显示")
EMPTY_MARKS = ("", "(空文本)", "(无)", "(无图片)", "(无文本)")
FONT_PATHS = ("C:/Windows/Fonts/simsun.ttc", "C:/Windows/Fonts/simsun.ttf")
PAD = 10         # 左右各 10px 内边距（合计 20；v2 起保持，宽度不回调）
VPAD = 2         # 上下各 2px（v3：从 6 回调，高度与字号相对匹配）
LINE_FACTOR = 1.2  # 宋体单行实际占位系数（v3：从 1.35 回调；浏览器 line-height 同步 1.2）

# 报警跳数角标（2026-11-27 既有配置约束）：正方形小徽章、纯数字文本，按 2 位数值预留。
# 22×22 / 9pt 时 "88" 实测 12px + 左右各 4px = 20px ≤ 22px，可容纳且不变形。
BADGE_MAX = 30        # 视为角标的最大正方形边长
BADGE_PAD = 4         # 角标左右各 4px（普通标签是 PAD=10，徽章要紧凑）
BADGE_RESERVE = "88"  # 预留 2 位数值

_font_cache = {}
_has_pil = True
try:
    from PIL import ImageFont
except Exception:
    _has_pil = False


def die(msg, code=2):
    print("[错误] " + msg)
    sys.exit(code)


def load_spec(path):
    if not os.path.isfile(path):
        die("找不到工程JSON文件：%s" % path)
    with open(path, "r", encoding="utf-8") as f:
        spec = json.load(f)
    if str(spec.get("schema", "")).startswith("mcgs-studio/"):
        from text_policy import normalize
        return normalize(spec)
    return spec


def font_path():
    for p in FONT_PATHS:
        if os.path.isfile(p):
            return p
    return None


def px_of(pt):
    try:
        pt = int(pt)
    except (TypeError, ValueError):
        pt = 14
    if pt <= 0:
        pt = 14
    return max(6, int(round(pt * 4.0 / 3.0)))


def text_width(text, px):
    if not _has_pil:
        w = 0
        for ch in text:
            w += px if ord(ch) > 127 else px * 0.52
        return w
    fp = font_path()
    if not fp:
        w = 0
        for ch in text:
            w += px if ord(ch) > 127 else px * 0.52
        return w
    key = (fp, px)
    if key not in _font_cache:
        try:
            _font_cache[key] = ImageFont.truetype(fp, px)
        except Exception:
            _font_cache[key] = None
    f = _font_cache[key]
    if f is None:
        return sum(px if ord(ch) > 127 else px * 0.52 for ch in text)
    best = 0
    for line in text.splitlines() or [""]:
        try:
            best = max(best, f.getlength(line))
        except Exception:
            best = max(best, sum(px if ord(ch) > 127 else px * 0.52 for ch in line))
    return best


def is_empty_text(t):
    if t is None:
        return True
    s = str(t).replace("\r", "").strip()
    return s in EMPTY_MARKS


def texts_of(c):
    """返回 [(标签来源, 文本)]，多状态逐条，已过滤空文本。"""
    out = []
    states = [s for s in (c.get("states") or []) if isinstance(s, dict)]
    if states:
        for st in states:
            t = st.get("text")
            if not is_empty_text(t):
                v = st.get("value")
                out.append(("状态 %s" % ("" if v is None else v), str(t)))
    if not out:
        t = c.get("text")
        if not is_empty_text(t):
            out.append(("文本", str(t)))
    return out


def check(spec, pad):
    problems = []
    stat = {"windows": 0, "checked": 0}

    def add(level, win, name, rule, msg, detail=None):
        p = {"level": level, "window": win, "control": name, "rule": rule, "message": msg}
        if detail:
            p["detail"] = detail
        problems.append(p)

    fallback_note = "" if (_has_pil and font_path()) else "（未找到宋体或 PIL，宽度为估算值）"

    for w in spec.get("windows") or []:
        wname = w.get("name") or "?"
        stat["windows"] += 1
        for c in (w.get("controls") or []):
            if not isinstance(c, dict):
                continue
            kind = c.get("kind")
            if kind not in TEXT_KINDS:
                continue
            r = c.get("rect")
            if not isinstance(r, (list, tuple)) or len(r) != 4:
                continue
            try:
                rw, rh = int(r[2]), int(r[3])
            except (TypeError, ValueError):
                continue
            items = texts_of(c)
            if not items:
                continue
            stat["checked"] += 1
            px = px_of(c.get("fontSize"))
            for tag, t in items:
                t = t.replace("\r", "\n")
                lines = t.splitlines() or [""]
                wmax = max(text_width(ln, px) for ln in lines)
                # 报警跳数角标：正方形 + 纯数字 → 按 2 位数预留宽度、紧凑内边距。
                # 这类徽章不能拉宽变形（既有配置约束），放不下只能缩小字号或等比放大正方形。
                badge = (rw == rh and rw <= BADGE_MAX
                         and all(str(ln).strip().isdigit() for ln in lines))
                pad_i = BADGE_PAD if badge else pad
                if badge:
                    wmax = max(wmax, text_width(BADGE_RESERVE, px))
                need_w = wmax + pad_i * 2
                nlines = max(1, len(lines))
                # 单行 = 字高 + 上下留白；多行 = 字高 + (n-1)×行距 + 上下留白
                need_h = int(round(px * LINE_FACTOR + (nlines - 1) * px * LINE_FACTOR)) + VPAD * 2
                if need_w > rw:
                    add("warning", wname, str(c.get("name") or ""), "text_overflow_w",
                        "%s文字超宽：需要 %dpx，控件宽 %dpx（字号 %dpt→%dpx）"
                        % (tag + " " if tag else "", int(round(need_w)), rw,
                           int(c.get("fontSize") or 14), px),
                        {"text": t, "need_w": int(round(need_w)), "rect_w": rw,
                         "font_px": px, "fontSize": int(c.get("fontSize") or 14)})
                if need_h > rh:
                    add("warning", wname, str(c.get("name") or ""), "text_overflow_h",
                        "%s文字超高：需要 %dpx，控件高 %dpx（%d 行 × 字号 %dpt）"
                        % (tag + " " if tag else "", need_h, rh, nlines,
                           int(c.get("fontSize") or 14)),
                        {"text": t, "need_h": need_h, "rect_h": rh,
                         "lines": nlines, "font_px": px})

    if fallback_note:
        problems.append({"level": "info", "window": "-", "control": "-",
                         "rule": "font_fallback", "message": "未找到 simsun.ttc 或 PIL，" + fallback_note})
    return problems, stat


def main():
    ap = argparse.ArgumentParser(description="工程 JSON 文本容纳检查（宋体实测）")
    ap.add_argument("--spec", required=True, help="工程 JSON 路径")
    ap.add_argument("--pad", type=int, default=PAD, help="左右内边距，默认 10")
    ap.add_argument("--out", default=None, help="报告输出路径（可选）")
    ap.add_argument("--quiet", action="store_true", help="只输出摘要")
    args = ap.parse_args()

    spec = load_spec(args.spec)
    problems, stat = check(spec, args.pad)
    cnt = {"error": 0, "warning": 0, "info": 0}
    for p in problems:
        cnt[p["level"]] = cnt.get(p["level"], 0) + 1

    if not args.quiet:
        for p in problems:
            if p["level"] == "info":
                continue
            print("[%s] %s / %s  %s" % (p["level"].upper(), p["window"], p["control"], p["message"]))

    print("\n文本检查：%d 窗 / %d 个文本构件 → error %d，warning %d"
          % (stat["windows"], stat["checked"], cnt["error"], cnt["warning"]))

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"checker": "text", "spec": os.path.abspath(args.spec),
                       "stat": stat, "count": cnt, "problems": problems},
                      f, ensure_ascii=False, indent=2)
        print("报告：" + args.out)

    return 1 if cnt["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
