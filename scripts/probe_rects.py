# -*- coding: utf-8 -*-
"""probe_rects.py — 从设计稿 HTML 里直接量出元素的精确 rect（不靠人工估）。

原理：注入一段 JS，用 getBoundingClientRect() 取元素在页面上的**绝对位置与外框尺寸**
（含边框，与 MCGS 的 rect 口径一致），把结果写进 <title>，再用 --dump-dom 取回。

为什么必须这么做：之前工程JSON rect 是"看截图估"的，实测偏差 15~70px——
这就是"位置偏移"的总根源。设计稿里每个元素本来就有精确坐标，直接量就行。

用法：
  python probe_rects.py --html <设计稿.html> --selector ".st" [--out rects.json]
  多个选择器用逗号分隔：--selector ".st,.dev .sv"

输出：
  [{"sel":".st","i":0,"x":197,"y":77,"w":39,"h":20}, ...]
  x/y/w/h 都是 1 倍设计稿坐标（含边框）
"""
import argparse
import json
import os
import re
import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

EDGE = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
CHROME = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",
          r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]


def find_browser():
    for p in EDGE + CHROME:
        if os.path.isfile(p):
            return p
    raise SystemExit("找不到 Edge / Chrome")


def probe(html_path, selectors):
    sels = [s.strip() for s in selectors.split(",") if s.strip()]
    js = """
<script>
(function(){
  var sels = %s, out = [];
  sels.forEach(function(sel){
    var list = document.querySelectorAll(sel);
    list.forEach(function(e, i){
      var r = e.getBoundingClientRect();
      out.push({sel: sel, i: i,
        x: Math.round(r.left), y: Math.round(r.top),
        w: Math.round(r.width), h: Math.round(r.height),
        text: (e.textContent || '').trim().slice(0, 20)});
    });
  });
  document.title = 'RECTS' + JSON.stringify(out);
})();
</script>
""" % json.dumps(sels, ensure_ascii=False)

    src = open(html_path, "r", encoding="utf-8", errors="ignore").read()
    if "</body>" in src.lower():
        i = src.lower().rindex("</body>")
        src = src[:i] + js + src[i:]
    else:
        src += js
    tmp = html_path + ".probe.html"
    open(tmp, "w", encoding="utf-8").write(src)
    try:
        cmd = [find_browser(), "--headless=new", "--disable-gpu",
               "--virtual-time-budget=3000", "--dump-dom",
               "file:///" + os.path.abspath(tmp).replace("\\", "/")]
        p = subprocess.run(cmd, capture_output=True, timeout=60)
        dom = (p.stdout or b"").decode("utf-8", "ignore")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    m = re.search(r"<title>RECTS(\[.*?\])</title>", dom, re.S)
    if not m:
        raise SystemExit("没取到坐标（可能选择器没匹配到元素）")
    return json.loads(m.group(1))


def main():
    ap = argparse.ArgumentParser(description="从设计稿量元素精确 rect")
    ap.add_argument("--html", required=True, help="设计稿 html")
    ap.add_argument("--selector", required=True, help="CSS 选择器，多个用逗号分隔")
    ap.add_argument("--out", default=None, help="结果写入 json（可选）")
    args = ap.parse_args()

    if not os.path.isfile(args.html):
        raise SystemExit("找不到文件：" + args.html)

    rows = probe(args.html, args.selector)
    for r in rows:
        print("%-14s #%-2d  [%d, %d, %d, %d]   %s"
              % (r["sel"], r["i"], r["x"], r["y"], r["w"], r["h"], r["text"]))
    print("\n共 %d 个元素（坐标含边框，可直接作为工程JSON rect）" % len(rows))

    if args.out:
        json.dump(rows, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("已写入：" + args.out)


if __name__ == "__main__":
    main()
