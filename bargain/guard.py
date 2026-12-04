"""AI 回复发出前的检查：防导流（整句替换）→ 超范围承诺 → 包邮 → 底价。

拦下时返回替换话术和原因，由调用方转人工。只做文本判断，不访问数据库。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional

from bargain.policy import ItemPolicy
from bargain.prices import extract_our_prices

_SENTENCE = re.compile(r'[^。！？!?；;\n]+[。！？!?；;\n]*')
_NEGATION = re.compile(r'(?:不|没|非|别|无法|不能|不支持|没有|不会|不提供)[^，,。]{0,2}$')
_FREE_SHIPPING = re.compile(r'包邮|免运费|运费我出|邮费我出|我出运费|我出邮费|不要运费|免邮')


@dataclass
class GuardResult:
    reply: str
    blocked: Optional[str] = None     # floor / shipping / promise；None 表示放行
    detail: str = ''
    diversion_replaced: bool = False


def _normalize(text: str) -> str:
    """去掉拆字常用的空格、点、横线，统一小写，用于关键词匹配。"""
    return re.sub(r'[\s\.\-_·*、|/]+', '', text).lower()


def filter_diversion(reply: str, keywords: Iterable[str], replacement: str) -> tuple[str, bool]:
    """含站外联系方式的句子整句替换；同一回复只保留一句替换语。"""
    words = [_normalize(k) for k in keywords if k]
    out: List[str] = []
    replaced = False
    for sentence in _SENTENCE.findall(reply) or [reply]:
        norm = _normalize(sentence)
        hit = any(w and w in norm for w in words) or re.search(r'1[3-9]\d{9}|https?://', norm)
        if hit:
            if not replaced:
                out.append(replacement)
            replaced = True
        else:
            out.append(sentence)
    return ''.join(out).strip() or replacement, replaced


def _affirmed(text: str, pattern: re.Pattern) -> Optional[str]:
    """匹配且前面没有否定词时返回命中的词。"""
    for m in pattern.finditer(text):
        if not _NEGATION.search(text[max(0, m.start() - 6):m.start()]):
            return m.group(0)
    return None


def find_promise(reply: str, keywords: Iterable[str]) -> Optional[str]:
    words = [re.escape(k) for k in keywords if k]
    if not words:
        return None
    return _affirmed(reply, re.compile('|'.join(words), re.IGNORECASE))


def promises_free_shipping(reply: str) -> bool:
    for m in _FREE_SHIPPING.finditer(reply):
        if reply[m.end():m.end() + 1] in ('吗', '么', '嘛', '不'):
            continue  # "包邮吗"是反问，"包邮不了"是拒绝
        if _NEGATION.search(reply[max(0, m.start() - 6):m.start()]):
            continue
        return True
    return False


def below_floor(reply: str, policy: ItemPolicy) -> List:
    if policy.floor is None:
        return []
    return [p for p in extract_our_prices(reply, policy.list_price) if p < policy.floor]


def check_reply(reply: str, policy: ItemPolicy, config: dict) -> GuardResult:
    text, replaced = filter_diversion(reply, config['diversion_keywords'], config['diversion_replacement'])
    result = GuardResult(reply=text, diversion_replaced=replaced)

    promise = find_promise(text, config['promise_keywords'])
    if promise:
        return GuardResult(config['promise_refusal'], 'promise', f'回复含承诺词「{promise}」：{text}', replaced)

    if not policy.free_shipping and promises_free_shipping(text):
        return GuardResult(config['shipping_refusal'], 'shipping', f'商品不包邮，回复却答应包邮：{text}', replaced)

    low = below_floor(text, policy)
    if low:
        prices = '、'.join(format(p.normalize(), 'f') for p in low)
        return GuardResult(config['floor_refusal'], 'floor', f'回复报价 {prices} 低于底价：{text}', replaced)
    return result


def is_fallback(reply: str, phrases: Iterable[str]) -> bool:
    return any(p and p in reply for p in phrases)
