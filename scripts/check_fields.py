# -*- coding: utf-8 -*-
"""check_fields.py — 导出前字段级校验（与 native 的约束对齐）。

为什么需要：check_spec 查的是"布局/素材/结构"，但导出时 native 会按自己的规则逐字段验，
两类规则不对齐就会出现「检查 0 错误、一导出就报错」。本脚本把 native 的硬约束前置：

  · caption/text 必须是字符串（列表/数字 → native 报 "caption must be a string"）
  · borderWidth 必须是 1..30（0 → native 报 "line_width 需为 1..30"）
  · 颜色必须是 [r,g,b] 或 null（False → native 报 "Colors use integer COLORREF"）
  · colors 里的值不能是 None 以外的非法结构（None → native 迭代炸）
  · states 结构完整（text 字符串、image 字符串、color 3 元组）

用法：python check_fields.py --spec <工程.json>
"""
import argparse
import io
import json
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

COLOR_KEYS = ("fill", "border", "color", "bg")
STRUCT_KEYS = ("rect",)
NUM_KEYS = ("fontSize", "z", "align", "valign", "borderWidth", "line_width",
            "borderType", "decimals", "radius")


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_color(v):
    if v is None or v is False:
        return None
    if isinstance(v, (list, tuple)):
        if len(v) < 3:
            return "颜色数组不足 3 个分量"
        for x in v[:3]:
            if not is_num(x) or not (0 <= x <= 255):
                return "颜色分量需为 0..255 的数字"
        return None
    return "颜色必须是 [r,g,b] 数组或 null（布尔/字符串 native 不收）"


def check_control(wname, c):
    errs = []
    name = c.get("name") or "?"
    kind = c.get("kind") or "?"

    text_kinds={'标签','输入框','标准按钮','动画按钮','动画显示','组合框','百分比填充','报警条'}
    if kind in text_kinds:
        objects=[c]
        if kind=='标准按钮':objects.extend([c.get('up',{}),c.get('down',{})])
        if kind in ('动画按钮','动画显示'):objects.extend(c.get('states',[]))
        for obj in objects:
            if obj.get('fontFamily')!='宋体' or obj.get('bold') is not True:
                errs.append('文本及每态须显式fontFamily=宋体、bold=true（固定，不开放修改）')
    if kind not in ('动画按钮','动画显示'):
        invalid=[key for key in ('states','levels') if key in c]
        if invalid:
            errs.append('仅动画按钮/动画显示可配置states、levels；标准按钮使用up/down，其它构件无状态字段：'+','.join(invalid))
    if kind!='标准按钮':
        invalid=[key for key in ('up','down','sameProps','sameImage') if key in c]
        if invalid:
            errs.append('仅标准按钮可配置两态字段：'+','.join(invalid))
    if kind in ('动画按钮','动画显示'):
        for obj in [c]+list(c.get('states') or []):
            if any(k in obj for k in ('border','borderWidth','line_width')):
                errs.append('动画按钮/动画显示不提供边线配置，请删除对应字段')
    if kind=='报警条' and any(k in c for k in ('borderWidth','line_width')):
        errs.append('报警条线宽为默认，不提供线宽配置')
    if c.get('decimals') is not None and (type(c['decimals']) is not int or not 0<=c['decimals']<=6):
        errs.append('固定小数位须0..6')
    r = c.get("rect")
    if not (isinstance(r, list) and len(r) == 4 and all(is_num(x) for x in r)):
        errs.append("rect 必须是 4 个数字")

    t = c.get("text")
    if t is not None and not isinstance(t, str):
        errs.append("text 必须是字符串或 null（当前是 %s）" % type(t).__name__)

    if "borderWidth" in c:
        bw = c["borderWidth"]
        # 0 = 无边框（转换器会过滤掉、不传给 native），1..30 正常线宽，null 不设
        if bw is not None and not (isinstance(bw, int) and 0 <= bw <= 30):
            errs.append("borderWidth 必须是 0..30 的整数或 null（0=无边框）")

    for k in COLOR_KEYS:
        if k in c:
            e = check_color(c[k])
            if e:
                errs.append("%s：%s" % (k, e))

    img = c.get("image")
    if kind == "位图" and "image" in c and not img:
        errs.append("位图必须保留真实图片；当前原生入口不支持取消图片，可改用透明PNG")
    if img is not None and img is not False and not isinstance(img, str):
        errs.append("image 必须是字符串/null/False")

    sts = c.get("states")
    if sts is not None:
        if not isinstance(sts, list):
            errs.append("states 必须是数组")
        else:
            for i, s in enumerate(sts):
                if not isinstance(s, dict):
                    errs.append("states[%d] 必须是对象" % i)
                    continue
                st = s.get("text")
                if st is not None and not isinstance(st, str):
                    errs.append("states[%d].text 必须是字符串" % i)
                si = s.get("image")
                if si is not None and si is not False and not isinstance(si, str):
                    errs.append("states[%d].image 必须是字符串" % i)
                if "color" in s:
                    e = check_color(s["color"])
                    if e:
                        errs.append("states[%d].color：%s" % (i, e))

    cols = c.get("colors")
    if cols is not None:
        if not isinstance(cols, dict):
            errs.append("colors 必须是对象")
        else:
            for role, v in cols.items():
                if v is None:
                    continue          # null 表示清空该角色，合法
                e = check_color(v)
                if e:
                    errs.append("colors.%s：%s" % (role, e))

    for k in ("fontSize", "z", "align", "valign", "borderType", "decimals"):
        if k in c and c[k] is not None and not is_num(c[k]):
            errs.append("%s 必须是数字（当前 %s）" % (k, type(c[k]).__name__))
    # 圆角 radius 是 [rx,ry] 数组（或单值）
    rd = c.get("radius")
    if rd is not None:
        ok = is_num(rd) or (isinstance(rd, (list, tuple)) and len(rd) == 2 and all(is_num(x) for x in rd))
        if not ok:
            errs.append("radius 必须是数字或 [rx,ry]（当前 %r）" % (rd,))

    return [(wname, name, kind, m) for m in errs]


def check_spec_fields(spec):
    """供 check_all 调用：返回 (problems, count)。"""
    from source_contract import normalize,ContractError
    try:
        spec=normalize(spec)
    except (ContractError,TypeError) as error:
        return [dict(window='(工程)',control='-',kind='-',level='error',rule='source_contract',msg=str(error),message=str(error))],dict(controls=0,count=dict(error=1,warning=0,info=0))
    probs = []
    total = 0
    for w in spec.get("windows", []):
        for c in w.get("controls", []):
            total += 1
            for wn, name, kind, msg in check_control(w["name"], c):
                probs.append({"window": wn, "control": name, "kind": kind,
                              "level": "error", "rule": "field_type", "msg": msg,"message":msg})
    cnt = {"error": sum(1 for x in probs if x["level"] == "error"), "warning": 0, "info": 0}
    return probs, {"controls": total, "count": cnt}


def main():
    ap = argparse.ArgumentParser(description="导出前字段级校验")
    ap.add_argument("--spec", required=True)
    a = ap.parse_args()

    from source_contract import loads,normalize
    d = normalize(loads(open(a.spec, encoding="utf-8-sig").read()))
    all_errs = []
    total = 0
    for w in d.get("windows", []):
        for c in w.get("controls", []):
            total += 1
            all_errs.extend(check_control(w["name"], c))

    print("检查 %d 个控件" % total)
    for wn, name, kind, msg in all_errs:
        print("[ERROR] %s / %s（%s）  %s" % (wn, name, kind, msg))
    if all_errs:
        print("\n共 %d 条字段级错误 → 导出会被 native 拒绝，先修这些" % len(all_errs))
        sys.exit(1)
    print("字段级校验通过（与 native 约束一致）")


if __name__ == "__main__":
    main()
