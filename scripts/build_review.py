# -*- coding: utf-8 -*-
"""build_review.py — 把各窗 PNG 汇总成一页评审页（给客户/评审者看）。

为什么要有这个：逐窗发 html 客户不方便看、浏览器缩放还会失真。
汇总成一页后：每屏一张 1:1 图 + 这屏的设计思路，一屏一屏往下翻就行。

输入：
  <src>/*.png            各窗预览图（html2png 产出，2 倍）
  <src>/评审说明.json     每屏一段说明（AI 写）
输出：
  <src>/评审.html         汇总页（图用相对路径，整个目录拷走也能看）

说明 JSON 结构：
{
  "project": "示例工程",
  "resolution": "1024x600",
  "windows": [
    { "name": "A00_系统总览", "image": "A00_系统总览.png",
      "purpose": "这屏干什么",
      "areas": "关键区域怎么分",
      "interaction": "怎么操作" }
  ]
}

用法：
  python build_review.py --src <项目目录>/预览 [--out 评审.html]
"""
import argparse
import html
import json
import os
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

TPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__ · 界面评审</title>
<style>
  *{box-sizing:border-box}
  body{margin:0;padding:32px 20px 64px;background:#f4f5f7;
       font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif;color:#1f2329}
  .wrap{max-width:1180px;margin:0 auto}
  header{border-bottom:1px solid #dcdfe6;padding-bottom:18px;margin-bottom:28px}
  h1{font-size:22px;font-weight:600;margin:0 0 8px}
  .meta{font-size:13px;color:#8a9099}
  .meta span{margin-right:16px}
  .win{background:#fff;border:1px solid #e3e6ea;border-radius:10px;
       padding:22px 22px 18px;margin-bottom:24px}
  .win h2{font-size:17px;font-weight:600;margin:0 0 4px;display:flex;align-items:center;gap:10px}
  .tag{font-size:12px;font-weight:400;color:#5a6472;background:#eef1f5;
       border-radius:5px;padding:2px 8px}
  .shot{margin:14px 0 16px;background:#eef1f5;border-radius:8px;padding:10px;text-align:center}
  .shot img{max-width:100%;height:auto;border-radius:4px;cursor:zoom-in;display:inline-block}
  .desc{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}
  .desc div{background:#fafbfc;border-left:3px solid #c9d2dd;border-radius:0 6px 6px 0;padding:10px 12px}
  .desc b{display:block;font-size:12px;color:#7a8390;font-weight:500;margin-bottom:5px}
  .desc p{margin:0;font-size:13px;line-height:1.65;color:#2b3138}
  footer{margin-top:40px;text-align:center;font-size:12px;color:#a0a6ae}
  #lb{position:fixed;inset:0;background:rgba(12,16,22,.92);display:none;
       align-items:center;justify-content:center;z-index:99;cursor:zoom-out;padding:24px}
  #lb img{max-width:100%;max-height:100%;border-radius:6px}
  @media(max-width:760px){.desc{grid-template-columns:1fr}}
  @media print{body{background:#fff;padding:0}.win{break-inside:avoid;border:0;padding:0 0 20px}}
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>__TITLE__ · 界面评审</h1>
  <div class="meta">__META__</div>
</header>
__BODY__
<footer>点任意界面图可放大查看 · 图片为 1:1 定版尺寸</footer>
</div>
<div id="lb"><img alt=""></div>
<script>
  const lb=document.getElementById('lb'),im=lb.querySelector('img');
  document.querySelectorAll('.shot img').forEach(function(el){
    el.addEventListener('click',function(){im.src=el.src;lb.style.display='flex';});
  });
  lb.addEventListener('click',function(){lb.style.display='none';im.src='';});
  document.addEventListener('keydown',function(e){if(e.key==='Escape')lb.style.display='none';});
</script>
</body>
</html>
"""


def die(msg, code=2):
    print("[错误] " + msg)
    sys.exit(code)


def load_notes(path):
    if not os.path.isfile(path):
        die("找不到说明文件：%s\n请先写 评审说明.json（每屏一段：这屏干什么 / 关键区域 / 交互）" % path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        die("说明文件不是合法 JSON：%s" % e)
    wins = data.get("windows")
    if not isinstance(wins, list) or not wins:
        die("说明文件里 windows 为空")
    return data


def esc(s):
    return html.escape(str(s or "").strip())


def main():
    ap = argparse.ArgumentParser(description="把各窗 PNG 汇总成评审页")
    ap.add_argument("--src", required=True, help="预览目录（含 *.png 与 评审说明.json）")
    ap.add_argument("--out", default=None, help="输出文件名，默认 评审.html")
    args = ap.parse_args()

    src = os.path.abspath(args.src)
    if not os.path.isdir(src):
        die("目录不存在：%s" % src)
    notes = load_notes(os.path.join(src, "评审说明.json"))

    parts, missing, nofile = [], [], []
    for idx, w in enumerate(notes["windows"], 1):
        name = str(w.get("name") or "").strip()
        if not name:
            continue
        img = str(w.get("image") or "").strip() or (name + ".png")
        if not os.path.isfile(os.path.join(src, img)):
            missing.append(img)
        if not (w.get("purpose") or w.get("areas") or w.get("interaction")):
            nofile.append(name)
        parts.append(
            '<section class="win">\n'
            '  <h2>%s <span class="tag">%s</span></h2>\n'
            '  <div class="shot"><img src="%s" alt="%s" loading="lazy"></div>\n'
            '  <div class="desc">\n'
            '    <div><b>这屏干什么</b><p>%s</p></div>\n'
            '    <div><b>关键区域怎么分</b><p>%s</p></div>\n'
            '    <div><b>怎么操作</b><p>%s</p></div>\n'
            '  </div>\n'
            '</section>' % (
                esc(name), "第 %d / %d 屏" % (idx, len(notes["windows"])),
                esc(img), esc(name),
                esc(w.get("purpose")) or "—",
                esc(w.get("areas")) or "—",
                esc(w.get("interaction")) or "—",
            )
        )

    if missing:
        print("[警告] 以下图片不存在，评审页里会显示空白：%s" % "、".join(missing))
    if nofile:
        print("[警告] 以下窗口没写说明：%s" % "、".join(nofile))

    title = str(notes.get("project") or os.path.basename(src))
    meta = []
    if notes.get("resolution"):
        meta.append("<span>分辨率 %s</span>" % esc(notes["resolution"]))
    meta.append("<span>共 %d 个界面</span>" % len(parts))
    meta.append("<span>生成于 %s</span>" % time.strftime("%Y-%m-%d %H:%M"))

    out = os.path.join(src, args.out or "评审.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(TPL.replace("__TITLE__", esc(title))
                   .replace("__META__", "".join(meta))
                   .replace("__BODY__", "\n".join(parts)))

    print("评审页已生成：%s（%d 个界面）" % (out, len(parts)))
    print("发给客户直接双击打开；图片按相对路径引用，整个预览目录一起拷走即可。")
    return 1 if (missing or nofile) else 0


if __name__ == "__main__":
    sys.exit(main())
