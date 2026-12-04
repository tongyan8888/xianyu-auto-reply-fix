"""底价推算、逐轮让价上限、议价随机度。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional


@dataclass(frozen=True)
class ItemPolicy:
    list_price: Optional[Decimal]   # 挂牌价；拿不到时为 None，价格把关不生效
    floor: Optional[Decimal]        # 底价（只给程序用，不进提示词）
    max_rounds: int
    free_shipping: bool
    floor_is_custom: bool           # 底价是逐件填的，还是按账号设置推算的


def derive_floor(list_price: Decimal, max_discount_percent: float, max_discount_amount: float) -> Decimal:
    """没填底价时：底价 = max(售价 × (1 − 百分比), 售价 − 金额)。"""
    by_percent = list_price * (Decimal(1) - Decimal(str(max_discount_percent or 0)) / 100)
    by_amount = list_price - Decimal(str(max_discount_amount or 0))
    return max(by_percent, by_amount, Decimal(0)).quantize(Decimal('0.01'))


def build_policy(list_price: Optional[Decimal], item_setting: Optional[dict], account_settings: dict) -> ItemPolicy:
    item_setting = item_setting or {}
    max_rounds = int(item_setting.get('max_rounds') or account_settings.get('max_bargain_rounds') or 3)
    max_rounds = max(1, max_rounds)
    free_shipping = bool(item_setting.get('free_shipping'))
    custom_floor = item_setting.get('floor_price')
    if custom_floor is not None and custom_floor != '':
        floor = Decimal(str(custom_floor))
        if list_price is not None and floor > list_price:
            floor = list_price
        return ItemPolicy(list_price, floor, max_rounds, free_shipping, True)
    if list_price is None:
        return ItemPolicy(None, None, max_rounds, free_shipping, False)
    floor = derive_floor(list_price, account_settings.get('max_discount_percent', 10),
                         account_settings.get('max_discount_amount', 100))
    return ItemPolicy(list_price, floor, max_rounds, free_shipping, False)


def _ceil_price(value: Decimal, list_price: Decimal) -> Decimal:
    step = 10 if list_price >= 500 else 1
    return Decimal(math.ceil(value / step) * step)


def allowed_price(policy: ItemPolicy, bargain_round: int) -> Optional[Decimal]:
    """第 bargain_round 次砍价时最多让到的价格。逐轮线性放宽，最后一轮才到底价；超过轮数后停在底价。"""
    if policy.list_price is None or policy.floor is None:
        return None
    if bargain_round <= 0:
        return policy.list_price
    r = min(bargain_round, policy.max_rounds)
    gap = policy.list_price - policy.floor
    exact = policy.list_price - gap * r / policy.max_rounds
    price = _ceil_price(exact, policy.list_price)
    price = min(price, policy.list_price)
    # 取整后可能低于底价（底价不是整十时不会，但防一手）
    return max(price, policy.floor)


def bargain_temperature(bargain_round: int) -> float:
    """议价场景随机度，参考 shaxiu：min(0.3 + 轮数 × 0.15, 0.9)。"""
    return min(0.3 + bargain_round * 0.15, 0.9)
