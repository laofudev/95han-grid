"""用户输入的 ETF 代码规范化。

用户可以只输 6 位代码，也可以带 .SH/.SZ 后缀、sh/sz 前缀，大小写和空格都兼容。
场内 ETF 规则：5 开头在上交所（.SH），1 开头在深交所（.SZ）。
扶摇 ETF 代码表中 1772 只全部符合这条规则，所以后缀写错时按代码首位纠正。
"""
from __future__ import annotations

import re

_CODE_RE = re.compile(r"^(?:(SH|SZ)[.\-:]?)?(\d{6})(?:[.\-:]?(SH|SZ|SS))?$")


def normalize_thscode(raw: str | None) -> str:
    """返回形如 159530.SZ 的代码；无法识别时原样返回去空格大写的输入，交给下游报错。"""
    s = (raw or "").strip().upper().replace(" ", "")
    if not s:
        return s
    m = _CODE_RE.match(s)
    if not m:
        return s
    bare = m.group(2)
    if bare.startswith("5"):
        return f"{bare}.SH"
    if bare.startswith("1"):
        return f"{bare}.SZ"
    suffix = m.group(3) or m.group(1)
    if suffix:
        return f"{bare}.{'SH' if suffix == 'SS' else suffix}"
    return bare
