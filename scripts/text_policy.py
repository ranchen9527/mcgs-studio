"""Project invariants: supported state configuration and explicit SimSun bold."""
TEXT_KINDS={'标签','输入框','标准按钮','动画按钮','动画显示','组合框','百分比填充','报警条'}
ANIMATION_KINDS={'动画按钮','动画显示'}
def normalize(spec):
    if str(spec.get('schema','')).startswith('mcgs-studio/'):
        from source_contract import normalize as canonicalize
        canonical=canonicalize(spec)
        spec.clear();spec.update(canonical)
    from text_preview import update_control
    variables = {item['name']: item for item in spec.get('variables',[]) if item.get('name')}
    def visit(controls):
        for control in controls:
            if control.get('kind') in ('标签','输入框'):
                update_control(control, variables)
            visit(control.get('nativeChildren') or [])
    for win in spec.get('windows',[]):
        visit(win.get('controls',[]))
        for c in win.get('controls',[]):
            # 状态配置仅三类构件具备；加载和保存时删除其它构件的残留配置。
            if c.get('kind') not in ANIMATION_KINDS:
                for key in ('states','levels'):
                    c.pop(key,None)
            if c.get('kind')!='标准按钮':
                for key in ('up','down','sameProps','sameImage'):
                    c.pop(key,None)
            if c.get('kind') in ANIMATION_KINDS:
                for obj in [c]+list(c.get('states') or []):
                    for key in ('border','borderWidth','line_width'):
                        obj.pop(key,None)
                    if obj.get('image'):
                        obj['fill']=None
            if c.get('kind')=='报警条':
                c.pop('borderWidth',None);c.pop('line_width',None)
            if c.get('kind') not in TEXT_KINDS:continue
            c['fontFamily']='宋体';c['bold']=True
            if c['kind']=='标准按钮':
                for side in ('up','down'):
                    st=c.setdefault(side,{})
                    st['fontFamily']='宋体';st['bold']=True
            if c['kind'] in ANIMATION_KINDS:
                for st in c.get('states',[]):
                    st['fontFamily']='宋体';st['bold']=True
    return spec
