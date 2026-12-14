# -*- coding: utf-8 -*-
"""crop_precise.py — 像素级精准切图：DOM 坐标只做初值，真实边界由图像分析确定。

问题：getBoundingClientRect() 给的是 CSS 像素（可能带 .5），round 后与截图像素网格不重合；
      元素自身 border 内/外、缩放取整都会带来 1~3px 偏差，切出来"边上多一点或少一点"。

做法：以 DOM rect 为初值，在截图上沿四条边各搜索 ±SN 像素，找**与背景色差异最大**的那条边线，
      按校准后的矩形裁切。切完再校验"内容是否铺满"，不铺满就报出来，绝不当成功。
"""
import argparse
import io
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from PIL import Image

SN = 10          # 每条边搜索半径（1 倍坐标像素）


def col_diff(px, w, x, y0, y1, bg):
    """某一列与背景的平均色差"""
    s = 0
    n = 0
    for y in range(y0, y1):
        p = px[x, y]
        s += abs(p[0] - bg[0]) + abs(p[1] - bg[1]) + abs(p[2] - bg[2])
        n += 1
    return s / n if n else 0


def row_diff(px, h, y, x0, x1, bg):
    s = 0
    n = 0
    for x in range(x0, x1):
        p = px[x, y]
        s += abs(p[0] - bg[0]) + abs(p[1] - bg[1]) + abs(p[2] - bg[2])
        n += 1
    return s / n if n else 0


def snap(img, rect, scale, bg=None):
    """把 rect（1 倍坐标）在图上校准到真实边界，返回 (x,y,w,h) 1 倍坐标"""
    px = img.load()
    W, H = img.size
    x, y, w, h = [int(round(float(v) * scale)) for v in rect]
    if bg is None:
        # 取 rect 外 3px 的一圈做背景估计
        bx = max(0, x - 3 * scale)
        by = max(0, y - 3 * scale)
        bg = px[min(bx, W - 1), min(by, H - 1)][:3]
    sn = int(SN * scale)

    def best_col(rng, y0, y1):
        return max(rng, key=lambda cx: col_diff(px, W, cx, y0, y1, bg))

    def best_row(rng, x0, x1):
        return max(rng, key=lambda cy: row_diff(px, H, cy, x0, x1, bg))

    y0, y1 = max(0, y), min(H, y + h)
    x0, x1 = max(0, x), min(W, x + w)
    nx0 = best_col(range(max(0, x - sn), min(W, x + sn + 1)), y0, y1)
    nx1 = best_col(range(max(0, x + w - sn), min(W, x + w + sn + 1)), y0, y1)
    ny0 = best_row(range(max(0, y - sn), min(H, y + sn + 1)), x0, x1)
    ny1 = best_row(range(max(0, y + h - sn), min(H, y + h + sn + 1)), x0, x1)
    return (int(nx0 / scale), int(ny0 / scale),
            max(1, int(round((nx1 - nx0 + 1) / scale))),
            max(1, int(round((ny1 - ny0 + 1) / scale))))


def fill_ratio(img, rect, scale):
    """内容占图幅比例（非背景像素 / 全部）"""
    x, y, w, h = [int(round(v * scale)) for v in rect]
    crop = img.crop((x, y, x + w, y + h)).convert("RGB")
    px = crop.load()
    W, H = crop.size
    bg = px[0, 0]
    tot = 0
    hit = 0
    for yy in range(0, H, max(1, H // 30)):
        for xx in range(0, W, max(1, W // 30)):
            tot += 1
            p = px[xx, yy]
            if abs(p[0] - bg[0]) + abs(p[1] - bg[1]) + abs(p[2] - bg[2]) > 30:
                hit += 1
    return hit / float(tot) if tot else 0.0


def main():
    ap = argparse.ArgumentParser(description="像素级精准切图（DOM 坐标 + 图像边界校准）")
    ap.add_argument("--img", required=True, help="截图像素图（建议 3 倍）")
    ap.add_argument("--scale", type=float, default=3, help="截图倍率")
    ap.add_argument("--rects", required=True, help='JSON：[[x,y,w,h], ...] 或 [{"rect":[..],"name":"..."}]')
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--prefix", default="", help="输出文件名前缀")
    a = ap.parse_args()

    os.makedirs(a.out, exist_ok=True)
    img = Image.open(a.img).convert("RGB")
    data = json.loads(a.rects)
    results = []
    for item in data:
        if isinstance(item, dict):
            rect = item["rect"]
            name = item.get("name") or ("crop_%d" % len(results))
        else:
            rect = item
            name = "crop_%d" % len(results)
        snapped = snap(img, rect, a.scale)
        # 回退保护：校准位移超过 6px 或内容占比过低 → 说明搜索被邻居干扰，退回 DOM 坐标
        shift = max(abs(snapped[0] - int(rect[0])), abs(snapped[1] - int(rect[1])),
                    abs(snapped[2] - int(rect[2])), abs(snapped[3] - int(rect[3])))
        fr = fill_ratio(img, snapped, a.scale)
        if shift > 6 or fr < 0.5:
            snapped = tuple(int(v) for v in rect)
            fr = fill_ratio(img, snapped, a.scale)
            print("  [回退] %s 校准位移 %dpx/占比 %.0f%%，改用 DOM 坐标" % (name, shift, fr * 100))
        x, y, w, h = [int(round(v * a.scale)) for v in snapped]
        out = a.out.rstrip("/\\") + "/" + a.prefix + name + ".png"
        img.crop((x, y, x + w, y + h)).save(out)
        results.append({"name": name, "from": rect, "to": list(snapped), "fill": round(fr, 3), "out": out})
        flag = "OK" if fr >= 0.9 else ("!! 内容只占 %.0f%%" % (fr * 100))
        print("%-22s %s → %s  %s" % (name, rect, list(snapped), flag))

    print("\n共 %d 张，已写入 %s" % (len(results), a.out))
    bad = [r for r in results if r["fill"] < 0.9]
    if bad:
        print("⚠ %d 张内容不铺满，需人工确认：%s" % (len(bad), [b["name"] for b in bad]))


if __name__ == "__main__":
    main()
