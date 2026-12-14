"""Load the public editor creation policy; callers receive independent copies."""
from pathlib import Path
from copy import deepcopy
import json

def load(root=None):
    root=Path(root) if root is not None else Path(__file__).resolve().parents[1]
    data=json.loads((root/'assets/defaults/editor_defaults.json').read_text(encoding='utf-8'))
    if data.get('schema')!=1 or not isinstance(data.get('kinds'),dict):
        raise ValueError('Unsupported editor defaults schema')
    return deepcopy(data['kinds'])
