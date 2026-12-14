# -*- coding: utf-8 -*-
"""check_all.py — AI 交付前一次跑完四项检查（结构 / 布局 / 文本 / 样式）。

定位：**AI 生成工程JSON后的自检**，不是给人工设的门槛。用户自己改完参数直接导出即可。
用法：
  python check_all.py --spec <项目名>.json [--assets <素材目录>] [--out 报告.json] [--verbose]

输出：四部分明细 + 汇总结论。退出码：有 error 返回 1，否则 0。
0 error 再交付（见 references/editor-workflow.md 的验证与交付）。
"""
import argparse
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import check_layout  # noqa: E402
import check_fields  # noqa: E402
import check_spec    # noqa: E402
import check_style   # noqa: E402
import check_text    # noqa: E402

ORDER = {"error": 0, "warning": 1, "info": 2}


def load_spec(path):
    if not os.path.isfile(path):
        print("[错误] 找不到工程JSON文件：%s" % path)
        sys.exit(2)
    from source_contract import loads,normalize
    with open(path, "r", encoding="utf-8-sig") as f:
        return normalize(loads(f.read()))


def count(problems):
    c = {"error": 0, "warning": 0, "info": 0}
    for p in problems:
        c[p["level"]] = c.get(p["level"], 0) + 1
    return c


def show(tag, problems, verbose):
    c = count(problems)
    print("[%s] error %d，warning %d，info %d" % (tag, c["error"], c["warning"], c["info"]))
    for p in sorted(problems, key=lambda x: (ORDER.get(x["level"], 3), x["window"], x["control"])):
        if p["level"] == "info" and not verbose:
            continue
        print("   [%s] %s / %s  %s" % (p["level"].upper(), p["window"], p["control"], p["message"]))
    return c


def main():
    ap = argparse.ArgumentParser(description="导出前三项检查（布局 / 文本 / 样式）")
    ap.add_argument("--spec", required=True, help="工程 JSON 路径")
    ap.add_argument("--assets", action="append", default=None, help="素材目录（可多次指定）")
    ap.add_argument("--min-touch", type=int, default=24, help="触摸热区建议下限，默认 24")
    ap.add_argument("--pad", type=int, default=check_text.PAD,
                    help="文本左右内边距，默认取 check_text.PAD（当前 10）")
    ap.add_argument("--out", default=None, help="汇总报告输出路径（可选）")
    ap.add_argument("--verbose", action="store_true", help="连 info 也列出")
    ap.add_argument("--rebuild", action="store_true", help="按完整重建检查构件选型")
    args = ap.parse_args()

    spec = load_spec(args.spec)
    proj = (spec.get("project") or {}).get("name") or os.path.basename(args.spec)
    asset_dirs = args.assets if args.assets else check_layout.default_asset_dirs(args.spec)

    # 结构校验放第一位：结构不全就不必再查细节（否则后面全是噪声）
    qp, qs = check_spec.check(spec, os.path.dirname(os.path.abspath(args.spec)),
                              rebuild=check_spec.rebuild_check(args.spec, args.rebuild))
    lp, ls = check_layout.check(spec, asset_dirs, args.min_touch)
    tp, ts = check_text.check(spec, args.pad)
    sp, ss = check_style.check(spec)
    # 字段级校验（2026-11-27 设计要求：不能"检查没问题、导出报错"）
    # 与 native 的硬约束对齐：text 必须字符串、borderWidth 0..30、颜色数组/null、states 结构
    fp, _fs = check_fields.check_spec_fields(spec)

    print("=== 导出前检查：%s（%d 窗 / %d 控件）===" % (proj, len(spec.get("windows") or []), ls["controls"]))
    print("工程JSON：%s\n" % os.path.abspath(args.spec))

    c0 = show("结构", qp, args.verbose)
    print()
    c1 = show("布局", lp, args.verbose)
    print()
    c2 = show("文本", tp, args.verbose)
    print()
    c3 = show("样式", sp, args.verbose)
    print()
    c4 = show("字段", fp, args.verbose)
    print()

    total = {k: c0[k] + c1[k] + c2[k] + c3[k] + c4[k] for k in ("error", "warning", "info")}
    aspects = [p for p in lp if p.get("rule") == "asset_aspect"]
    verdict = "可导出" if total["error"] == 0 else "不可导出（先修 error）"
    print("=== 汇总：error %d，warning %d，info %d → %s ==="
          % (total["error"], total["warning"], total["info"], verdict))
    if aspects:
        print("⚠ 素材比例 %d 处不对：MCGS 只按控件 rect 拉伸不等比，这些图上线后是变形的。" % len(aspects))
        print("  处理：按 02 §5.1 重出图（比例 = rect 比例，像素可放大到 2~3 倍）。")
    if total["warning"] and total["error"] == 0:
        print("提示：warning 不影响导出，但建议逐条确认（多半是真问题）。")

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"spec": os.path.abspath(args.spec), "project": proj,
                       "summary": total, "verdict": verdict,
                       "structure": {"stat": qs, "count": c0, "problems": qp},
                       "layout": {"stat": ls, "count": c1, "problems": lp},
                       "text": {"stat": ts, "count": c2, "problems": tp},
                       "style": {"stat": ss, "count": c3, "problems": sp},
                       "fields": {"count": c4, "problems": fp}},
                      f, ensure_ascii=False, indent=2)
        print("报告：" + args.out)

    return 1 if total["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
