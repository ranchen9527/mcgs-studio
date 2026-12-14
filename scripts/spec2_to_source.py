# -*- coding: utf-8 -*-
"""spec/2 → 工程JSON v2 转换器（B 线入口：把现有工程读成工程 JSON）。

输入：
  --spec   ctrl_fields.py 生成的全字段 spec（mcgs-spec/2）
  --export inspect 导出的目录（用于抠出控件图片字节）
输出：
  --out    工程JSON v2 JSON
  图片     <assets>/_baseline/<窗口>_<控件>[_状态N].png，工程JSON里写文件名

字段对应（工程JSON v2 ↔ spec/2）：
  rect      [x,y,w,h]  两边同义（ctrl_fields 已是 x,y,w,h）
  fontSize  = round(font.height * 3 / 4)     # font.height=lfHeight 原值（ctrl_fields 已改直存）；fontSize=属性页字号
  color     = color.text；fill = color.fill；border = color.border
  borderWidth = border_width（1..6）；align = align.h；valign = align.v
  text      = text；states = multistate.texts
  image     = 从 BLOB 抠出的 PNG，落到 _baseline/ 后写工程JSON文件名

用法：
  python spec2_to_source.py --spec spec2.json --export exp_dir --out 工程.json \
      [--assets 03_素材] [--project 项目根]
"""
from __future__ import annotations

import argparse
import importlib.util
from io import BytesIO
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import path_resolve as PR  # noqa: E402
import binding_reader as BR  # noqa: E402
import click_actions as CA  # noqa: E402
import visibility as VIS  # noqa: E402

# spec/2 kind → 工程JSON kind
KIND2SRC = {
    "label": "标签", "button": "标准按钮", "input": "输入框",
    "anim_btn": "动画按钮", "anim_dis": "动画显示",
    "rect": "矩形", "rrect": "圆角矩形", "ellipse": "椭圆", "line": "直线",
    "triangle": "三角形", "arrow": "箭头",
    "bitmap": "位图", "slider_fill": "百分比填充", "panel": "外挂构件", "combo": "组合框",
    "alarm_bar":"报警条", "alarm_browser":"报警浏览", "recipe":"配方",
    "curve_real": "实时曲线", "curve_hist": "历史曲线", "datalog_view": "存盘浏览",
}
TEXT_KINDS = {"标签", "标准按钮", "输入框", "动画按钮", "动画显示"}
DECORATIVE_PRIMITIVES = {0x5002, 0x5003, 0x5004, 0x5005, 0x5006, 0x5007, 0x500A,
                         0x5013, 0x5016, 0x501B, 0x501F, 0x5023}


def group_member_role(record, style):
    """Recognize standard buttons and static drawing members in native groups."""
    try:
        envelope = style.CommonEnvelope.parse(record)
        if record.type_id == 0x5027:
            return "function"
        if envelope.animations or int.from_bytes(envelope.prefix[-4:], "little") & 2:
            return None
        if record.type_id in DECORATIVE_PRIMITIVES:
            return "decoration"
        if record.type_id in (0x5039, 0x503A):
            children = style.GroupArchive.read_container(record).children
            if children and all(group_member_role(child, style) == "decoration" for child in children):
                return "decoration"
    except (ValueError, UnicodeError, struct.error, RecursionError):
        pass
    return None


def load_native():
    """加载外部 native 模块（用于从 BLOB 抠图片）。"""
    sk = PR.find_offline_skill()
    native = sk / "scripts" / "native"
    sys.path.insert(0, str(native))
    mwa = importlib.import_module("mcs_window_archive")
    zipmod = importlib.import_module("mcgs_native_zip")
    style = importlib.import_module("原生界面样式")
    return mwa, zipmod, style


def asset_filename(name):
    import hashlib
    import re
    # Native names are labels, so they cannot be used as filesystem paths verbatim.
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)
    if safe != name or len(safe) > 160:
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
        return f"{safe[:145]}_{digest}.png"
    return safe


def find_pngs(data: bytes) -> list[bytes]:
    """从原生记录里抠出全部 PNG 字节（与 ctrl_fields 同算法：容器 = len + PNG）。"""
    out, i = [], 0
    data = bytes(data or b"")
    while True:
        i = data.find(b"\x89PNG", i)
        if i < 0:
            break
        if i >= 8:
            ln = int.from_bytes(data[i - 8:i - 4], "little")
            if 0 < ln <= len(data) - i and data[i + ln - 8:i + ln - 4] == b"IEND":
                out.append(data[i:i + ln])
                i += ln
                continue
        # 兜底：走到 IEND
        end = data.find(b"IEND", i)
        if end < 0:
            break
        out.append(data[i:end + 8])
        i = end + 8
    return out


def picture_png(container: bytes) -> bytes | None:
    """Decode a native embedded picture for the project image library."""
    if not container or len(container) < 16:
        return None
    mode, width, height, size = struct.unpack_from("<4I", container)
    if not 0 < size <= len(container) - 16:
        return None
    payload = container[16:16 + size]
    if mode == 2:
        if payload.startswith(b"\x89PNG\r\n\x1a\n") and payload[-8:-4] == b"IEND":
            return payload
        return next(iter(find_pngs(payload)), None)
    if mode not in (0, 0x10) or not payload.startswith(b"BM"):
        return None

    from PIL import Image
    try:
        with Image.open(BytesIO(payload), formats=["BMP"]) as image:
            if image.size != (width, height):
                return None
            output = BytesIO()
            image.save(output, format="PNG")
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def font_size(lf_height):
    """lfHeight → fontSize（属性页字号）。2026-11-20 设计要求：fontSize=属性页所见（如 14），
    换算 pt = round(lfHeight × 3/4)（19→14）；配套 convert._font_height 用 ×4/3 反算。"""
    if not lf_height:
        return None
    return max(7, min(72, round(lf_height * 3 / 4)))


def project_control_appearance(c):
    kind = KIND2SRC.get(c.get("kind"), c.get("kind"))
    out = {
        "name": c.get("name"),
        "kind": kind,
        # rect 直通：工程JSON与 MCGS 同一套规范（直线横线高=线宽、竖线宽=线宽、斜线包围盒），导入不转
        "rect": list(c.get("rect") or [0, 0, 10, 10]),
        "z": c.get("z", 0),
    }
    if kind in ("实时曲线", "历史曲线"):
        return dict(out, template=True)
    if kind == "外挂构件":
        return out
    # 文本类
    if kind in TEXT_KINDS:
        out["text"] = c.get("text", "")
        fh = (c.get("font") or {}).get("height")
        fs = font_size(fh)
        if fs:
            out["fontSize"] = fs
        fam = (c.get("font") or {}).get("family")
        if fam:
            out["fontFamily"] = fam
        if ((c.get("font") or {}).get("weight") or 0) >= 600:
            out["bold"] = True
    # 颜色
    col = c.get("color") or {}
    if col.get("text") is not None:
        out["color"] = list(col["text"])
    if col.get("fill") is not None:
        out["fill"] = list(col["fill"])
    if col.get("border") is not None:
        out["border"] = list(col["border"])
    if c.get("border_width") is not None:
        out["borderWidth"] = int(c["border_width"])
    al = c.get("align") or {}
    if al.get("h") is not None:
        out["align"] = int(al["h"])
    if al.get("v") is not None:
        out["valign"] = int(al["v"])
    if c.get("radius"):
        out["radius"] = c["radius"]
    for key in ("direction", "tipPercent"):
        if key in c:
            out[key] = c[key]
    return out


def convert(spec2: dict, export_dir: Path, assets_dir: Path) -> tuple[dict, list]:
    mwa, zipmod, style = load_native()
    sys.path.insert(0, str(HERE / "converter"))
    from mcp_sync import button_native
    from sync_properties import button_security, combo_colors, input_alignment, input_appearance, input_range, input_security

    notes = []
    no_png = []
    # 变量绑定（显示变量/设置变量/可见度/输入变量）+ 变量表（工程JSON variables 的来源）
    try:
        bindings = BR.read_window_bindings(export_dir)
    except Exception as e:
        bindings = {}
        notes.append("变量绑定读取失败：%s" % e)
    try:
        proj_vars = BR.read_variables(export_dir)
    except Exception as e:
        proj_vars = []
        notes.append("变量表读取失败：%s" % e)
    variable_ids = {variable["name"]: variable["id"] for variable in proj_vars}

    # 窗口 BLOB 里的真实控件（用于抠图）
    idx_path = export_dir / "index.json"
    rows = []
    if idx_path.exists():
        idx = json.loads(idx_path.read_text(encoding="utf-8-sig"))
        rows = [r for r in idx.get("rows", []) if r.get("table") == "WndUser"]

    win_blobs = {}
    win_ids = {}
    for r in rows:
        win_ids[r.get("strName")] = int(r.get("row_key")) if str(r.get("row_key", "")).isdigit() else None
        f = r.get("lbObjects", {}).get("file")
        if not f:
            continue
        raw = (export_dir / f).read_bytes()
        if raw.startswith(getattr(zipmod, "MARKER", b"")):
            raw = zipmod.unpack(raw)
        try:
            win_blobs[r.get("strName")] = mwa.WindowArchive.parse(raw)
        except Exception as e:
            notes.append("窗口 %s 解析失败：%s" % (r.get("strName"), e))

    baseline_dir = assets_dir / "_baseline"
    baseline_dir.mkdir(parents=True, exist_ok=True)

    def convert_controls(fields, records, wname, *, grouped=False):
        blob_ctls = {}
        for record in records:
            try:
                nm = style.CommonEnvelope.parse(record).name.value
                blob_ctls[nm] = record
            except (ValueError, UnicodeError):
                continue

        controls = []
        for c in fields:
            out = project_control_appearance(c)
            kind = out["kind"]
            if c.get("unreadableAppearance"):
                notes.append(f"{wname}/{out['name']} 的专用属性暂无法读取，该构件以只读方式保留。")
            if kind in ("外挂构件", "实时曲线", "历史曲线"):
                controls.append(out)
                continue
            if kind == '百分比填充' and isinstance(c.get('slider'), dict):
                # 保留显式null及真实专属属性，不能用公共pen推断边框类型。
                out.update(c['slider'])
            # 图形类按钮动作（CAniClick）与可见度（CAniVisible）
            _rec = records[c["z"]] if grouped else blob_ctls.get(c.get("name"))
            if kind in ("type_5039", "type_503a") and _rec is not None:
                from pipeline.ctrl_fields import parse_controls
                out["_nativeGroupDigest"] = style.sha(_rec.payload)
                try:
                    children = style.GroupArchive.read_container(_rec).children
                    out["nativeChildren"] = convert_controls(parse_controls(children), children,
                                                            f"{wname}/{c.get('name')}_{c['z']}", grouped=True)
                    try:
                        style.split_static_group(_rec)
                    except (ValueError, UnicodeError, struct.error):
                        pass
                    else:
                        out["canSplitNativeGroup"] = True
                except (ValueError, UnicodeError, struct.error, RecursionError) as error:
                    notes.append(f"{wname}/{c.get('name')} 原生组合预览失败：{error}")
            if _rec is not None:
                if kind in ("矩形", "圆角矩形", "椭圆"):
                    brush = style.simple_brush_preview(style.CommonEnvelope.parse(_rec))
                    if brush is not None:
                        out["nativeBrush"] = brush
                try:
                    _acts = CA.read_click_actions(_rec)
                    if _acts or any(a.get("class_name") == "CAniClick" for a in style.CommonEnvelope.parse(_rec).animations):
                        out["actions"] = [{"type": a_["type"],
                                           **({"window": a_["window"],
                                               "window_id": a_["window_id"]}
                                              if a_["type"] in ("openWindow", "closeWindow", "printWindow")
                                              else {"op": a_.get("op"), "var": a_.get("var"),
                                                    "var_id": a_.get("var_id")}
                                              if a_["type"] == "data"
                                              else {"strategy": a_.get("strategy")}
                                              if a_["type"] == "strategy"
                                              else {})}
                                          for a_ in _acts]
                except Exception as e:
                    notes.append("%s/%s 按钮动作读取失败：%s" % (wname, c.get("name"), e))
                try:
                    _vis = VIS.read_visibility(_rec)
                    if _vis:
                        out["visibility"] = {"expression": _vis["expression"],
                                              "mode": _vis["mode"]}
                except Exception as e:
                    notes.append("%s/%s 可见度读取失败：%s" % (wname, c.get("name"), e))
            # 变量绑定（来自工程实际字节，不是描述文本）
            if grouped and _rec is not None:
                b = BR.read_control_binding(_rec, _rec.type_id)
            else:
                b = bindings.get((wname, c.get("name"))) or {}
            for k in ("displayVar", "displayMode", "displayBit", "offText", "onText",
                      "setVar", "outputCategory", "outputOp", "outputBit",
                      "visibleVar", "visibleMode", "inputVar"):
                if b.get(k) is not None and b.get(k) != "":
                    out[k] = b[k]
            if kind=='标签' and _rec is not None:
                cm=style.CommonEnvelope.parse(_rec)
                from mcs_input_text import LabelRecord
                try:
                    label = LabelRecord.parse(cm.project_without_animations())
                    if label.appearance_suffix[0] in (0, 1):
                        out.update(unit=label.unit, showUnit=bool(label.appearance_suffix[0]))
                except (ValueError, UnicodeError, struct.error):
                    pass
                if any(a['class_name'] not in ('CAniOutput', 'CAniVisible') for a in cm.animations):
                    out["unitSplitUnsafe"] = True
                output=next((x for x in cm.animations if x['class_name']=='CAniOutput'),None)
                if output is not None:
                    q=LabelRecord.parse(cm.project_without_animations())
                    out.pop('displayVar',None)
                    out.update(showOutput=True,expression=output['expression'],outputType={0:'switch',1:'number',2:'string'}[output['fields'][0]],offText=output['off_text'],onText=output['on_text'])
                    if output['fields'][0]==1:
                        nf=q.appearance_prefix[5];digits=output['fields'][2];decimals=output['fields'][1]
                        # Keep the original legacy automatic format implicit and byte-preserving.
                        if not (nf==0xffffffff and decimals==0xffffffff and digits==0):
                            out.update(numberFormat=3 if nf==0xffffffff else nf,naturalDecimal=decimals==0xffffffff,decimals=2 if decimals==0xffffffff else decimals,minIntegerDigits=max(1,digits),roundHalf=bool(q.appearance_prefix[4]))
            # 多状态文本
            ms = c.get("multistate") or {}
            texts = ms.get("texts") or []
            if kind in ("动画按钮", "动画显示") and ms.get("states"):
                states = []
                for i in range(int(ms["states"])):
                    st = {"text": texts[i] if i < len(texts) else ""}
                    if i < len(ms.get("levels") or []):
                        st["value"] = ms["levels"][i]
                    states.append(st)
                out["states"] = states
                for key in ("displayVar", "displayMode", "displayBit"):
                    out.pop(key, None)
                if b.get("displayVar"):
                    out["binding"] = b["displayVar"]
                if b.get("displayMode") is not None:
                    mode_field, bit_field = (("display_mode", "display_bit") if kind == "动画按钮"
                                             else ("bit_display", "bit"))
                    out[mode_field] = b["displayMode"]
                    if b["displayMode"] == "bit":
                        out[bit_field] = b.get("displayBit", 0)
            if kind == "动画按钮" and _rec is not None:
                from binding_reader import animation_button_output
                try:
                    tail = style.MultiButtonTail.parse(style.MultiState.parse(_rec).tail)
                    out.update(animation_button_output(tail))
                except (ValueError, UnicodeError, struct.error) as error:
                    notes.append(f"{wname}/{c.get('name')} 设置变量读取失败：{error}")
                try:
                    script = style.mouse_down_script(style.CommonEnvelope.parse(_rec))
                    if script:
                        out["mouseDownScript"] = script
                except (ValueError, UnicodeError):
                    pass
            # 图片：从 BLOB 抠字节写入文件
            img_meta = c.get("image")
            if img_meta or kind == "位图":
                rec = _rec
                pngs = []
                if rec is not None:
                    if kind == "位图":
                        if image := picture_png(style.CommonEnvelope.parse(rec).content):
                            pngs.append(image)
                    elif c.get("kind") in ("anim_btn", "anim_dis"):
                        # 动画类：图片在各状态的图像子项里（MultiState.images）
                        try:
                            env = style.CommonEnvelope.parse(rec)
                            ms = style.MultiState.parse(env.project_without_animations())
                            for _children in ms.images:
                                for _ch in _children:
                                    if image := picture_png(_ch.picture):
                                        pngs.append(image)
                        except Exception as e:
                            notes.append("%s/%s 多状态图片解析失败：%s" % (wname, c.get("name"), e))
                    else:
                        pngs = find_pngs(rec.payload)
                names = []
                for i, data in enumerate(pngs):
                    suffix = "" if len(pngs) == 1 else "_状态%d" % i
                    fn = asset_filename("%s_%s%s.png" % (wname, c.get("name"), suffix))
                    (baseline_dir / fn).write_bytes(data)
                    names.append(fn)
                if names:
                    out["image"] = names[0] if len(names) == 1 else names
                    out["imageSource"] = "baseline"     # 来自原工程内嵌图
                elif img_meta and (not isinstance(img_meta, dict) or img_meta.get("embedded") is True):
                    # 状态数属于控件配置，不能用来判断是否启用图片。
                    no_png.append("%s/%s" % (wname, c.get("name")))
            # 类专属字段按实际属性读取；不能用CAniVisible代替内部可见度。
            if _rec is not None:
                from common_properties import read_common
                out['nativeCommon']=read_common(_rec)
                if kind in ('矩形','圆角矩形','椭圆','标签'):out.setdefault('fill',None)
                if kind in ('矩形','圆角矩形','椭圆','直线','标签'):out.setdefault('border',None)
                from intrinsic_properties import slider_visibility,alarm_properties
                from mcs_input_text import InputRecord,unit_slot
                from mcs_button_control import ButtonArchive
                from mcs_plugin_controls import PluginControl
                if kind=='百分比填充':out['visibility']=slider_visibility(_rec)
                if kind=='报警条':
                    fields=alarm_properties(_rec);out['alarmObject']=fields['binding']
                    alarm_style = PluginControl.parse(_rec).checked_core('alarm_bar')
                    out['fill']=list(alarm_style.color('fill')) if alarm_style.value('fill_switch') else None
                    out['border']=list(alarm_style.color('border')) if alarm_style.value('border_alpha') else None
                    out['color']=list(alarm_style.color('text'))
                    out['visibility']={k:fields[k] for k in ('expression','mode')}
                    out.pop('borderWidth',None)
                if kind=='输入框':
                    envelope = style.CommonEnvelope.parse(_rec)
                    q = InputRecord.parse(envelope.project_without_animations())
                    out.pop("fill", None)
                    out.pop("border", None)
                    out.pop("borderWidth", None)
                    out.update(input_appearance(q, envelope))
                    out.update(input_alignment(q))
                    out.update(input_range(q))
                    security = input_security(q)
                    if security.get("enabledExpression"):
                        out.update(security)
                    out.update(unit=q.unit, showUnit=q.unit_visible)
                    out["password"] = bool(struct.unpack_from("<I", q.appearance, 16)[0])
                    if any(a['class_name'] != 'CAniVisible' for a in envelope.animations) or (
                        any(a['class_name'] == 'CAniVisible' for a in envelope.animations) and not out.get("visibility")
                    ):
                        out["unitSplitUnsafe"] = True
                    if q.variable_type==1:
                        radix=struct.unpack_from("<I",q.appearance,12)[0]
                        if radix in (1,2):
                            out["numberFormat"]=radix
                    if q.variable_type==2:
                        end=unit_slot(q.appearance,20)[1]
                        out['roundHalf']=bool(struct.unpack_from('<I',q.appearance,8)[0])
                        out['naturalDecimal']=not bool(struct.unpack_from('<I',q.appearance,end+8)[0])
                        if not out['naturalDecimal']:out['decimals']=struct.unpack_from('<I',q.appearance,end+12)[0]
                if kind=='标准按钮':
                    q=ButtonArchive.parse(style.CommonEnvelope.parse(_rec).project_without_animations());mp=q.metadata.properties
                    security = button_security(q)
                    if security.get("enabledExpression"):
                        out.update(security)
                    fields = button_native(_rec, win_ids, variable_ids)
                    out.update({key: fields[key] for key in ("pressScript", "releaseScript")})
                    actions = [value for value in fields.values() if isinstance(value, dict)]
                    if actions:
                        out["actions"] = [*out.get("actions", []), *actions]
                    out['sameImage']=bool(mp.flags_up.items[2]);out['sameProps']=bool(mp.same_attr)
                    if bool(mp.flags_up.items[0])!=out['sameImage']:
                        notes.append(wname+'/'+str(c.get('name'))+' 相同图片显示镜像与勾选位不一致')
                    def save_picture(raw,side):
                        image = picture_png(raw)
                        if image is None:return None
                        fn=asset_filename("%s_%s_%s.png" % (wname,c.get('name'),side))
                        (baseline_dir/fn).write_bytes(image);return fn
                    cr=lambda value:[value&255,(value>>8)&255,(value>>16)&255]
                    up_image=save_picture(mp.picture,'抬起')
                    for side in ('up','down'):
                        up=side=='up';words=mp.words;ft=mp.font if up else q.font
                        image=up_image if up or out['sameImage'] else save_picture(q.picture,'按下')
                        out[side]=dict(text=mp.caption.value if up else q.caption.value,
                            align=words[12] if up else q.alignment[0],valign=words[13] if up else q.alignment[1],
                            color=cr(words[5] if up else q.caption_words[1]),
                            fill=cr(words[6 if up else 1]) if words[8 if up else 10] else None,
                            border=cr(words[7 if up else 2]) if words[9 if up else 11] else None,image=image)
                        if len(ft) >= 13:
                            out[side].update(fontSize=round(abs(struct.unpack_from('<i',ft,9)[0])*3/4),
                                             fontFamily='宋体', bold=True)
                    out['image']=up_image
                if kind in ('动画按钮','动画显示'):
                    ms=style.MultiState.parse(_rec)
                    for i,st in enumerate(out.get('states',[])):
                        if len(ms.fills) == len(ms.levels):
                            mode, value = ms.fills[i]
                            st['fill'] = [value&255,(value>>8)&255,(value>>16)&255] if mode>>16 else None
                        st['image']=None
                        for child in ms.images[i]:
                            if image := picture_png(child.picture):
                                fn=asset_filename("%s_%s_逐态%d.png" % (wname,c.get('name'),i))
                                (baseline_dir/fn).write_bytes(image);st['image']=fn;break
                        if ms.texts[i]:
                            child=ms.texts[i][0];st['align'],st['valign']=struct.unpack_from('<HH',child.header,0)
                            st['fontSize']=round(abs(struct.unpack_from('<i',child.font,9)[0])*3/4)
                            col=struct.unpack_from('<I',child.tail,0)[0];st['color']=[col&255,(col>>8)&255,(col>>16)&255]
                    out['image']=None
                if kind=='组合框':
                    from appearance_patch import combo_image_area
                    content = style.CommonEnvelope.parse(_rec).content
                    out.update(combo_colors(content))
                    area=combo_image_area(content);ci={};pos=0
                    for side in ('show','drop'):
                        ci[side]=None
                        if area[side]:
                            images=find_pngs(area['images'][pos]);pos+=1
                            if images:
                                fn=asset_filename("%s_%s_%s.png" % (wname,c.get('name'),side))
                                (baseline_dir/fn).write_bytes(images[0]);ci[side]=fn
                    out['comboImages']=ci

            if grouped and _rec is not None and (role := group_member_role(_rec, style)):
                out["_nativeMemberRole"] = role
            controls.append({k: v for k, v in out.items() if v is not None or k in
                             ("text","fill","border","image","bg","color","oddBg","evenBg")})
        return controls

    windows = []
    for w in spec2.get("windows", []):
        wname = w.get("name")
        blob = win_blobs.get(wname)
        controls = convert_controls(w.get("controls", []), blob.controls if blob else [], wname)
        win = {
            "name": wname,
            "nativeWindow": w.get("nativeWindow", {"retainedProperties": {}}),
            "wid": win_ids.get(wname),          # 窗口 id（按钮动作/CAniClick 需要）
            "type": w.get("type") or "标准窗口",
            "size": list(w.get("size") or [1024, 600]),
            "bg": list(w.get("bg") or [243, 246, 250]),
            "public": bool(w.get("public")),
            "child": bool(w.get("child")),
            "childMode": w.get("childMode", 1),
            "controls": controls,
        }
        if w.get("refPublic"):
            ref=w['refPublic']
            if isinstance(ref,int):
                target=next((name for name,native_id in win_ids.items() if native_id==ref),None)
                if target is None:raise ValueError('公共窗口ID没有实际目标：'+str(ref))
                win['refWindow']=target
            else:win['refPublic']=ref
        windows.append(win)

    src = {
        "schema": "mcgs-studio/v2",
        "project": {
            "name": (spec2.get("source") or {}).get("project") if isinstance(spec2.get("source"), dict) else "现有工程",
            "resolution": list((spec2.get("windows") or [{}])[0].get("size") or [1024, 600]),
        },
        "variables": proj_vars or (spec2.get("variables") or []),
        "windows": windows,
        "_meta": {
            "generatedBy": "spec2_to_source.py",
            "spec2Controls": sum(len(w.get("controls", [])) for w in spec2.get("windows", [])),
            "pngExtracted": sum(1 for p in baseline_dir.glob("*.png")),
            "bindings": len(bindings),
        },
    }
    if no_png:
        notes.append("以下 %d 个控件标记有图但未抠到 PNG（可能是矢量图或状态图元数据）：%s"
                     % (len(no_png), "、".join(no_png[:8])))
    from retained_project import capture
    src['project']['nativeProject']=capture(export_dir,src['project']['resolution'])
    from text_policy import normalize
    normalize(src)
    return src, notes


def main() -> int:
    ap = argparse.ArgumentParser(description="spec/2 → 工程JSON v2")
    ap.add_argument("--spec", required=True, help="ctrl_fields 生成的 spec/2 JSON")
    ap.add_argument("--export", required=True, help="inspect 导出目录（抠图片用）")
    ap.add_argument("--out", required=True, help="输出工程 JSON")
    ap.add_argument("--assets", default="", help="素材目录（图片落到其下 _baseline/；默认工程JSON同级 03_素材）")
    ap.add_argument("--project", default="", help="项目根（默认按 out 的位置推断）")
    a = ap.parse_args()

    spec2 = json.loads(Path(a.spec).read_text(encoding="utf-8-sig"))
    out = Path(a.out).resolve()
    project = Path(a.project).resolve() if a.project else PR.find_project(out.parent)
    assets = Path(a.assets).resolve() if a.assets else PR.resolve_in_project(project, "03_素材")

    src, notes = convert(spec2, Path(a.export).resolve(), assets)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(src, ensure_ascii=False, indent=1), encoding="utf-8")

    print(json.dumps({
        "ok": True, "out": str(out), "project": str(project), "assets": str(assets),
        "windows": len(src["windows"]),
        "controls": sum(len(w["controls"]) for w in src["windows"]),
        "images": src["_meta"]["pngExtracted"],
        "bindings": src["_meta"].get("bindings", 0),
        "variables": len(src.get("variables") or []),
        "notes": notes[:20],
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
