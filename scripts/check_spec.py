# -*- coding: utf-8 -*-
"""check_spec.py — 工程JSON结构校验（AI 交付前第一道网）。

为什么要有这一项：编辑器对工程JSON零校验（load_spec 就是 json.loads），
残缺 JSON 能一路加载、渲染、导出，问题藏到最终产物才暴露。
本检查在交付前把"结构不全"和"构件选型错"拦下来。

检查项：
  S1 顶层必填：schema / project{name,resolution} / windows / variables
  S2 窗口必填：name / size / type / bg / public
  S3 控件必填：name / kind / rect / z
  S4 kind 合法性（支持的构件类型及原生保留项）
  S5 文本类构件必须有 fontSize（否则导出后是默认小字）
  S6 构件选型：整工程没有任何动画显示 / 报警条 / 百分比填充，却有大量矩形+标签
     → 典型"用图形拼装界面"的做法，状态/报警/进度都没有用对应构件
  S7 素材：挂图控件数为 0 而控件总数 > 20 → 大概率没做素材

用法：
  python check_spec.py --spec <项目名>.json [--out 报告.json]
退出码：有 error 返回 1。
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

KINDS = {"标签", "矩形", "圆角矩形", "椭圆", "直线", "位图", "输入框", "标准按钮",
         "动画按钮", "动画显示", "组合框", "百分比填充", "报警条",
         "实时曲线", "历史曲线", "报警浏览", "存盘浏览", "配方", "XY曲线", "动图", "三角形", "箭头"}
TEXT_KINDS = {"标签", "输入框", "标准按钮", "动画按钮", "动画显示"}
SMART_KINDS = {"动画显示", "动画按钮", "报警条", "百分比填充", "实时曲线", "历史曲线"}
SHAPE_KINDS = {"矩形", "圆角矩形", "椭圆", "直线"}

WIN_KEYS = ("name", "size", "type", "bg", "public")
CTL_KEYS = ("name", "kind", "rect")


def die(msg, code=2):
    print("[错误] " + msg)
    sys.exit(code)


def load_spec(path):
    if not os.path.isfile(path):
        die("找不到工程JSON文件：%s" % path)
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def is_native_retained(control):
    kind = control.get("kind", "")
    if kind in ("type_5039", "type_503a"):
        digest = control.get("_nativeGroupDigest")
        if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
            return True
        if control.get("nativeChildren"):
            return True
    if kind == "外挂构件":
        return True
    return bool(re.fullmatch(r"type_[0-9a-f]{4}", kind or "")) and isinstance(control.get("nativeCommon"), dict)


def rebuild_check(spec_path, requested):
    return requested or not Path(spec_path).with_suffix(".mcp").is_file()


def check(spec, spec_dir=None, *, rebuild=False):
    problems = []

    def add(level, where, rule, msg):
        problems.append({"level": level, "window": where, "control": "-",
                         "rule": rule, "message": msg})

    # S1 顶层
    if not spec.get("schema"):
        add("warning", "(工程)", "spec_schema_missing",
            "顶层缺 schema 字段（应为 mcgs-studio/v2）；这份工程JSON可能不是编辑器生成的")
    proj = spec.get("project")
    if not isinstance(proj, dict):
        add("error", "(工程)", "spec_project_missing",
            "顶层缺 project 对象（需含 name 与 resolution）——分辨率无从判断，导出会用窗口尺寸兜底")
    else:
        if not proj.get("name"):
            add("warning", "(工程)", "spec_project_name", "project 缺 name")
        res = proj.get("resolution")
        if not (isinstance(res, (list, tuple)) and len(res) == 2):
            add("error", "(工程)", "spec_resolution_missing",
                "project.resolution 缺失或格式非法（应为 [宽, 高]）")
    wins = spec.get("windows")
    if not isinstance(wins, list) or not wins:
        add("error", "(工程)", "spec_windows_empty", "windows 为空——工程里没有窗口")
        return problems, {}
    if not isinstance(spec.get("variables"), list):
        add("error", "(工程)", "spec_variables_missing", "顶层缺 variables 数组")

    stat = {"windows": len(wins), "controls": 0, "kinds": {},
            "image_ctl": 0, "text_no_font": 0, "public_win": 0}

    for w in wins:
        if not isinstance(w, dict):
            add("error", "(工程)", "spec_window_bad", "windows 里存在非对象条目")
            continue
        wname = str(w.get("name") or "(未命名)")
        for k in WIN_KEYS:
            if k not in w:
                if k == "public":
                    add("warning", wname, "win_public_missing",
                        "窗口缺 public 字段——公共窗口标记丢失（顶栏/底栏无法作为公共窗复用）")
                elif k == "bg":
                    add("warning", wname, "win_bg_missing", "窗口缺 bg 背景色")
                elif k == "type":
                    add("error", wname, "win_type_missing", "窗口缺 type（标准窗口/子窗口）")
                else:
                    add("error", wname, "win_key_missing", "窗口缺 %s" % k)
        if w.get("public"):
            stat["public_win"] += 1

        ctrls = w.get("controls")
        if not isinstance(ctrls, list):
            add("error", wname, "win_controls_bad", "controls 不是数组")
            continue
        stat["controls"] += len(ctrls)
        retained = []

        for c in ctrls:
            if not isinstance(c, dict):
                continue
            nm = str(c.get("name") or "(未命名)")
            kind = c.get("kind")
            stat["kinds"][kind] = stat["kinds"].get(kind, 0) + 1
            for k in CTL_KEYS:
                if k not in c:
                    add("error", wname, "ctl_key_missing",
                        "%s 缺 %s 字段" % (nm, k))
                    break
            if kind not in KINDS:
                if not rebuild and isinstance(proj, dict) and proj.get("nativeProject") and w.get("wid") and is_native_retained(c):
                    retained.append(nm)
                else:
                    add("error", wname, "ctl_kind_bad", "%s 的 kind「%s」不是支持的构件类型" % (nm, kind))
            if kind in TEXT_KINDS and not c.get("fontSize"):
                stat["text_no_font"] += 1
                add("warning", wname, "ctl_font_missing",
                    "%s（%s）没有 fontSize——导出后按默认字号，与设计不符" % (nm, kind))
            imgs = []
            if isinstance(c.get("image"), str):
                imgs.append(c["image"])
            for st in (c.get("states") or []):
                if isinstance(st, dict) and isinstance(st.get("image"), str):
                    imgs.append(st["image"])
            if any(i and not i.startswith("@") for i in imgs):
                stat["image_ctl"] += 1
        if retained:
            add("info", wname, "ctl_native_retained",
                "原生保留项（%d 个）：%s。增量时须和原 MCP 核对。" % (len(retained), "、".join(retained)))

    # S6 构件选型：状态的用动画类、报警用报警条、进度用百分比填充，不能用图形拼
    kinds = stat["kinds"]
    smart = sum(kinds.get(k, 0) for k in SMART_KINDS)
    shape = sum(kinds.get(k, 0) for k in SHAPE_KINDS)
    labels = kinds.get("标签", 0)

    # S6a 报警窗口必须有报警条
    for w in wins:
        if not isinstance(w, dict):
            continue
        wname = str(w.get("name") or "")
        if "报警" in wname:
            ws_kinds = {(c or {}).get("kind") for c in (w.get("controls") or []) if isinstance(c, dict)}
            if "报警条" not in ws_kinds and "报警浏览" not in ws_kinds:
                add("warning", wname, "kind_alarm_missing",
                    "报警窗口里既没有「报警条」也没有「报警浏览」——报警内容不能用标签堆出来")
            else:
                stat["alarm_ok"] = stat.get("alarm_ok", 0) + 1

    # S6b 状态显示：全工程没有动画显示/动画按钮，却有一堆标签
    if kinds.get("动画显示", 0) == 0 and kinds.get("动画按钮", 0) == 0:
        if labels >= 40:
            add("warning", "(工程)", "kind_state_missing",
                "全工程 0 个动画显示/动画按钮，但用了 %d 个标签——"
                "请按需求检查是否需要多状态显示；标签也可使用动态输出" % labels)
        elif smart == 0 and stat["controls"] >= 20:
            add("warning", "(工程)", "kind_misuse",
                "整工程 %d 个控件，但没有任何动画显示/动画按钮/报警条/百分比填充/曲线——"
                "数据展示类界面必须用对应构件" % stat["controls"])

    # S6c 进度/百分比：有这类字样但没用百分比填充
    if kinds.get("百分比填充", 0) == 0:
        pct_words = 0
        for w in wins:
            for c in (w.get("controls") or []):
                if isinstance(c, dict) and isinstance(c.get("text"), str):
                    if any(wd in c["text"] for wd in ("进度", "%", "百分比", "完成率")):
                        pct_words += 1
        if pct_words >= 2:
            add("warning", "(工程)", "kind_percent_missing",
                "有 %d 处进度/百分比文案，但没用「百分比填充」构件——用图形叠加做不出实时进度"
                % pct_words)

    if shape > 0 and smart == 0:
        add("warning", "(工程)", "kind_heavy_shape",
            "有 %d 个图形件但没用任何智能构件，确认是否需要状态/报警/进度展示" % shape)

    # S7 素材
    if stat["controls"] > 20 and stat["image_ctl"] == 0:
        add("warning", "(工程)", "asset_none",
            "全工程 %d 个控件未使用项目素材；纯文字或原生外观界面可以无图，"
            "仅在设计需要时补充素材" % stat["controls"])

    # S8 多态素材不能用同一个文件凑数
    multi = []           # [(窗口, 控件, [素材名...])]
    for w in wins:
        if not isinstance(w, dict):
            continue
        for c in (w.get("controls") or []):
            if not isinstance(c, dict):
                continue
            sts = c.get("states") or []
            imgs = [s.get("image") for s in sts if isinstance(s, dict) and s.get("image")]
            if len(imgs) >= 2:
                multi.append((str(w.get("name") or ""), str(c.get("name") or ""), imgs, len(sts)))

    if multi:
        import hashlib
        roots = []
        if spec_dir:
            for sub in ("素材/ai", "素材/user", "素材"):
                d = os.path.join(spec_dir, sub)
                if os.path.isdir(d):
                    roots.append(d)

        def find_img(name):
            for r in roots:
                p = os.path.join(r, os.path.basename(name))
                if os.path.isfile(p):
                    return p
            return None

        for wname, cname, imgs, nstate in multi:
            uniq = list(dict.fromkeys(imgs))
            if len(uniq) < len(imgs):
                # 同一个素材名在多个态里复用了
                dup = [i for i in uniq if imgs.count(i) > 1]
                add("warning", wname, "multi_state_same_name",
                    "%s 有 %d 个状态，但 %s 被多个状态复用——请结合逐态文本、颜色和填充检查状态是否可区分"
                    % (cname, nstate, "、".join(dup)))
                continue
            # 素材名不同，但文件内容一样（复制改名）
            hashes = {}
            for nm in uniq:
                p = find_img(nm)
                if not p:
                    continue
                try:
                    h = hashlib.md5(open(p, "rb").read()).hexdigest()[:12]
                except OSError:
                    continue
                hashes.setdefault(h, []).append(nm)
            for h, names in hashes.items():
                if len(names) > 1:
                    add("warning", wname, "multi_state_same_file",
                        "%s 有 %d 个状态的素材内容完全相同（同一文件复制改名）：%s——"
                        "相同图片可以共用；请检查状态语义是否正确"
                        % (cname, nstate, "、".join(names)))

    # S9 素材内容是否铺满/对准（防止"图对了但画偏了"）
    if spec_dir:
        try:
            from PIL import Image
        except ImportError:
            Image = None
        if Image:
            roots = []
            for sub in ("素材/ai", "素材/user", "素材"):
                d = os.path.join(spec_dir, sub)
                if os.path.isdir(d):
                    roots.append(d)
            cache = {}

            def load_img(name):
                if name in cache:
                    return cache[name]
                for r in roots:
                    p = os.path.join(r, os.path.basename(name))
                    if os.path.isfile(p):
                        try:
                            cache[name] = Image.open(p).convert("RGBA")
                            return cache[name]
                        except Exception:
                            pass
                cache[name] = None
                return None

            def content_box(im):
                """返回内容包围盒 (l,t,r,b) 与面积占比。透明底按 alpha；不透明底按与四角主色差异。"""
                w, h = im.size
                px = im.load()
                corners = [px[0, 0], px[w - 1, 0], px[0, h - 1], px[w - 1, h - 1]]
                has_alpha = any(px[x, y][3] < 250 for x in range(0, w, max(1, w // 12))
                                for y in range(0, h, max(1, h // 12)))
                bg = corners[0]
                l, t, r, b = w, h, -1, -1
                step = max(1, min(w, h) // 90)
                for y in range(0, h, step):
                    for x in range(0, w, step):
                        p = px[x, y]
                        if has_alpha:
                            hit = p[3] > 24
                        else:
                            hit = (abs(p[0] - bg[0]) + abs(p[1] - bg[1]) + abs(p[2] - bg[2])) > 36
                        if hit:
                            if x < l: l = x
                            if x > r: r = x
                            if y < t: t = y
                            if y > b: b = y
                if r < 0:
                    return None, 0.0, (w, h)
                return (l, t, r, b), ((r - l) * (b - t)) / float(w * h), (w, h)

            seen = set()
            for w in wins:
                if not isinstance(w, dict):
                    continue
                wname = str(w.get("name") or "")
                for c in (w.get("controls") or []):
                    if not isinstance(c, dict):
                        continue
                    nm = str(c.get("name") or "")
                    imgs = []
                    if isinstance(c.get("image"), str) and c["image"] and not c["image"].startswith("@"):
                        imgs.append(c["image"])
                    for s in (c.get("states") or []):
                        if isinstance(s, dict) and isinstance(s.get("image"), str) and s["image"]:
                            imgs.append(s["image"])
                    for img in imgs:
                        if img in seen:
                            continue
                        seen.add(img)
                        im = load_img(img)
                        if im is None:
                            continue
                        box, ratio, (iw, ih) = content_box(im)
                        if box is None:
                            add("warning", wname, "asset_blank",
                                "素材 %s 是空图（全背景色/全透明）" % img)
                            continue
                        l, t, r, b = box
                        cw, chh = (r - l) / float(iw), (b - t) / float(ih)
                        left_gap = l / float(iw)
                        # 装饰类素材（大部分透明，只有局部元素如下划线/角标）不要求铺满
                        px = im.load()
                        trans = 0
                        tot = 0
                        for yy in range(0, ih, max(1, ih // 20)):
                            for xx in range(0, iw, max(1, iw // 20)):
                                tot += 1
                                if px[xx, yy][3] < 24:
                                    trans += 1
                        mostly_transparent = tot and (trans / float(tot)) > 0.6
                        if mostly_transparent:
                            continue
                        # 内容只占一小块 → 挂上去会缩成小块/看着错位
                        if cw < 0.45 or chh < 0.35:
                            add("error", wname, "asset_content_small",
                                "素材 %s 的主体只占图幅 %.0f%%×%.0f%%（图 %dx%d，内容 %d×%d）——"
                                "挂到控件上会缩成小块、看着像位置偏了。素材要按目标 rect 构图，主体铺满"
                                % (img, cw * 100, chh * 100, iw, ih, r - l, b - t))
                        elif left_gap > 0.3 or (1 - (r + 1) / float(iw)) > 0.3:
                            side = "左" if left_gap > 0.3 else "右"
                            add("warning", wname, "asset_content_off",
                                "素材 %s 主体偏在一侧（%s侧留白 %.0f%%）——"
                                "缩放进控件后会看着整体错位，需要重画对齐"
                                % (img, side, (left_gap if side == "左" else (1 - (r + 1) / float(iw))) * 100))

    return problems, stat


def main():
    ap = argparse.ArgumentParser(description="工程JSON结构校验（AI 交付前第一道网）")
    ap.add_argument("--spec", required=True, help="工程 JSON 路径")
    ap.add_argument("--out", default=None, help="报告输出路径（可选）")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--rebuild", action="store_true", help="按完整重建检查构件选型")
    args = ap.parse_args()

    spec = load_spec(args.spec)
    problems, stat = check(spec, os.path.dirname(os.path.abspath(args.spec)),
                           rebuild=rebuild_check(args.spec, args.rebuild))
    order = {"error": 0, "warning": 1, "info": 2}
    problems.sort(key=lambda p: (order.get(p["level"], 3), p["window"], p["rule"]))
    cnt = {"error": 0, "warning": 0, "info": 0}
    for p in problems:
        cnt[p["level"]] = cnt.get(p["level"], 0) + 1

    if not args.quiet:
        for p in problems:
            print("[%s] %s / %s  %s" % (p["level"].upper(), p["window"], p["control"], p["message"]))

    if stat:
        print("\n工程JSON：%d 窗 / %d 控件 / 挂图 %d / 公共窗 %d"
              % (stat["windows"], stat["controls"], stat["image_ctl"], stat["public_win"]))
        top = sorted(stat["kinds"].items(), key=lambda kv: -kv[1])[:6]
        print("构件分布：" + "、".join("%s×%d" % (k, v) for k, v in top))
    print("结构校验：error %d，warning %d" % (cnt["error"], cnt["warning"]))

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"checker": "spec", "spec": os.path.abspath(args.spec),
                       "stat": stat, "count": cnt, "problems": problems},
                      f, ensure_ascii=False, indent=2)
        print("报告：" + args.out)
    return 1 if cnt["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
