"""判断买家这条消息的意图：砍价 / 只问价 / 要下单 / 导流 / 辱骂 / 问退换 / 技术问题。

规则移植自 shaxiu/XianyuAutoAgent 的 IntentRouter 思路（关键词 + 报价金额 + "能便宜N"句式），
按二手实物场景扩充。只做文本判断，不访问数据库。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import List, Optional

from bargain.prices import extract_amounts

_BARGAIN = re.compile(
    r'便宜|优惠|砍|少点|少一点|少些|少一些|再少|能少|让点|让一点|让利|降点|降一点|降价|打折|折扣|最低|底价|'
    r'刀|一口价|诚心要|诚心价|实在价|最好的价|最少多少|能不能少|可以少|少点吗|包个邮|给个价|出个价|'
    # 讨价还价式加价：最多再加5块、顶多加10、再加五块、心里价位30
    r'(?:最多|顶多|至多)(?:再|能|只能)?(?:加|给|出)|(?:再|多)加\s*[\d一二两三四五六七八九十]|心里价|心理价'
)
_PRICE_QUESTION = re.compile(r'多少钱|什么价|啥价|价格多少|怎么卖|价格是|售价|多钱')
_OFFER_CUE = re.compile(r'[吗嘛呗不?？]|行|可以|卖|出|走|拍|给|收|要了|包邮|成交|考虑|预算|怎么样|如何|最多|顶多|加')
_NOT_PHOTO = r'(?!照|个照|张|一张|几张|图|个图|视频|个视频|一下照|下照|摄|清楚|一下给)'
_ORDER = re.compile(
    rf'拍{_NOT_PHOTO}了|已拍|拍下|下单|下了单|付款了|付了款|已付款|已经付|我要了|我买了|怎么拍|'
    rf'现在拍|马上拍|直接拍|去拍{_NOT_PHOTO}|我拍{_NOT_PHOTO}|能拍吗|可以拍吗|改价|改个价'
)
_A = r'(?<![a-zA-Z])'
_Z = r'(?![a-zA-Z])'
_DIVERSION = re.compile(
    rf'微信|威信|薇信|徽信|v信|{_A}vx{_Z}|{_A}wx{_Z}|weixin|wechat|加v|加个v|{_A}qq{_Z}|扣扣|企鹅号|支付宝|zfb|银行卡|'
    r'转账|线下交易|私下交易|私下|走闲鱼外|不走闲鱼|闲鱼外|先发货|货到付款|1[3-9]\d{9}|https?://',
    re.IGNORECASE,
)
_ABUSE = re.compile(
    rf'傻逼|傻b|煞笔|{_A}sb{_Z}|滚蛋|滚开|给我滚|妈的|他妈|操你|草你|狗东西|去死|垃圾人|脑残|'
    r'举报你|投诉你|曝光你|弄死|等着瞧',
    re.IGNORECASE,
)
_REFUND = re.compile(r'能退|可以退|退货|退换|包退|七天无理由|7天无理由|无理由|不满意.*退|退款')
_TECH = re.compile(
    r'参数|规格|型号|配置|内存|存储|电池|续航|兼容|怎么用|区别|版本|尺寸|屏幕|处理器|芯片|像素|对比|'
    r'国行|美版|港版|有锁|无锁|id锁|ID|激活|保修|维修|拆修|换过|原装|序列号|成色|划痕|磕碰'
)


@dataclass
class BuyerIntent:
    bargain: bool = False                 # 这条在砍价（计入议价次数）
    offer: Optional[Decimal] = None       # 买家报出的价格（换算后，取最低）
    price_question: bool = False          # 只问价
    order: bool = False                   # 要拍/已拍/已付款
    diversion: bool = False               # 要站外联系/交易
    abuse: bool = False                   # 辱骂威胁
    refund: bool = False                  # 问退换
    tech: bool = False                    # 技术/规格问题
    reasons: List[str] = field(default_factory=list)


def classify(message: str, list_price: Optional[Decimal]) -> BuyerIntent:
    text = (message or '').strip()
    intent = BuyerIntent()
    if not text:
        return intent

    intent.diversion = bool(_DIVERSION.search(text))
    intent.abuse = bool(_ABUSE.search(text))
    intent.refund = bool(_REFUND.search(text))
    intent.order = bool(_ORDER.search(text))
    intent.tech = bool(_TECH.search(text))

    offers = []
    if list_price:
        for amount in extract_amounts(text, list_price):
            if Decimal(1) <= amount.value < list_price:
                offers.append(amount.value)
    keyword = bool(_BARGAIN.search(text))
    if offers and (keyword or _OFFER_CUE.search(text) or re.fullmatch(r'[\d.\s元块¥￥kK千万wW零一二两三四五六七八九十百]+', text)):
        intent.offer = min(offers)
        intent.bargain = True
    elif keyword:
        intent.bargain = True
    intent.price_question = bool(_PRICE_QUESTION.search(text)) and not intent.bargain
    return intent
