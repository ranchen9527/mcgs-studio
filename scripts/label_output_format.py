"""Studio label numeric output policy; independent of the bound variable type."""
FORMAT_KEYS={'numberFormat','naturalDecimal','decimals','minIntegerDigits','maxSignificantDigits','roundHalf'}
def numeric_format(control):
    if not FORMAT_KEYS.intersection(control):return None
    nf=control.get('numberFormat',3)
    if type(nf)is not int or nf not in (0,1,2,3):raise ValueError('标签numberFormat须为0十进制/1十六进制/2二进制/3浮点数')
    digits=control.get('minIntegerDigits',1);decimals=control.get('decimals',2)
    if type(digits)is not int or not 1<=digits<=32:raise ValueError('标签最小整数位须为1..32')
    if nf in (0,3) and digits>16:raise ValueError('十进制/浮点数最小整数位最多16位')
    if nf==1 and digits>8:raise ValueError('十六进制最小整数位最多8位')
    if type(decimals)is not int or not 0<=decimals<=6:raise ValueError('标签固定小数位须为0..6')
    for key in ('naturalDecimal','roundHalf'):
        if key in control and type(control[key])is not bool:raise ValueError('标签'+key+'须为布尔值')
    natural=control.get('naturalDecimal',True) if nf==3 else False
    maximum=control.get('maxSignificantDigits',0)
    if type(maximum) is not int or not 0<=maximum<=16:
        raise ValueError('标签最大有效位数须为0..16的整数')
    # CAniOutput reuses the width slot for two mutually exclusive settings.
    native_digits = maximum if natural else digits
    return dict(fields=[1,0xffffffff if natural else (decimals if nf==3 else 0),native_digits,0],
                numeric_format=dict(format=0xffffffff if nf==3 else nf,round_half=int(nf==3 and not natural and control.get('roundHalf',True))))

def decode_numeric_format(radix, decimals, width, rounding):
    floating = radix == 0xffffffff
    natural = floating and decimals == 0xffffffff
    return dict(numberFormat=3 if floating else radix,
                naturalDecimal=natural, decimals=2 if natural else decimals,
                minIntegerDigits=1 if natural else width,
                maxSignificantDigits=width if natural else 0,
                roundHalf=bool(rounding))

def output_fields(control):
    ot=control.get('outputType') or 'number'
    if ot=='number':
        configured=numeric_format(control)
        if configured:return configured['fields']
    return {'number':[1,0xffffffff,0,0],'int':[1,0xffffffff,0,0],'float':[1,0xffffffff,0,0],
            'switch':[0,2,1,0],'string':[2,2,1,0]}[ot]
