"""订单事件提醒（买家风控第一期第 4 步）：
- 买家没聊天直接拍下/付款：通知
- 付款后：通知，附记分，提醒核对收货地址
- 同一买家对同一商品拍下不付款 ≥2 次：通知，建议真拉黑
不自动关单，不拒绝发货。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional

from loguru import logger

from bargain.store import BargainStore

Notifier = Callable[[str, str, str], Any]


def _count_unpaid(db, cookie_id: str, buyer_id: str, item_id: str) -> int:
    with db.lock:
        row = db.conn.execute(
            "SELECT COUNT(*) FROM orders WHERE cookie_id=? AND buyer_id=? AND item_id=? AND order_status='cancelled' "
            "AND platform_paid_at IS NULL", (cookie_id, buyer_id, item_id)).fetchone()
    return int(row[0]) if row else 0


def _has_chat(db, cookie_id: str, buyer_id: str, item_id: str) -> bool:
    with db.lock:
        row = db.conn.execute(
            "SELECT 1 FROM ai_conversations WHERE cookie_id=? AND user_id=? AND item_id=? AND role='user' LIMIT 1",
            (cookie_id, buyer_id, item_id)).fetchone()
    return bool(row)


def on_order_status(db, notifier: Optional[Notifier], order: Dict[str, Any], old_status: Optional[str],
                    new_status: str) -> Optional[str]:
    """订单状态变化后调用。返回发出的通知标题（没发为 None），便于测试。"""
    if not notifier or old_status == new_status:
        return None
    cookie_id = str(order.get('cookie_id') or '')
    buyer_id = str(order.get('buyer_id') or '')
    item_id = str(order.get('item_id') or '')
    if not cookie_id or not buyer_id or not item_id:
        return None

    store = BargainStore(db)
    risk = store.get_risk(cookie_id, buyer_id, item_id)
    item = db.get_item_info(cookie_id, item_id) or {}
    title = str(item.get('item_title') or '未知')
    lines = [
        f"买家：{order.get('buyer_nick') or '未知'}（{buyer_id}）",
        f'商品：{title}（{item_id}）',
        f"订单：{order.get('order_id')}，金额 {order.get('amount') or '未知'}",
        f"风险：{ {'red': '红', 'yellow': '黄'}.get(risk.level, '绿') }（{risk.score}分）",
    ]
    if risk.reasons:
        lines.append('风险记录：' + '；'.join(risk.reasons[-3:]))

    head = None
    if new_status == 'pending_payment':
        if _has_chat(db, cookie_id, buyer_id, item_id):
            return None
        head = '闲鱼·买家没聊天直接拍下'
    elif new_status == 'pending_ship':
        head = '闲鱼·买家已付款' + ('（没聊过天）' if not _has_chat(db, cookie_id, buyer_id, item_id) else '')
        lines.append('发货前核对收货地址：转运仓、集运仓、物流园等地址要谨慎。高价件拍外观和序列号留证、走保价。')
    elif new_status == 'cancelled' and old_status in ('pending_payment', 'processing'):
        unpaid = _count_unpaid(db, cookie_id, buyer_id, item_id)
        if unpaid < 2:
            return None
        head = '闲鱼·买家反复拍下不付款'
        lines.append(f'该买家对这件商品已有 {unpaid} 次拍下未付款，建议在闲鱼上拉黑。')
    if not head:
        return None
    lines.append(time.strftime('%Y-%m-%d %H:%M:%S'))
    try:
        notifier(cookie_id, head, '\n'.join(lines))
    except Exception as e:
        logger.error(f'【{cookie_id}】订单提醒发送失败: {e}')
    return head
