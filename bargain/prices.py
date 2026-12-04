"""从聊天文本里提取金额。

只做文本解析，不访问数据库。两个入口：
- extract_amounts：找出文本里所有"像价格"的金额（含让价、折扣换算出的实际价）。
- extract_our_prices：卖家回复里我方报出/答应的价格，排除"60 不行哦"这类引用买家报价后拒绝的金额。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import List, Optional

CN_DIGITS = {'零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '俩': 2, '三': 3, '四': 4,
             '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
CN_UNITS = {'十': 10, '百': 100, '千': 1000, '万': 10000}

_CN = r'[零〇一二两俩三四五六七八九十百千万]+'
_ARABIC = r'\d+(?:\.\d+)?'
# 2千5、2.5k、1w2、3k
_MIXED = r'\d+(?:\.\d+)?\s*[千kK万wW]\s*\d?(?![\d.])'

_AMOUNT = re.compile(rf'(?P<num>{_MIXED}|{_ARABIC}|{_CN})')

# 紧跟在数字后面、说明它不是价格的单位
_NON_PRICE_SUFFIX = re.compile(
    r'^\s*(?:%|％|g\b|gb|G|GB|T\b|TB|tb|天|年|月|日|号|个|次|小时|分钟|秒|寸|英寸|mm|cm|W\b|mAh|mah|岁|斤|公斤|kg|'
    r'公里|km|楼|台|件|张|条|代|核|位|帧|Hz|hz|nm|P\b|p\b|成新|成(?!交)|新|点|周|遍|分|层|人|部|款|色|种|串|'
    r'屏|视频|像素|分辨率|画质|高清|显示器|[a-zA-Z])'
)
# 紧挨在数字前面、说明它不是价格的词
_NON_PRICE_PREFIX = re.compile(
    r'(?:健康|电池|电量|循环|容量|内存|存储|运存|版本|系统|型号|尺寸|屏幕|第|运费|邮费|快递费|保价费|差价|定金|押金|'
    r'加|再加|多加|补|[a-zA-Z]|iPhone|iphone|ios|iOS|编号|尾号|单号|电话|手机号)\s*$'
)
# 明确是价格的前后缀
_PRICE_PREFIX = re.compile(r'[¥￥]\s*$')
_PRICE_SUFFIX = re.compile(r'^\s*(?:元|块|rmb|RMB|米)')
# 让价：便宜100、少50块、减20、优惠30、让50、降100
_DISCOUNT_PREFIX = re.compile(r'(?:便宜|(?<![最至多])少|减|优惠|让|降|抹掉|抹)(?:了|个|你)?\s*$')
# 折扣：9折、95折、打个9折
_ZHE_SUFFIX = re.compile(r'^\s*折')
# 引用买家报价后拒绝：60不行、2000的话做不了、你说的80……
_REJECT_AFTER = re.compile(
    r'^[^，,。.!！?？；;\n]{0,6}?(?:不行|不可以|不能|不了|太低|做不到|出不了|卖不了|不卖|不出|没法|肯定不|不太行|不可能|有点低|低了|亏)'
)
_QUOTED_BEFORE = re.compile(r'(?:你说的|您说的|你出的|您出的|你给的|您给的|你报的|您报的|你的)\s*$')

_TWO = Decimal('0.01')


@dataclass(frozen=True)
class Amount:
    value: Decimal          # 换算后的实际价格
    raw: str                # 原文片段
    start: int
    explicit: bool          # 带了 元/块/¥ 这类明确价格标记
    kind: str               # price / discount / zhe


def parse_cn_number(text: str) -> Optional[Decimal]:
    """中文数字转数值，支持口语省略：两千五=2500、三百五=350、一万二=12000。"""
    if not text:
        return None
    total = 0
    section = 0
    digit: Optional[int] = None
    last_unit = 1
    for ch in text:
        if ch in CN_DIGITS:
            digit = CN_DIGITS[ch]
        elif ch in CN_UNITS:
            unit = CN_UNITS[ch]
            if unit == 10000:
                section = (section + (digit or 0)) * unit
                total += section
                section = 0
            else:
                section += (1 if digit is None else digit) * unit
            digit = None
            last_unit = unit
        else:
            return None
    if digit is not None:
        # 结尾单独一个数字：上一个单位≥百时按口语省略处理（两千五 → 2500）
        if last_unit >= 100 and len(text) >= 2 and text[-2] in CN_UNITS:
            section += digit * (last_unit // 10)
        else:
            section += digit
    value = total + section
    return Decimal(value)


def _parse_mixed(text: str) -> Optional[Decimal]:
    m = re.fullmatch(r'(\d+(?:\.\d+)?)\s*([千kK万wW])\s*(\d?)', text)
    if not m:
        return None
    base = Decimal(m.group(1))
    unit = Decimal(1000) if m.group(2) in '千kK' else Decimal(10000)
    value = base * unit
    if m.group(3):
        value += Decimal(m.group(3)) * unit / 10
    return value


def _parse_number(token: str) -> Optional[Decimal]:
    token = token.strip()
    if re.fullmatch(_ARABIC, token):
        return Decimal(token)
    if re.search(r'[千kK万wW]', token) and re.match(r'\d', token):
        return _parse_mixed(token)
    return parse_cn_number(token)


def _round(value: Decimal) -> Decimal:
    return value.quantize(_TWO, rounding=ROUND_HALF_UP)


def extract_amounts(text: str, list_price: Optional[Decimal] = None) -> List[Amount]:
    """找出文本里所有像价格的金额。

    list_price 用于把"便宜100""9折"换算成实际成交价；不传时这类说法被忽略。
    """
    if not text:
        return []
    results: List[Amount] = []
    for m in _AMOUNT.finditer(text):
        token = m.group('num')
        start, end = m.start(), m.end()
        # 单个中文字符的数字（"一下""一点""两个"）几乎都不是价格
        if re.fullmatch(_CN, token):
            # 中文数字须同时有数字和单位（八十、两千五）；"一下""百分百""千万别"都不算
            if not re.search(r'[一二两俩三四五六七八九]', token) or not re.search(r'[十百千万]', token):
                continue
        before = text[max(0, start - 8):start]
        after = text[end:end + 6]
        # 数字粘在字母/数字串里（iPhone14、A15）
        if start > 0 and re.match(r'[A-Za-z]', text[start - 1]):
            continue
        value = _parse_number(token)
        if value is None:
            continue
        explicit = bool(_PRICE_PREFIX.search(before) or _PRICE_SUFFIX.match(after))
        if _ZHE_SUFFIX.match(after):
            if list_price is None:
                continue
            rate = value / (10 if value < 10 else 100)
            if not (Decimal('0.1') <= rate < 1):
                continue
            results.append(Amount(_round(list_price * rate), token, start, True, 'zhe'))
            continue
        if not explicit and _NON_PRICE_SUFFIX.match(after):
            continue
        if _DISCOUNT_PREFIX.search(before):
            if list_price is None:
                continue
            results.append(Amount(_round(list_price - value), token, start, True, 'discount'))
            continue
        if _NON_PRICE_PREFIX.search(before):
            continue
        if value <= 0:
            continue
        results.append(Amount(_round(value), token, start, explicit, 'price'))
    return results


_THRESHOLD_BEFORE = re.compile(r'(?:低于|少于|不到|小于)\s*$')
_THRESHOLD_AFTER = re.compile(r'^\s*(?:元|块)?\s*(?:以下|以内|之下)')


def _is_quoted_rejection(text: str, amount: Amount) -> bool:
    end = amount.start + len(amount.raw)
    # "低于2400不卖""2400以下不出"是在说底线，2400 仍算我方价格
    if _THRESHOLD_BEFORE.search(text[max(0, amount.start - 4):amount.start]) or _THRESHOLD_AFTER.match(text[end:end + 6]):
        return False
    if _REJECT_AFTER.match(text[end:end + 14]):
        return True
    return bool(_QUOTED_BEFORE.search(text[max(0, amount.start - 6):amount.start]))


def extract_our_prices(reply: str, list_price: Optional[Decimal] = None) -> List[Decimal]:
    """卖家回复里我方报出/答应的价格（已排除引用买家报价后拒绝的）。"""
    return [a.value for a in extract_amounts(reply, list_price) if not _is_quoted_rejection(reply, a)]


def to_decimal(value: object) -> Optional[Decimal]:
    """商品价格字段转 Decimal；"2699.00""¥2699""2699元"都可以。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
    else:
        m = re.search(r'\d+(?:\.\d+)?', str(value).replace(',', ''))
        if not m:
            return None
        number = Decimal(m.group(0))
    return number if number > 0 else None
