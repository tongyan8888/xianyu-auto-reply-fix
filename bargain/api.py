"""后台接口：商品议价设置、账号议价规则。"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from bargain.config import DEFAULT_CONFIG
from bargain.policy import build_policy
from bargain.prices import to_decimal
from bargain.store import BargainStore


class ItemBargainUpdate(BaseModel):
    floor_price: Optional[float] = Field(default=None, ge=0)
    max_rounds: Optional[int] = Field(default=None, ge=1, le=20)
    free_shipping: bool = False


class AccountBargainUpdate(BaseModel):
    goods_type: str = Field(default='physical', pattern='^(physical|virtual)$')
    refund_reply_physical: Optional[str] = Field(default=None, max_length=300)
    refund_reply_virtual: Optional[str] = Field(default=None, max_length=300)
    floor_refusal: Optional[str] = Field(default=None, max_length=200)
    shipping_refusal: Optional[str] = Field(default=None, max_length=200)
    promise_refusal: Optional[str] = Field(default=None, max_length=200)
    diversion_replacement: Optional[str] = Field(default=None, max_length=200)
    diversion_keywords: Optional[List[str]] = None
    promise_keywords: Optional[List[str]] = None
    handoff_pause_minutes: Optional[int] = Field(default=None, ge=1, le=1440)
    risk_enabled: Optional[bool] = None


def _fmt(value) -> Optional[float]:
    return None if value is None else float(value)


def build_router(get_current_user: Callable, db) -> APIRouter:
    router = APIRouter(prefix='/bargain', tags=['bargain'])
    store = BargainStore(db)

    def check_owner(cookie_id: str, current_user: Dict[str, Any]) -> None:
        if cookie_id not in db.get_all_cookies(current_user['user_id']):
            raise HTTPException(status_code=403, detail='无权限操作该账号')

    @router.get('/items/{cookie_id}/{item_id}')
    def get_item(cookie_id: str, item_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
        check_owner(cookie_id, current_user)
        setting = store.get_item_setting(cookie_id, item_id)
        item = db.get_item_info(cookie_id, item_id) or {}
        list_price = to_decimal(item.get('item_price'))
        policy = build_policy(list_price, setting, db.get_ai_reply_settings(cookie_id))
        return {
            'setting': setting or {'floor_price': None, 'max_rounds': None, 'free_shipping': False},
            'list_price': _fmt(list_price),
            'effective_floor': _fmt(policy.floor),
            'floor_is_custom': policy.floor_is_custom,
            'effective_max_rounds': policy.max_rounds,
        }

    @router.put('/items/{cookie_id}/{item_id}')
    def put_item(cookie_id: str, item_id: str, body: ItemBargainUpdate,
                 current_user: Dict[str, Any] = Depends(get_current_user)):
        check_owner(cookie_id, current_user)
        try:
            store.set_item_setting(cookie_id, item_id, body.floor_price, body.max_rounds, body.free_shipping)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {'message': '议价设置已保存'}

    @router.get('/config/{cookie_id}')
    def get_config(cookie_id: str, current_user: Dict[str, Any] = Depends(get_current_user)):
        check_owner(cookie_id, current_user)
        return {'config': store.get_config(cookie_id), 'defaults': DEFAULT_CONFIG}

    @router.put('/config/{cookie_id}')
    def put_config(cookie_id: str, body: AccountBargainUpdate,
                   current_user: Dict[str, Any] = Depends(get_current_user)):
        check_owner(cookie_id, current_user)
        overrides = {k: v for k, v in body.model_dump().items() if v is not None}
        return {'config': store.set_config(cookie_id, overrides)}

    return router
