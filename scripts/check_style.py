# -*- coding: utf-8 -*-
"""check_style.py — 工程 JSON 样式一致性检查（只报告，不改文件）。

规则（来源 references/ui-design.md）：
  R1 font_family        文本类构件的字体族应为宋体（全工程统一）
  Same images are valid; state feedback can come from text, color or other supported attributes.
  R6 main_ops_style     主操作三按钮（启动/停止/复位）风格不一致（实心 vs 描边混搭）
  R7 fill_with_backdrop 构件既有填充色又压着 _背景图（填充与底图互斥）
  Variable bindings are checked separately from layout recommendations.
  R9 unknown_var        绑定/动作引用的变量不在变量表（按变量名聚合）
  R10 image_with_text   挂图构件同时有文本（图文一体需人工确认，info）
  R11 login_no_script   名字像登录/注销的标准按钮，按下与抬起脚本都为空

不检查字号/字色/边线宽的分层：同一页面有多个字号是设计层级，不是不统一，
脚本判不准角色，误报率高 —— 由 check_text.py（放不放得下）+ 人工看设计稿覆盖。

用法：
  python check_style.py --spec <项目名>.json [--out 报告.json]

退出码：有 error 返回 1，否则 0。
"""
import argparse
import json
import os
import re
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

TEXT_KINDS = ("标签", "输入框", "标准按钮", "动画按钮", "动画显示")
STATE_KINDS = ("动画显示", "动画按钮")
MAIN_OPS = ("启动", "停止", "复位")
LOGIN_WORDS = ("登录", "登陆", "注销", "退出")
OK_FONTS = ("宋体", None, "")


def die(msg, code=2):
    print("[错误] " + msg)
    sys.exit(code)


def load_spec(path):
    if not os.path.isfile(path):
        die("找不到工程JSON文件：%s" % path)
    from source_contract import loads,normalize
    with open(path, "r", encoding="utf-8-sig") as f:
        return normalize(loads(f.read()))


def images_of(c):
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
    return list(dict.fromkeys(out))


def key_of(v):
    if isinstance(v, (list, tuple)):
        return tuple(v)
    return v


def fmt_key(k):
    if isinstance(k, tuple):
        return "(" + ",".join(str(x) for x in k) + ")"
    return str(k)


def refs_of(c):
    """Return explicit variable references; window action targets are not variables."""
    out=[]
    for key in ('inputVar','binding','output_binding'):
        value=c.get(key)
        if isinstance(value,str) and value.strip():out.append((key,value.strip()))
    if c.get('kind')=='标签' and c.get('showOutput'):
        value=c.get('expression','')
        if isinstance(value,str) and re.fullmatch(r'[A-Za-z_\u3400-\u9fff][\w\u3400-\u9fff]*',value):out.append(('expression',value))
    for action in c.get('actions') or []:
        if not isinstance(action,dict):continue
        op=action.get('action') or action.get('type')
        if op in ('set1','set0','invert','press_release_1_0','press_release_0_1','data'):
            target=action.get('target') or action.get('var')
            if isinstance(target,str) and target.strip():out.append(('actions',target.strip()))
    return out


def rect_of(c):
    r = c.get("rect")
    if isinstance(r, (list, tuple)) and len(r) == 4:
        try:
            return [int(r[0]), int(r[1]), int(r[2]), int(r[3])]
        except (TypeError, ValueError):
            return None
    return None


def overlap(a, b):
    return not (a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0]
                or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1])


def check(spec):
    problems = []
    stat = {"windows": 0, "controls": 0}
    unknown = {}      # 变量名 -> [(窗口, 控件, 来源)]

    def add(level, win, name, rule, msg, detail=None):
        p = {"level": level, "window": win, "control": name, "rule": rule, "message": msg}
        if detail is not None:
            p["detail"] = detail
        problems.append(p)

    vars_map = {}
    for v in spec.get("variables") or []:
        if isinstance(v, dict) and v.get("name"):
            vars_map[str(v["name"])] = str(v.get("type") or "")

    for w in spec.get("windows") or []:
        wname = w.get("name") or "?"
        stat["windows"] += 1
        ctrls = [c for c in (w.get("controls") or []) if isinstance(c, dict)]
        stat["controls"] += len(ctrls)

        # R1 字体族
        for c in ctrls:
            if c.get("kind") in TEXT_KINDS:
                ff = c.get("fontFamily")
                if ff not in OK_FONTS:
                    add("warning", wname, str(c.get("name") or ""), "font_family",
                        "字体族为「%s」，全工程应统一宋体" % ff)

        # R6 主操作按钮风格
        mains = [c for c in ctrls if c.get("kind") == "标准按钮"
                 and any(k in str(c.get("name") or "") for k in MAIN_OPS)]
        if len(mains) >= 2:
            solid = [str(c.get("name")) for c in mains if c.get("fill") is not None]
            outline = [str(c.get("name")) for c in mains if c.get("fill") is None]
            if solid and outline:
                add("warning", wname, "、".join(MAIN_OPS) + " 按钮", "main_ops_style",
                    "主操作按钮混搭：实心 %s / 描边 %s（应统一同一风格）"
                    % (",".join(solid), ",".join(outline)))

        # R7 填充与底图互斥
        backs = [c for c in ctrls if c.get("kind") == "位图"
                 and str(c.get("name") or "").endswith("_背景图")]
        if backs:
            brs = [(b, rect_of(b)) for b in backs]
            for c in ctrls:
                if c.get("kind") == "位图" or c.get("fill") is None:
                    continue
                r = rect_of(c)
                if not r:
                    continue
                for b, br in brs:
                    if br and overlap(r, br):
                        add("warning", wname, str(c.get("name") or ""), "fill_with_backdrop",
                            "既有填充色 %s 又叠着底图 %s（填充与底图互斥）"
                            % (fmt_key(key_of(c.get("fill"))), b.get("name")))
                        break

        # R8/R9 变量类型与未定义
        for c in ctrls:
            nm = str(c.get("name") or "")
            kind = c.get("kind")
            for src, var in refs_of(c):
                if var not in vars_map and var not in ("true", "false", "null"):
                    unknown.setdefault(var, []).append((wname, nm, src))

            # R11 登录/注销按钮必须有抬起脚本（否则点了没反应）
            if kind == "标准按钮" and any(k in nm for k in LOGIN_WORDS):
                if not (str(c.get("releaseScript") or "").strip()
                        or str(c.get("pressScript") or "").strip()):
                    add("warning", wname, nm, "login_no_script",
                        "名字像登录/注销按钮，但按下与抬起脚本都为空——运行时点它不会有任何反应"
                        "（登录填 !LogOn()，静默注销填 !SilentLogOff()）")

        # R10 挂图又有文本
        for c in ctrls:
            if c.get("kind") not in TEXT_KINDS:
                continue
            if not images_of(c):
                continue
            t = c.get("text")
            if isinstance(t, str) and t.strip() and t.strip() not in ("(空文本)", "(无)"):
                add("info", wname, str(c.get("name") or ""), "image_with_text",
                    "既有图片又有文本「%s」，确认是否图文一体（图内有字则文本必须为空）" % t.strip()[:20])

    # R9 未定义变量：按变量名聚合，一个变量一条
    for var, hits in sorted(unknown.items(), key=lambda kv: -len(kv[1])):
        wins = sorted({h[0] for h in hits})
        sample = "、".join(sorted({h[1] for h in hits})[:4])
        add("warning", "/".join(wins[:3]) + ("…" if len(wins) > 3 else ""), "变量「%s」" % var,
            "unknown_var",
            "变量表里没有「%s」：%d 处引用（%s%s）"
            % (var, len(hits), sample, " 等" if len({h[1] for h in hits}) > 4 else ""),
            [[h[0], h[1], h[2]] for h in hits[:20]])

    return problems, stat


def main():
    ap = argparse.ArgumentParser(description="工程 JSON 样式一致性检查")
    ap.add_argument("--spec", required=True, help="工程 JSON 路径")
    ap.add_argument("--out", default=None, help="报告输出路径（可选）")
    ap.add_argument("--quiet", action="store_true", help="只输出摘要")
    args = ap.parse_args()

    spec = load_spec(args.spec)
    problems, stat = check(spec)
    order = {"error": 0, "warning": 1, "info": 2}
    problems.sort(key=lambda p: (order.get(p["level"], 3), p["window"], p["rule"]))
    cnt = {"error": 0, "warning": 0, "info": 0}
    for p in problems:
        cnt[p["level"]] = cnt.get(p["level"], 0) + 1

    if not args.quiet:
        for p in problems:
            if p["level"] == "info":
                continue
            print("[%s] %s / %s  %s" % (p["level"].upper(), p["window"], p["control"], p["message"]))
        if cnt["info"]:
            print("（另有 %d 条 info：挂图构件同时带文本的图文并存提示）" % cnt["info"])

    print("\n样式检查：%d 窗 / %d 控件 → error %d，warning %d，info %d"
          % (stat["windows"], stat["controls"], cnt["error"], cnt["warning"], cnt["info"]))

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"checker": "style", "spec": os.path.abspath(args.spec),
                       "stat": stat, "count": cnt, "problems": problems},
                      f, ensure_ascii=False, indent=2)
        print("报告：" + args.out)

    return 1 if cnt["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
