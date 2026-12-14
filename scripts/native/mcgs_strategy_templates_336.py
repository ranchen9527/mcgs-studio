# -*- coding: utf-8 -*-
"""内置最小策略模板（336）：用户策略「供调用」+ 对应 CTriggerUser。

来源：标准工程里用户策略节点（CStrategyBlock，名称「策略1」，tail_words[2]=策略ID）
与其 CTriggerUser（trigger_type=3）。序列化后实测可回环。

新建用户策略时：克隆模板 → 改名称/注释/ID → 清编译缓存 → 写回
`Stgy/0` 与 `System/StgyAndTrigger` 两个容器（详见 native_tool.strategy_add）。
"""
import base64

import mcgs_recipe_strategy as st

STRATEGY_USER_B64 = (
    "AQD//wAADgBDU3RyYXRlZ3lCbG9jawEA//8AAAwAQ1N0cmF0ZWd5Um93AQD//wAADQBDU3RyYXRlZ3lDZWxsAQD//wAACwBDU3RneUNvbm5JRgAAAAD//v8AAAD//v8CAQAwAAEA//8AAA0AQ1N0Z3lGdW5jUHJvZwEAAAD//v8EGoEsZwt6j14NAAAAAAAAAAAAAAAAAAH//v8AOAAAAAAAAAD//v8DVntldTEA//7/C5tPdlHWTlZ7ZXUBMAljrpRJe39PKHUAAAAAAAAAAAMAAAABAAAAAAAAAA=="
)
TRIGGER_USER_B64 = (
    "BAAAAAMAAAADAAAA//7/C5tPdlHWTlZ7ZXUBMAljrpRJe39PKHUAAAAAAAAAAAAAAAA="
)


def strategy_user_template():
    """返回一个可 deepcopy 的 CStrategyBlock 模板（「供其他策略、按钮调用」）。"""
    return st.parse_strategy_array(base64.b64decode(STRATEGY_USER_B64))[0]


def trigger_user_template():
    """返回配套的 CTriggerUser（trigger_type=3）模板。"""
    reader = st.Reader(base64.b64decode(TRIGGER_USER_B64))
    fields = st.read_node_fields(reader, "CTriggerUser")
    node = st.Node("CTriggerUser", fields)
    if st.serialize_trigger_payload(node) != base64.b64decode(TRIGGER_USER_B64):
        raise st.FormatError("Trigger template does not round-trip")
    return node
