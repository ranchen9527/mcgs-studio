"""Offline native checks for complex source expressions and mixed label features."""
from pathlib import Path
import json,sys
S=Path(__file__).resolve().parents[1];sys.path[:0]=[str(S/'scripts/native'),str(S/'scripts/converter')]
from 原生界面样式 import CommonEnvelope
from label_create import build_control,build_label
from control_patch import edit
from intrinsic_properties import slider_visibility,alarm_properties,numeric_cache
from convert import build_edits

def run():
    passed=[];expr='(value >= 2) AND (other < 10.5)'
    from label_create import T, RECORD_ONLY, rename_control, verify_control_name, self_name_slot
    for key in T.CONTROL_MODULES:
        if key in RECORD_ONLY:
            continue
        for name in ('甲', '自定义_第二个'):
            cm = CommonEnvelope.parse(build_control(key, name))
            assert cm.name.value == name
            verify_control_name(cm)
    for key in ('0x502e', '0x5033'):
        cm = CommonEnvelope.parse(build_control(key, '测试名称'))
        assert self_name_slot(cm)[2] == cm.name.value
        original = cm.to_record().payload
        cm.name.value = '旧工程改名'
        try:
            verify_control_name(cm)
        except ValueError:
            pass
        else:
            raise AssertionError('内部引用不匹配却通过核验')
        changed = rename_control(cm, '长' * 256)
        assert self_name_slot(changed)[2] == '长' * 256
        assert rename_control(changed, '测试名称').to_record().payload == original
    from types import SimpleNamespace
    from convert_incremental import align_names
    archive = SimpleNamespace(controls=[build_control('0x5033', '甲'), build_control('0x5033', '乙')])
    before = [dict(name=n, kind='存盘浏览') for n in ('甲', '乙')]
    current = [dict(old, name=new, _nativeControlName=old['name'])
               for old, new in zip(before, ('乙', '甲'))]
    align_names(dict(name='窗口', controls=current), archive, before)
    assert [c['name'] for c in before] == ['乙', '甲']
    for rec, name in zip(archive.controls, ('乙', '甲')):
        cm = CommonEnvelope.parse(rec)
        assert self_name_slot(cm)[2] == cm.name.value == name
    passed.append('custom names, stale self references and reversible CString length changes')
    label=build_label('sample',features={'output':{'expression':'value + other * 2'},'visible':{'expression':'value > 0'}})
    before=CommonEnvelope.parse(label)
    for _ in range(2):
        label=edit(label,{'visibility':{'expression':expr,'mode':1},'label_output':{'expression':'value + other * 2','fields':[1,0xffffffff,0,0]}})
        result=CommonEnvelope.parse(label)
        assert result.name.value=='sample' and len(result.animations)==2
        assert result.metadata.to_bytes()==before.metadata.to_bytes() and result.content==before.content
        assert {x['class_name']:x['expression'] for x in result.animations}=={'CAniOutput':'value + other * 2','CAniVisible':expr}
    passed.append('combined label output and visibility preserve name, metadata and body')
    variables={'value':{'id':42,'kind':1},'other':{'id':43,'kind':2}}
    assert numeric_cache('value',variables) and numeric_cache(expr,variables)==b''
    for kind, read in (("0x5031", slider_visibility), ("0x503d:AlarmScrollBar", alarm_properties)):
        record = build_control(kind, "Synthetic")
        changed = edit(record, {"visibility": {"expression": expr, "mode": 1}}, variables)
        actual = read(changed)
        assert actual["expression"] == expr and actual["mode"] == 1
        assert CommonEnvelope.parse(changed).name.value == "Synthetic"
    passed.append('compound visibility retains source and invalidates stale compiled cache')
    assert build_edits({'kind':'组合框','comboImages':None},None,[],'sample','组合框',{})['combo_bg']=={'show':0,'drop':0}
    passed.append('full creation explicitly clears absent combo background images')
    import convert,struct
    from mcs_input_text import InputRecord,InputMetadata,unit_slot
    from unittest.mock import patch
    control = build_control("0x5025","Input")
    with patch.dict(convert.VARIABLE_KINDS,{"other":"浮点数","value":"整数","title":"字符串"}):
        for natural,widths,places in ((True,range(17),2),(False,range(1,17),6)):
            for width in widths:
                ctl=dict(kind="输入框",inputVar="other",naturalDecimal=natural,
                         maxSignificantDigits=width if natural else 0,
                         minIntegerDigits=1 if natural else width,decimals=places)
                changes=build_edits(ctl,None,[],"sample","输入框",{})
                out=edit(control,changes,variables)
                q=InputRecord.parse(CommonEnvelope.parse(out).project_without_animations())
                offset=unit_slot(q.appearance,20)[1]+8
                assert struct.unpack_from("<2I",q.appearance,offset)==(width,0xffffffff if natural else places)
                assert InputMetadata.parse(q.common.metadata,q.appearance).properties.value==q.appearance
        for name in ("value","title"):
            changes=build_edits(dict(ctl,inputVar=name),None,[],"sample","输入框",{})
            assert not set(changes)&{"input_digits","natural_decimal","decimals","round_half"}
    passed.append("input floating precision, mirrored appearance and variable type gating")
    from label_output_format import numeric_format
    record = build_label("Numeric", caption="Example")
    from mcp_sync import label_native
    for radix, natural, digits, fractional, rounding, expected in (
        (0, False, 1, 0, False, [1,0,1,0]),
        (1, False, 2, 0, False, [1,0,2,0]),
        (2, False, 3, 0, False, [1,0,3,0]),
        (3, True, 1, 0, False, [1,0xffffffff,0,0]),
        (3, False, 1, 2, True, [1,2,1,0]),
        (3, False, 1, 2, False, [1,2,1,0]),
        (3, False, 1, 6, True, [1,6,1,0]),
    ):
        control = dict(kind="标签", showOutput=True, expression="value", outputType="number",
                       numberFormat=radix, naturalDecimal=natural, minIntegerDigits=digits,
                       decimals=fractional, roundHalf=rounding)
        plan = build_edits(control, None, [], "sample", "标签", {})
        after = edit(record, plan)
        output = CommonEnvelope.parse(after).animations[0]
        assert output["fields"] == expected and output["expression"] == "value"
        cfg = label_native(after)
        assert cfg.get("numberFormat", 3) == radix
        assert cfg.get("roundHalf", False) == rounding
    passed.append("seven synthetic numeric format cases")
    record=build_label('empty',caption='Static text')
    changed=edit(record,{'label_output':{'enabled':True,'expression':'','fields':[1,0xffffffff,0,0]}})
    assert len(CommonEnvelope.parse(changed).animations)==1
    assert CommonEnvelope.parse(changed).animations[0]['expression']==''
    passed.append('enabled empty label output retains native configuration and static caption')
    from mcp_sync import control_edits, label_native, label_source
    path=['control','sample','empty','output']
    for settings in (dict(outputType='number',numberFormat=3,naturalDecimal=True),
                     dict(outputType='number',numberFormat=3,naturalDecimal=False,decimals=1),
                     dict(outputType='string'),dict(outputType='switch',offText='',onText='On')):
        source=dict(showOutput=True,expression='',**settings)
        value=label_source(source)
        assert value and value['expression']==''
        changes=control_edits([dict(path=path,json=value)])['sample','empty']
        enabled=edit(record,changes)
        assert label_native(enabled)==value
        source['showOutput']=False
        assert label_source(source) is None
        changes=control_edits([dict(path=path,json=None)])['sample','empty']
        assert label_native(edit(enabled,changes)) is None
    passed.append('sync distinguishes enabled blank output from disabled across formats and types')
    for typ, fields in (("switch", [0,2,1,0]), ("string", [2,2,1,0]), ("number", [1,0xffffffff,0,0])):
        ctl = dict(kind="标签", showOutput=True, outputType=typ, expression="")
        result = edit(record, build_edits(ctl, None, [], "sample", "标签", {}))
        output = next(a for a in CommonEnvelope.parse(result).animations if a["class_name"] == "CAniOutput")
        assert output["fields"] == fields and output["expression"] == ""
        assert label_native(result) == label_source(ctl)
    passed.append("native blank-expression defaults for switch, string and natural decimal")
    for expression in ("", "value"):
        ctl = dict(kind="标签", showOutput=True, outputType="number", expression=expression,
                   numberFormat=3, naturalDecimal=True, minIntegerDigits=1, roundHalf=True)
        changes = build_edits(ctl, None, [], "sample", "标签", {})
        assert changes["label_output"]["fields"] == [1,0xffffffff,0,0]
        changes["label_output"]["fields"][2] = 1
        wrong = edit(record, changes)
        desired = label_source(ctl)
        assert label_native(wrong) != desired
        repaired = edit(wrong, control_edits([dict(path=path,json=desired)])["sample","empty"])
        assert label_native(repaired) == desired
        assert CommonEnvelope.parse(repaired).animations[0]["fields"] == [1,0xffffffff,0,0]
        assert sum(a!=b for a,b in zip(wrong.payload, repaired.payload)) == 1
        assert len(wrong.payload) == len(repaired.payload)
        assert numeric_format(dict(ctl,minIntegerDigits=3))["fields"][2] == 0
        for maximum in range(17):
            custom = dict(ctl, maxSignificantDigits=maximum)
            desired = label_source(custom)
            assert desired["maxSignificantDigits"] == maximum
            patch = control_edits([dict(path=path,json=desired)])["sample","empty"]
            modified = edit(repaired,patch)
            assert label_native(modified) == desired
            assert CommonEnvelope.parse(modified).animations[0]["fields"] == [1,0xffffffff,maximum,0]
            fixed = dict(custom,naturalDecimal=False,decimals=2,minIntegerDigits=3)
            assert numeric_format(fixed)["fields"] == [1,2,3,0]
            assert label_source(fixed)["maxSignificantDigits"] == 0
        for minimum in range(1,17):
            for places in (0,2,6):
                fixed = dict(ctl,naturalDecimal=False,minIntegerDigits=minimum,decimals=places)
                desired = label_source(fixed)
                patch = control_edits([dict(path=path,json=desired)])["sample","empty"]
                modified = edit(repaired,patch)
                assert label_native(modified) == desired
                assert CommonEnvelope.parse(modified).animations[0]["fields"] == [1,places,minimum,0]
        for invalid in (-1,17,2.5,True,"6",None):
            try:
                numeric_format(dict(ctl,maxSignificantDigits=invalid))
            except ValueError:
                continue
            raise AssertionError(invalid)
        assert numeric_format(dict(ctl,naturalDecimal=False,decimals=2))["fields"] == [1,2,1,0]
    passed.append("natural decimal default width repaired with and without a binding")
    for radix, retained in ((0,3),(1,1),(2,1)):
        ctl = dict(kind="标签", showOutput=True, outputType="number", expression="", numberFormat=radix)
        changes = build_edits(ctl, None, [], "sample", "标签", {})
        changes["label_output"]["fields"][1] = retained
        native = edit(record, changes)
        assert label_native(native) == label_source(ctl)
        assert label_native(native) != label_source(dict(ctl, numberFormat=(radix+1)%3))
    passed.append("retained fractional digits do not cause integer output conflicts")
    long_expression=' + '.join(['value']*80)
    changed=edit(record,{'label_output':{'enabled':True,'expression':long_expression,'fields':[1,0xffffffff,0,0]}})
    assert CommonEnvelope.parse(changed).animations[0]['expression']==long_expression
    from expression_source import references
    assert references('Abs(value) + other AND $Year > 2e3')==['value','other']
    passed.append('long complex output uses native CString lengths; functions and constants are not variable names')
    return passed
if __name__=='__main__':print(json.dumps({'ok':True,'passed':run()},ensure_ascii=False,indent=2))
