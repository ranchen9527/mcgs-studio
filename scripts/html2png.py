# -*- coding: utf-8 -*-
"""html2png.py — 把 HTML 设计稿截成 1:1 预览图（PNG），供后续按 rect 切素材。

为什么需要这一步：HTML 设计稿里用 CSS 画的圆角、渐变、阴影、图标，在 MCGS 里做不出来。
截成位图后，这些效果就变成"图"，可以按控件 rect 精确切出来贴上去——
这是「设计稿 → 素材」之间唯一可靠的桥。

支持：
  · 一套设计稿拆成每窗一个 html（推荐），本脚本批量截图
  · 倍率 2（默认，给人工改大留余量）或 1、3
  · 浏览器用系统自带的 Edge（Windows 10/11 自带，零安装）；找不到再试 Chrome
  · 截图后校验尺寸，不符直接报错（不静默产出错图）

用法：
  python html2png.py --src <预览目录> [--out <输出目录>] [--scale 2] [--size 1024x600]
                      [--only A00_生产总览]

约定（二选一，任选）：
  1. HTML 里写 <meta name="mcgs-size" content="1024x600"> —— 脚本读它定视口
  2. 命令行给 --size 1024x600（所有文件同一尺寸时用）

输出：<out>/<同名>.png，尺寸 = 画布尺寸 × scale
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def die(msg, code=2):
    print("[错误] " + msg)
    sys.exit(code)


def find_browser():
    for p in EDGE_CANDIDATES + CHROME_CANDIDATES:
        if os.path.isfile(p):
            return p
    die("找不到 Edge 或 Chrome。Windows 10/11 一般自带 Edge，"
        "若被卸载请装回，或用 --browser 指定浏览器路径")


def size_from_html(path):
    """读 <meta name="mcgs-size" content="1024x600">。"""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            head = f.read(4096)
    except OSError:
        return None
    m = re.search(r'<meta[^>]+name=["\']mcgs-size["\'][^>]+content=["\']\s*(\d+)\s*[x×*]\s*(\d+)\s*["\']', head, re.I)
    if not m:
        m = re.search(r'<meta[^>]+content=["\']\s*(\d+)\s*[x×*]\s*(\d+)\s*["\'][^>]+name=["\']mcgs-size["\']', head, re.I)
    return (int(m.group(1)), int(m.group(2))) if m else None


def parse_size(s):
    m = re.match(r"^\s*(\d+)\s*[x×*]\s*(\d+)\s*$", str(s or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def png_size(path):
    import struct
    with open(path, "rb") as f:
        head = f.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", head[16:24])


def shoot(browser, html_path, out_path, size, scale, inject=None):
    w, h = size
    target = html_path
    tmp = None
    if inject:
        # 状态注入：把一段 JS 塞到 </body> 前，截图前先把界面切成目标状态
        # （多态素材的正确做法——同一份设计稿截多次，不用手画第二态）
        src = open(html_path, "r", encoding="utf-8", errors="ignore").read()
        tag = "<script>try{%s}catch(e){}</script>" % inject
        if "</body>" in src.lower():
            i = src.lower().rindex("</body>")
            src = src[:i] + tag + src[i:]
        else:
            src += tag
        tmp = html_path + ".inject.html"
        open(tmp, "w", encoding="utf-8").write(src)
        target = tmp
    cmd = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        "--no-first-run",
        "--no-default-browser-check",
        "--force-device-scale-factor=%s" % scale,
        "--window-size=%d,%d" % (w, h),
        "--screenshot=%s" % os.path.abspath(out_path),
        "file:///" + os.path.abspath(target).replace("\\", "/"),
    ]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=60)
    finally:
        if tmp and os.path.isfile(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    if not os.path.isfile(out_path):
        raise RuntimeError("截图未生成：%s" % (p.stderr or b"").decode("utf-8", "ignore")[:200])
    got = png_size(out_path)
    want = (int(round(w * scale)), int(round(h * scale)))
    if got != want:
        raise RuntimeError("输出尺寸 %s ≠ 期望 %s（视口 %dx%d × %.2f）" % (got, want, w, h, scale))
    return got


def main():
    ap = argparse.ArgumentParser(description="HTML 设计稿 → 1:1 PNG 预览图")
    ap.add_argument("--src", required=True, help="HTML 设计稿所在目录")
    ap.add_argument("--out", default=None, help="PNG 输出目录（默认同 src）")
    ap.add_argument("--scale", type=float, default=2.0, help="倍率，默认 2（给人工改大留余量）")
    ap.add_argument("--size", default=None, help="画布尺寸 如 1024x600（HTML 里没写 mcgs-size 时用）")
    ap.add_argument("--only", default=None, help="只截指定名字的 html（不含扩展名）")
    ap.add_argument("--browser", default=None, help="浏览器 exe 路径（默认自动找 Edge/Chrome）")
    ap.add_argument("--inject", default=None,
                    help="截图前执行的 JS（切状态用），例：把第一个菜单设为选中态")
    ap.add_argument("--suffix", default="", help="输出文件名后缀（如 _选中），配 --inject 出多态图")
    args = ap.parse_args()

    src = os.path.abspath(args.src)
    if not os.path.isdir(src):
        die("目录不存在：%s" % src)
    out = os.path.abspath(args.out or src)
    os.makedirs(out, exist_ok=True)

    browser = args.browser or find_browser()
    fixed = parse_size(args.size)

    files = sorted(f for f in os.listdir(src) if f.lower().endswith((".html", ".htm")))
    if args.only:
        files = [f for f in files if os.path.splitext(f)[0] == args.only]
    if not files:
        die("目录里没有 .html 设计稿：%s" % src)

    ok, bad = 0, 0
    for f in files:
        hp = os.path.join(src, f)
        stem = os.path.splitext(f)[0]
        size = size_from_html(hp) or fixed
        if not size:
            print("  ! 跳过 %s：没找到 <meta name=mcgs-size>，也没给 --size" % f)
            bad += 1
            continue
        op = os.path.join(out, stem + (args.suffix or "") + ".png")
        try:
            got = shoot(browser, hp, op, size, args.scale, args.inject)
            print("  OK %s  %dx%d → %dx%d" % (f, size[0], size[1], got[0], got[1]))
            ok += 1
        except Exception as e:
            print("  ! 失败 %s：%s" % (f, e))
            bad += 1

    print("\nHTML→PNG：成功 %d，失败 %d（倍率 %.1f，输出目录 %s）" % (ok, bad, args.scale, out))
    if ok:
        print("下一步：asset_crop.py --spec <工程.json> --mockups %s" % out)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
