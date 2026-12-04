"""账号级议价与风控配置：默认值 + 后台可改的覆盖项（存数据库，JSON）。"""

from __future__ import annotations

import json
from typing import Any, Dict

DEFAULT_CONFIG: Dict[str, Any] = {
    # physical：二手实物；virtual：虚拟商品
    'goods_type': 'physical',
    'refund_reply_physical': '个人闲置，非质量问题不退换哈；如果和描述不符，可以按闲鱼平台规则处理。',
    'refund_reply_virtual': '虚拟产品，一旦发出是不可以退款的',
    # 底价把关拦下时发给买家的话
    'floor_refusal': '这个价格实在出不了哦，已经是很实在的价了',
    # 不包邮却答应包邮时发的话
    'shipping_refusal': '这个价格是不包邮的哦',
    # 超范围承诺被拦时发的话
    'promise_refusal': '这个我得确认一下，稍后回复你哈',
    # 防导流：整句替换成这句
    'diversion_replacement': '咱们就在闲鱼上沟通交易哈',
    # 卖家回复里出现即整句替换（含谐音、拆字）
    'diversion_keywords': [
        '微信', '威信', '薇信', '徽信', 'vx', 'v信', 'wx', 'weixin', 'wechat', '加v', '加个v', '加我v',
        'qq', '扣扣', '企鹅号', '支付宝', 'zfb', '银行卡', '转账', '线下交易', '私下交易', '私下', '线下',
        '电话', '手机号', '加我', '走闲鱼外', '不走闲鱼', '闲鱼外',
    ],
    # 卖家回复里出现即拦截并转人工（前面带"不/没/非"等否定时不算）
    'promise_keywords': [
        '包退', '包换', '七天无理由', '7天无理由', '无理由退', '保证全新', '全新未拆', '没有任何划痕',
        '零划痕', '无划痕', '保修', '质保', '送你', '赠送', '附送', '白送', '送个', '送一个', '免费送',
    ],
    # 转人工的兜底话术（AI 回复里出现即转人工）
    'fallback_phrases': ['我需要看一看', '我需要看看', '这个我需要看', '这个问题我需要看看', '等等，这个'],
    'handoff_pause_minutes': 120,
    # 买家风控
    'risk_enabled': True,
    'risk_red_score': 3,
    'risk_lowball_ratio': 0.5,       # 报价低于底价的这个比例算"离谱低价"
    'risk_lowball_times': 2,         # 离谱低价坚持几次判红
    'risk_first_offer_ratio': 0.7,   # 首次报价低于售价这个比例 +1 分
    'risk_over_limit_times': 2,      # 议价轮数用完后继续砍几次 +2 分
}

LIST_KEYS = ('diversion_keywords', 'promise_keywords', 'fallback_phrases')
TEXT_KEYS = ('goods_type', 'refund_reply_physical', 'refund_reply_virtual', 'floor_refusal',
             'shipping_refusal', 'promise_refusal', 'diversion_replacement')
NUMBER_KEYS = ('handoff_pause_minutes', 'risk_red_score', 'risk_lowball_ratio', 'risk_lowball_times',
               'risk_first_offer_ratio', 'risk_over_limit_times')


def merge_config(raw: Any) -> Dict[str, Any]:
    """把数据库里存的覆盖项合并到默认值上；非法字段丢弃。"""
    config = dict(DEFAULT_CONFIG)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw else {}
        except ValueError:
            raw = {}
    if not isinstance(raw, dict):
        return config
    for key in LIST_KEYS:
        value = raw.get(key)
        if isinstance(value, list):
            config[key] = [str(v).strip() for v in value if str(v).strip()]
    for key in TEXT_KEYS:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            config[key] = value.strip()
    for key in NUMBER_KEYS:
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            config[key] = value
    if isinstance(raw.get('risk_enabled'), bool):
        config['risk_enabled'] = raw['risk_enabled']
    if config['goods_type'] not in ('physical', 'virtual'):
        config['goods_type'] = 'physical'
    config['handoff_pause_minutes'] = max(1, min(1440, int(config['handoff_pause_minutes'])))
    return config


def refund_reply(config: Dict[str, Any]) -> str:
    key = 'refund_reply_virtual' if config.get('goods_type') == 'virtual' else 'refund_reply_physical'
    return str(config.get(key) or DEFAULT_CONFIG[key])
