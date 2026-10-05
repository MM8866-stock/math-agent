"""单价字符串解析的黄金向量生成器。

用法：`backend/.venv/bin/python tools/migration_parity/fixtures/build_price_parsing.py > \
backend-java/src/test/resources/price-parsing.json`

覆盖 `parse_price` 与 `format_price` 的往返：单价是十进制字符串（元 / 百万 token），
库里存微元。两侧的边界（几位整数、几位小数、上限、前导零、科学计数）都要逐值对齐 ——
单价的四舍五入方向错了，费用页就会给出错误金额。
"""

import json
import sys

sys.path.insert(0, 'backend')

from app.services.settings.usage_accounting import format_price, parse_price  # noqa: E402

VALUES = [
    None, '', '   ', '0', '0.0', '0.000000', '1', '1.5', '0.000001', '0.0000001',
    '1000', '1000.000000', '1000.000001', '1000.1', '9999', '10000',
    '01', '00.5', '1.', '.5', '-1', '+1', '1e3', '1E3', ' 1.5 ', '1.123456',
    '1.1234567', '0.1', '0.01', '0.001', '0.0001', '0.00001', '123.456789',
    '1000.0000000', 'abc', '1,5', '1.5.5', '１', '1.5\n',
]


def outcome(call):
    """跑一次并返回 {'ok': 结果} 或 {'error': True}。"""
    try:
        return {'ok': call()}
    except Exception:
        return {'error': True}


cases = []
for value in VALUES:
    parsed = outcome(lambda v=value: parse_price(v))
    entry = dict(input=value, parsed=parsed)
    # 解析成功时同时给出格式化回显，验证两个方向的往返。
    if 'ok' in parsed:
        entry['formatted'] = outcome(lambda v=value: format_price(parse_price(v)))
    cases.append(entry)

json.dump({'cases': cases}, sys.stdout, ensure_ascii=False, indent=2, sort_keys=False)
sys.stdout.write('\n')
