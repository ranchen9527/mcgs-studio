"""Regression checks for conflicting aliases, explicit clears and source/native boundaries."""
from copy import deepcopy
from text_preview import update_control, split_unit
from source_contract import normalize,loads,ContractError

def base(control):
    return dict(schema='mcgs-studio/v2',project=dict(name='test',resolution=[800,480]),variables=[],windows=[dict(name='test',controls=[control])])

def check():
    passed=[]
    def good(name,test):
        assert test(),name
        passed.append(name)
    def rejects(name,action):
        try:action()
        except ContractError:passed.append(name);return
        raise AssertionError(name)
    curve = dict(kind='历史曲线', name='新名', _nativeControlName='原名')
    good('retain curve identity through normalization', lambda:
         normalize(base(curve))['windows'][0]['controls'][0]['_nativeControlName'] == '原名')
    rejects('dangling unit label', lambda: normalize(base(dict(kind='输入框',name='输入',unitLabel='已删'))))
    c=dict(kind='标签',name='label',output=dict(enabled=True,type='int',expression='value'),displayVar='value')
    original=base(c);before=deepcopy(original);result=normalize(original);out=result['windows'][0]['controls'][0]
    good('one canonical label representation',lambda:out['showOutput'] is True and out['outputType']=='number' and out['expression']=='value' and 'output' not in out and 'displayVar' not in out)
    precision=dict(kind='标签',showOutput=True,outputType='number',numberFormat=3,maxSignificantDigits=16)
    fixed=normalize(base(dict(precision,naturalDecimal=False)))['windows'][0]['controls'][0]
    good('fixed decimals clear significant digits',lambda:fixed['maxSignificantDigits']==0)
    rejects('invalid significant digits',lambda:normalize(base(dict(precision,maxSignificantDigits=17))))
    for name,value in [('minIntegerDigits',0),('maxSignificantDigits',17),('decimals',7),('naturalDecimal',1)]:
        rejects('input '+name,lambda:normalize(base(dict(kind='输入框',**{name:value}))))
    good('caller unchanged',lambda:original==before)
    good('idempotent',lambda:normalize(result)==result)
    rejects('conflicting label aliases',lambda:normalize(base(dict(c,expression='other'))))
    rejects('explicit empty cannot fall back to old variable',lambda:normalize(base(dict(c,expression=''))))
    rejects('visibility null cannot revive alias',lambda:normalize(base(dict(kind='矩形',visibility=None,visible='value'))))
    clear=normalize(base(dict(kind='标签',showOutput=True,expression='',offText='',onText='',visibility=None,nativeCommon={'flags':262144})))['windows'][0]['controls'][0]
    good('empty text/null/native flags retained',lambda:clear['offText']=='' and clear['expression']=='' and clear['visibility'] is None and clear['nativeCommon']['flags']==262144)
    rejects('invalid manual sample',lambda:normalize(base(dict(kind='输入框',previewSample=12))))
    for kind in ("标签", "输入框"):
        for binding in ("", "v", "12.345678"):
            for text in ("", "设计文本", "12.345678", "0012.300"):
                ctl = dict(kind=kind, showOutput=True, text=text, expression=binding, inputVar=binding,
                           nativeCaption="原生标题", previewSample="旧样值", previewMode="manual")
                for typ, mode in (("switch", 0), ("number", 3), ("number", 1), ("string", 0)):
                    ctl.update(outputType=typ, numberFormat=mode, naturalDecimal=False, decimals=2)
                    update_control(ctl, {"v":dict(type="浮点数", init=255)})
                    assert ctl["text"] == text and ctl["nativeCaption"] == "原生标题"
                ctl.update(previewMode="auto")
                update_control(ctl, {"v":dict(type="字符串", init="ABCD")})
                assert ctl["text"] == text
    passed.append("editor preserves literal text with or without bindings and across formats")
    password = dict(kind="输入框", password=True, text="1234", previewSample="1234")
    update_control(password, {})
    assert password["text"] == password["previewSample"] == "••••"
    for kind in ('输入框','标签'):
        sample=dict(kind=kind,name='value',rect=[0,0,100,30],showOutput=True,expression='v',inputVar='v',
                    text='12.345mL',nativeCaption='原文',previewMode='manual',unit='mL',showUnit=True,
                    decimals=2,naturalDecimal=False,roundHalf=True)
        variables={'v':dict(type='float',init=3.14)}
        update_control(sample,variables)
        good(kind+' literal text',lambda:sample['text']=='12.345mL')
        window=dict(controls=[sample])
        copied=deepcopy(sample)
        copied.update(outputType='string' if kind=='标签' else 'number',previewSample='123',text='123')
        strings={'v':dict(type='字符串',init='123')}
        update_control(copied,strings)
        good(kind+' numeric string hides unit',lambda:copied['text']=='123' and copied['unit']=='mL' and copied['showUnit'])
        try:
            split_unit(dict(controls=[copied]),copied,strings)
        except ValueError as error:
            good(kind+' string split blocked',lambda:'字符串' in str(error) and copied['unit']=='mL')
        else:
            raise AssertionError('string split')
        split_unit(window,sample,variables)
        split_unit(window,sample,variables)
        sample['decimals']=4
        update_control(sample,variables)
        good(kind+' original precision after split',lambda:sample['text']=='12.345' and sample['unit']==''
             and not sample['showUnit'] and len(window['controls'])==2 and window['controls'][1]['text']=='mL')
    color=normalize(base(dict(kind='矩形',fill=False)))['windows'][0]['controls'][0]
    good('legacy false color becomes null',lambda:color['fill'] is None)
    rejects('fractional color rejected',lambda:normalize(base(dict(kind='矩形',fill=[1.5,2,3]))))
    rejects('extra color channel rejected',lambda:normalize(base(dict(kind='矩形',fill=[1,2,3,4]))))
    rejects('duplicate JSON keys rejected',lambda:loads('{"fill":null,"fill":[1,2,3]}'))
    rejects('NaN rejected',lambda:loads('{"value":NaN}'))
    bad=base(dict(kind='标签'));bad['variables']=[dict(name='v',type='invalid')]
    rejects('unknown variable type rejected',lambda:normalize(bad))
    bad=base(dict(kind='标准按钮',actions=[dict(action='set1',target='v')],dataAction=dict(var='other',op='set0')))
    rejects('same action channel collision rejected',lambda:normalize(bad))
    ids=normalize(base(dict(kind='标准按钮',actions=[dict(action='openWindow',target='test',target_id=999)],z=999)))['windows'][0]['controls'][0]
    good('stale IDs removed and z derived',lambda:'target_id' not in ids['actions'][0] and ids['z']==0)
    old=base(dict(kind='标签'));old['schema']='mcgs-studio/1';old['_meta']={'custom':'preserve'}
    rejects('reject non-v2 project schema',lambda:normalize(old))
    animation = dict(kind="动画显示", states=[dict(text="low"), dict(text="high")], levels=[-2.25, 0.5])
    fixed = normalize(base(animation))["windows"][0]["controls"][0]
    good("legacy levels are attached to their state", lambda: "levels" not in fixed and
         [(st["value"], st["text"]) for st in fixed["states"]] == [(-2.25, "low"), (0.5, "high")])
    rejects("float32 duplicate thresholds rejected", lambda:normalize(base(dict(
        kind="动画显示", states=[dict(value=1), dict(value=1+1e-10)]))))
    rejects("bit display must have two states", lambda:normalize(base(dict(
        kind="动画按钮", display_mode="bit", display_bit=0, states=[dict(value=0)]))))
    rejects("animation segment count limited to 50", lambda:normalize(base(dict(
        kind="动画显示", states=[dict(value=i) for i in range(51)]))))
    cyclic = base(dict(kind="标签"))
    cyclic["windows"][0]["refWindow"] = "shared"
    cyclic["windows"].append(dict(name="shared", refWindow="test", controls=[]))
    rejects("public window cycle rejected", lambda:normalize(cyclic))
    for kind in ("动画按钮", "动画显示"):
        control = base(dict(kind=kind, states=[
            dict(value=7.5, text="high", image="high.png"),
            dict(value=-2, text="low", image="low.png"),
            dict(value=0.5, text="mid", image=None),
        ]))
        after = normalize(control)["windows"][0]["controls"][0]["states"]
        good(kind + " sorts whole state objects",
             lambda: [(s["value"], s["text"], s["image"]) for s in after]
             == [(-2, "low", "low.png"), (0.5, "mid", None), (7.5, "high", "high.png")])
    return passed

if __name__=='__main__':
    import json
    print(json.dumps(dict(ok=True,passed=check()),ensure_ascii=False,indent=2))
