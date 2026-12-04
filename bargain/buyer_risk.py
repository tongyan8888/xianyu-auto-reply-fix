"""买家风控第一期：只按聊天行为记分（不调用任何闲鱼接口）。

规则见 买家风控方案/06-最终方案.md 第 2 节：
- 要站外联系/交易、辱骂威胁：直接红
- 报价低于底价 50% 且坚持 ≥2 次：直接红
- 议价轮数用完后继续砍 ≥2 次：+2
- 首次报价低于售价 30% 以上：+1
- 问能不能退、七天无理由：+1
- 累计 ≥3 分红，1–2 分黄
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import List

from bargain.intent import BuyerIntent
from bargain.policy import ItemPolicy

GREEN, YELLOW, RED = 'green', 'yellow', 'red'


@dataclass
class RiskState:
    score: int = 0
    level: str = GREEN
    reasons: List[str] = field(default_factory=list)
    lowball_count: int = 0
    over_limit_count: int = 0
    offer_seen: bool = False
    first_offer_flag: bool = False
    over_limit_flag: bool = False
    refund_flag: bool = False


def _level(state: RiskState, red_score: int) -> str:
    if state.level == RED or state.score >= red_score:
        return RED
    return YELLOW if state.score > 0 else GREEN


def assess(state: RiskState, intent: BuyerIntent, policy: ItemPolicy, bargain_round: int,
           config: dict, message: str = '') -> RiskState:
    """根据这条消息更新记分（原地修改并返回）。bargain_round 为计入本条后的议价次数。"""
    quote = (message or '').strip()[:60]

    def red(reason: str) -> None:
        state.level = RED
        state.reasons.append(f'{reason}：「{quote}」')

    if intent.diversion:
        red('要求站外联系或交易')
    if intent.abuse:
        red('辱骂或威胁')

    if intent.offer is not None and policy.floor is not None:
        if intent.offer < policy.floor * Decimal(str(config['risk_lowball_ratio'])):
            state.lowball_count += 1
            if state.lowball_count >= int(config['risk_lowball_times']):
                red(f'报价远低于底价且坚持 {state.lowball_count} 次')
        if not state.offer_seen:
            state.offer_seen = True
            if (policy.list_price and not state.first_offer_flag
                    and intent.offer < policy.list_price * Decimal(str(config['risk_first_offer_ratio']))):
                state.first_offer_flag = True
                state.score += 1
                state.reasons.append(f'首次报价 {intent.offer.normalize():f} 低于售价 30% 以上：「{quote}」')

    if intent.bargain and bargain_round > policy.max_rounds:
        state.over_limit_count += 1
        if state.over_limit_count >= int(config['risk_over_limit_times']) and not state.over_limit_flag:
            state.over_limit_flag = True
            state.score += 2
            state.reasons.append(f'议价轮数用完后继续砍价 {state.over_limit_count} 次：「{quote}」')

    if intent.refund and not state.refund_flag:
        state.refund_flag = True
        state.score += 1
        state.reasons.append(f'询问退换：「{quote}」')

    state.level = _level(state, int(config['risk_red_score']))
    return state
