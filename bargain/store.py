"""议价与风控的数据库读写（SQLite，复用 db_manager 的连接和锁）。"""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any, Dict, Optional

from bargain.buyer_risk import RiskState
from bargain.config import merge_config


def initialize_bargain_schema(cursor) -> None:
    cursor.execute('''CREATE TABLE IF NOT EXISTS bargain_item_settings (
        cookie_id TEXT NOT NULL, item_id TEXT NOT NULL,
        floor_price REAL, max_rounds INTEGER, free_shipping INTEGER NOT NULL DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(cookie_id, item_id)
    )''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS bargain_sessions (
        cookie_id TEXT NOT NULL, chat_id TEXT NOT NULL, item_id TEXT NOT NULL,
        rounds INTEGER NOT NULL DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(cookie_id, chat_id, item_id)
    )''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS bargain_buyer_risk (
        cookie_id TEXT NOT NULL, buyer_id TEXT NOT NULL, item_id TEXT NOT NULL,
        level TEXT NOT NULL DEFAULT 'green', score INTEGER NOT NULL DEFAULT 0, state_json TEXT NOT NULL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(cookie_id, buyer_id, item_id)
    )''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS bargain_account_config (
        cookie_id TEXT PRIMARY KEY, config_json TEXT NOT NULL DEFAULT '{}',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')


def _id(value: Any) -> str:
    return str(value or '').strip().removesuffix('@goofish')


class BargainStore:
    def __init__(self, database):
        self.db = database

    # ---- 商品议价设置 ----
    def get_item_setting(self, cookie_id: str, item_id: str) -> Optional[Dict[str, Any]]:
        with self.db.lock:
            row = self.db.conn.execute(
                'SELECT floor_price, max_rounds, free_shipping FROM bargain_item_settings WHERE cookie_id=? AND item_id=?',
                (cookie_id, _id(item_id))).fetchone()
        if not row:
            return None
        return {'floor_price': row[0], 'max_rounds': row[1], 'free_shipping': bool(row[2])}

    def set_item_setting(self, cookie_id: str, item_id: str, floor_price: Optional[float],
                         max_rounds: Optional[int], free_shipping: bool) -> None:
        if floor_price is not None and floor_price < 0:
            raise ValueError('底价不能为负数')
        if max_rounds is not None and not 1 <= int(max_rounds) <= 20:
            raise ValueError('议价轮数应为1至20')
        with self.db.lock, self.db.conn:
            self.db.conn.execute('''INSERT INTO bargain_item_settings (cookie_id, item_id, floor_price, max_rounds, free_shipping)
                VALUES (?,?,?,?,?) ON CONFLICT(cookie_id, item_id) DO UPDATE SET floor_price=excluded.floor_price,
                max_rounds=excluded.max_rounds, free_shipping=excluded.free_shipping, updated_at=CURRENT_TIMESTAMP''',
                (cookie_id, _id(item_id), floor_price, max_rounds, int(bool(free_shipping))))

    # ---- 议价次数 ----
    def get_rounds(self, cookie_id: str, chat_id: str, item_id: str) -> int:
        with self.db.lock:
            row = self.db.conn.execute(
                'SELECT rounds FROM bargain_sessions WHERE cookie_id=? AND chat_id=? AND item_id=?',
                (cookie_id, _id(chat_id), _id(item_id))).fetchone()
        return int(row[0]) if row else 0

    def increment_rounds(self, cookie_id: str, chat_id: str, item_id: str) -> int:
        with self.db.lock, self.db.conn:
            self.db.conn.execute('''INSERT INTO bargain_sessions (cookie_id, chat_id, item_id, rounds) VALUES (?,?,?,1)
                ON CONFLICT(cookie_id, chat_id, item_id) DO UPDATE SET rounds=rounds+1, updated_at=CURRENT_TIMESTAMP''',
                (cookie_id, _id(chat_id), _id(item_id)))
            row = self.db.conn.execute(
                'SELECT rounds FROM bargain_sessions WHERE cookie_id=? AND chat_id=? AND item_id=?',
                (cookie_id, _id(chat_id), _id(item_id))).fetchone()
        return int(row[0])

    # ---- 买家风险 ----
    def get_risk(self, cookie_id: str, buyer_id: str, item_id: str) -> RiskState:
        with self.db.lock:
            row = self.db.conn.execute(
                'SELECT state_json FROM bargain_buyer_risk WHERE cookie_id=? AND buyer_id=? AND item_id=?',
                (cookie_id, _id(buyer_id), _id(item_id))).fetchone()
        if not row:
            return RiskState()
        try:
            data = json.loads(row[0])
            return RiskState(**{k: v for k, v in data.items() if k in RiskState.__dataclass_fields__})
        except (ValueError, TypeError):
            return RiskState()

    def save_risk(self, cookie_id: str, buyer_id: str, item_id: str, state: RiskState) -> None:
        with self.db.lock, self.db.conn:
            self.db.conn.execute('''INSERT INTO bargain_buyer_risk (cookie_id, buyer_id, item_id, level, score, state_json)
                VALUES (?,?,?,?,?,?) ON CONFLICT(cookie_id, buyer_id, item_id) DO UPDATE SET level=excluded.level,
                score=excluded.score, state_json=excluded.state_json, updated_at=CURRENT_TIMESTAMP''',
                (cookie_id, _id(buyer_id), _id(item_id), state.level, state.score,
                 json.dumps(asdict(state), ensure_ascii=False)))

    def reset_risk(self, cookie_id: str, buyer_id: str, item_id: str) -> None:
        with self.db.lock, self.db.conn:
            self.db.conn.execute('DELETE FROM bargain_buyer_risk WHERE cookie_id=? AND buyer_id=? AND item_id=?',
                                 (cookie_id, _id(buyer_id), _id(item_id)))

    # ---- 账号配置 ----
    def get_raw_config(self, cookie_id: str) -> Dict[str, Any]:
        with self.db.lock:
            row = self.db.conn.execute('SELECT config_json FROM bargain_account_config WHERE cookie_id=?',
                                       (cookie_id,)).fetchone()
        if not row:
            return {}
        try:
            data = json.loads(row[0])
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def get_config(self, cookie_id: str) -> Dict[str, Any]:
        return merge_config(self.get_raw_config(cookie_id))

    def set_config(self, cookie_id: str, overrides: Dict[str, Any]) -> Dict[str, Any]:
        merged = merge_config({**self.get_raw_config(cookie_id), **overrides})
        with self.db.lock, self.db.conn:
            self.db.conn.execute('''INSERT INTO bargain_account_config (cookie_id, config_json) VALUES (?,?)
                ON CONFLICT(cookie_id) DO UPDATE SET config_json=excluded.config_json, updated_at=CURRENT_TIMESTAMP''',
                (cookie_id, json.dumps(merged, ensure_ascii=False)))
        return merged
