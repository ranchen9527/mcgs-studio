"""Lexical reference discovery for vendor source expressions, never an evaluator."""
import re
KEYWORDS={'AND','OR','NOT','TRUE','FALSE','MOD','DIV','SHL','SHR','IF','THEN','ELSE'}
def references(source):
    clean=re.sub(r'"[^"\n]*"|\'[^\'\n]*\'', ' ', str(source or ''))
    clean=re.sub(r'\b\d+(?:\.\d*)?(?:[eE][+-]?\d+)?\b',' ',clean)
    found=[]
    for match in re.finditer(r'\$?[A-Za-z_\u3400-\u9fff][A-Za-z0-9_\u3400-\u9fff]*',clean):
        name=match.group()
        if name.startswith('$') or name.upper() in KEYWORDS or re.match(r'\s*\(',clean[match.end():]):continue
        if name not in found:found.append(name)
    return found
