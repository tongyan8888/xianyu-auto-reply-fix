"""议价、回复把关、买家风控、转人工。原程序只在少数几处调用这里。"""

from __future__ import annotations

from typing import Optional

_pipeline = None


def notify(cookie_id: str, title: str, message: str) -> bool:
    """用账号已配置的通知渠道（Bark 等）发通知。"""
    from utils.notification_dispatcher import dispatch_account_notifications_sync
    return bool(dispatch_account_notifications_sync(cookie_id, message, title=title, notification_type='handoff'))


def get_pipeline():
    global _pipeline
    if _pipeline is None:
        from db_manager import db_manager
        from bargain.pipeline import BargainPipeline
        _pipeline = BargainPipeline(db_manager, notify)
    return _pipeline


def on_order_status(order: dict, old_status: Optional[str], new_status: str) -> None:
    """订单状态变化后调用；放到后台线程，发通知不阻塞订单处理。"""
    import threading
    from db_manager import db_manager
    from bargain.order_watch import on_order_status as _watch
    threading.Thread(target=_watch, args=(db_manager, notify, dict(order), old_status, new_status),
                     daemon=True).start()
