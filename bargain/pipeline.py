"""把议价计数、提示词状态、回复把关、买家风控、转人工串起来，供 ai_reply_engine 调用。

用法（都在 generate_reply 的会话锁里）：
    turn = pipeline.before_ai(...)
    if turn.skip_ai: 发 turn.fixed_reply（可能为 None），不调大模型
    else: 调大模型（提示词加 turn.prompt_state，随机度 turn.temperature，联网 turn.enable_search）
          reply = pipeline.after_ai(turn, reply)
回复发出后由调用方执行 apply_pending_handoff，把这个买家+商品的 AI 暂停。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Dict, Optional, Tuple

from loguru import logger

from bargain.buyer_risk import RED, YELLOW, RiskState, assess
from bargain.config import refund_reply
from bargain.guard import check_reply, is_fallback
from bargain.intent import BuyerIntent, classify
from bargain.policy import (ItemPolicy, allowed_price, bargain_temperature, build_policy, hold_accept_price,
                            is_hold_round)
from bargain.prices import to_decimal
from bargain.store import BargainStore

Notifier = Callable[[str, str, str], Any]   # (cookie_id, title, message)

DEFAULT_TEMPERATURE = 0.7
ORDER_ACK = '好的，稍等我马上来处理哈'


@dataclass
class Turn:
    cookie_id: str
    chat_id: str
    buyer_id: str
    buyer_name: str
    item_id: str
    item_title: str
    message: str
    policy: ItemPolicy
    config: Dict[str, Any]
    intent: BuyerIntent
    rounds: int
    risk: RiskState
    prompt_state: str = ''
    temperature: float = DEFAULT_TEMPERATURE
    enable_search: bool = False
    skip_ai: bool = False
    fixed_reply: Optional[str] = None
    handoff_reason: Optional[str] = None
    notes: list = field(default_factory=list)


def _fmt(value: Optional[Decimal]) -> str:
    if value is None:
        return '未知'
    return format(value.normalize(), 'f')


def _prompt_state(turn: Turn) -> str:
    p = turn.policy
    lines = ['## 议价状态（程序计算，必须严格遵守）']
    lines.append(f"- 买家这条消息{'是' if turn.intent.bargain else '不是'}在砍价；本商品已议价 {turn.rounds} 次，最多 {p.max_rounds} 次")
    if p.list_price is None or p.floor is None:
        lines.append('- 商品价格未知：不要报价、不要让价；买家砍价就说需要确认一下')
    else:
        allowed = allowed_price(p, turn.rounds)
        if turn.rounds > p.max_rounds:
            lines.append(f'- 议价次数已用完：礼貌但坚定地坚持 {_fmt(allowed)} 元，不再让价，语气诚恳带点无奈（比如真的是最低了，再少就亏了）')
        elif turn.intent.bargain and is_hold_round(p, turn.rounds):
            lines.append(f'- 本轮先不让价，坚持挂牌价 {_fmt(p.list_price)} 元，不要报任何更低的价格。'
                         '语气可怜一点、真诚一点，诉诉苦：比如价格已经挂得很实在了、东西自己用着挺爱惜舍不得、'
                         '真心想给它找个好买家；每次换个说法，不要重复同一句')
            lines.append(f'- 例外：买家报价不低于 {_fmt(hold_accept_price(p))} 元，可以爽快答应')
        elif turn.intent.bargain:
            lines.append('- 让价时语气带点心疼和无奈（比如"咬咬牙给您让一点"），显得让得不容易')
            lines.append(f'- 本轮最多可让到 {_fmt(allowed)} 元。买家报价不低于这个数可以答应；低于就婉拒，报 {_fmt(allowed)} 元或更高')
        else:
            lines.append(f'- 目前可接受的成交价是 {_fmt(allowed)} 元；买家没在砍价时不要主动降价，问价就报挂牌价 {_fmt(p.list_price)} 元')
        lines.append('- 只能说出上面给的价格，不要自己算更低的价，不要提"底价"二字')
    lines.append(f"- 运费：本商品{'包邮' if p.free_shipping else '不包邮，不要答应包邮或送东西'}")
    if turn.intent.refund:
        lines.append(f'- 买家问到退换：明确回答"{refund_reply(turn.config)}"，不要含糊答应')
    lines.append('- 只在闲鱼上沟通交易，不提供任何站外联系方式')
    return '\n'.join(lines)


class BargainPipeline:
    def __init__(self, database, notifier: Optional[Notifier] = None):
        self.db = database
        self.store = BargainStore(database)
        self.notifier = notifier
        self._pending: Dict[Tuple[str, str, str], Tuple[str, int]] = {}
        self._pending_lock = threading.Lock()

    # ---- 主流程 ----
    def before_ai(self, *, cookie_id: str, chat_id: str, buyer_id: str, buyer_name: str, item_id: str,
                  message: str, item_info: dict, settings: dict) -> Turn:
        list_price = to_decimal(item_info.get('price'))
        policy = build_policy(list_price, self.store.get_item_setting(cookie_id, item_id), settings)
        config = self.store.get_config(cookie_id)
        intent = classify(message, policy.list_price)
        rounds = self.store.get_rounds(cookie_id, chat_id, item_id)
        if intent.bargain:
            rounds = self.store.increment_rounds(cookie_id, chat_id, item_id)

        risk = self.store.get_risk(cookie_id, buyer_id, item_id)
        was_red = risk.level == RED
        if config['risk_enabled']:
            assess(risk, intent, policy, rounds, config, message)
            self.store.save_risk(cookie_id, buyer_id, item_id, risk)

        turn = Turn(cookie_id, chat_id, buyer_id, buyer_name, item_id, str(item_info.get('title') or ''),
                    message, policy, config, intent, rounds, risk)

        if config['risk_enabled'] and risk.level == RED:
            turn.skip_ai = True
            if not was_red:
                self._mark_red(turn)
            return turn

        if intent.order:
            turn.skip_ai = True
            turn.fixed_reply = ORDER_ACK
            self._handoff(turn, '买家要拍下/已下单/已付款', pause_now=False)
            return turn

        turn.prompt_state = _prompt_state(turn)
        if intent.bargain:
            turn.temperature = bargain_temperature(rounds)
        base_url = str(settings.get('base_url') or '')
        turn.enable_search = intent.tech and not intent.bargain and 'dashscope' in base_url
        return turn

    def after_ai(self, turn: Turn, reply: str) -> str:
        result = check_reply(reply, turn.policy, turn.config)
        if result.diversion_replaced:
            logger.warning(f'【{turn.cookie_id}】AI回复含站外联系方式，已整句替换: {reply}')
        if result.blocked:
            logger.warning(f'【{turn.cookie_id}】AI回复被拦截({result.blocked}): {result.detail}')
            reason = {'floor': '回复报价低于底价，已拦下', 'shipping': '回复答应包邮，已拦下',
                      'promise': '回复含超范围承诺，已拦下'}[result.blocked]
            turn.notes.append(f'AI原回复：{reply}')
            self._handoff(turn, reason, pause_now=False)
        elif is_fallback(result.reply, turn.config['fallback_phrases']):
            self._handoff(turn, 'AI答不了，回了兜底话术', pause_now=False)
        return result.reply

    # ---- 转人工 ----
    def apply_pending_handoff(self, cookie_id: str, buyer_id: str, item_id: str) -> bool:
        key = (str(cookie_id), str(buyer_id), str(item_id))
        with self._pending_lock:
            pending = self._pending.pop(key, None)
        if not pending:
            return False
        self._pause(cookie_id, buyer_id, item_id, pending[1])
        return True

    def _pause(self, cookie_id: str, buyer_id: str, item_id: str, minutes: int) -> None:
        from utils.ai_pause import AIPauseStore
        try:
            AIPauseStore(self.db).pause(cookie_id, buyer_id, item_id, minutes)
        except ValueError as e:
            logger.warning(f'【{cookie_id}】转人工暂停AI失败: {e}')

    def _handoff(self, turn: Turn, reason: str, *, pause_now: bool) -> None:
        minutes = int(turn.config['handoff_pause_minutes'])
        turn.handoff_reason = reason
        if pause_now:
            self._pause(turn.cookie_id, turn.buyer_id, turn.item_id, minutes)
        else:
            with self._pending_lock:
                self._pending[(turn.cookie_id, turn.buyer_id, turn.item_id)] = (reason, minutes)
        self._notify(turn, '闲鱼·需要人工接手', reason, f'本会话AI已暂停 {minutes} 分钟')

    def _mark_red(self, turn: Turn) -> None:
        reason = '；'.join(turn.risk.reasons[-3:]) or '风险买家'
        try:
            details = self.db.get_cookie_details(turn.cookie_id) or {}
            user_id = details.get('user_id')
            if user_id:
                self.db.create_personal_blacklist(
                    user_id=int(user_id), buyer_ids=[turn.buyer_id], cookie_id=turn.cookie_id,
                    reason=f'自动风控：{reason}'[:500], buyer_nick=turn.buyer_name or '')
        except Exception as e:
            logger.error(f'【{turn.cookie_id}】风险买家写入本地黑名单失败: {e}')
        self._pause(turn.cookie_id, turn.buyer_id, turn.item_id, int(turn.config['handoff_pause_minutes']))
        self._notify(turn, '闲鱼·风险买家已停回', reason,
                     '程序已停止回复并加入本地黑名单。要在闲鱼上真拉黑请自己在手机上操作；误判可在后台黑名单里移除。')

    def _notify(self, turn: Turn, title: str, reason: str, tail: str) -> None:
        level = {RED: '红', YELLOW: '黄'}.get(turn.risk.level, '绿')
        lines = [
            f'原因：{reason}',
            f'买家：{turn.buyer_name or "未知"}（{turn.buyer_id}）',
            f'商品：{turn.item_title or "未知"}（{turn.item_id}）',
            f'买家原话：{turn.message[:200]}',
            f'议价次数：{turn.rounds}；风险：{level}（{turn.risk.score}分）',
        ]
        if turn.risk.reasons:
            lines.append('风险记录：' + '；'.join(turn.risk.reasons[-3:]))
        lines.extend(turn.notes)
        if turn.policy.list_price is not None and turn.policy.list_price > 1000 and turn.intent.order:
            lines.append('高价件：发货前拍外观和序列号留证、走保价，核对收货地址（转运仓、集运仓要谨慎）。')
        lines.append(tail)
        lines.append(time.strftime('%Y-%m-%d %H:%M:%S'))
        message = '\n'.join(lines)
        logger.info(f'【{turn.cookie_id}】{title}: {reason}')
        if self.notifier:
            try:
                self.notifier(turn.cookie_id, title, message)
            except Exception as e:
                logger.error(f'【{turn.cookie_id}】转人工通知发送失败: {e}')
