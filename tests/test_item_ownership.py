"""区分本账号在会话里是卖家还是买家：别人的商品不 AI 回复、不推通知，也不去查别人商品详情。"""
import asyncio
import unittest
from unittest import mock

from XianyuAutoAsync import XianyuLive


def _make_live() -> XianyuLive:
    live = XianyuLive.__new__(XianyuLive)
    live.cookie_id = "test_account"
    live.myid = "38745128"
    live.get_item_info = mock.AsyncMock(side_effect=AssertionError("不应查别人商品详情"))
    return live


def _page(ids, has_next=None):
    result = {"success": True, "items": [{"id": i} for i in ids]}
    if has_next is not None:
        result["has_next"] = has_next
    return result


class ItemOwnershipTest(unittest.TestCase):
    def setUp(self):
        self.db = mock.patch("db_manager.db_manager.get_item_info", return_value=None)
        self.get_item_info_db = self.db.start()
        self.addCleanup(self.db.stop)

    def test_item_in_local_db_is_mine_without_any_request(self):
        live = _make_live()
        live.get_item_list_info = mock.AsyncMock(side_effect=AssertionError("不该刷新列表"))
        self.get_item_info_db.return_value = {"item_id": "mine"}
        self.assertTrue(asyncio.run(live._is_item_owned_by_self("mine")))

    def test_someone_elses_item_is_not_mine(self):
        """12-08 实测：本人在买别人的杯子，卖家消息被当成买家消息，AI 替本人回了「等等」。"""
        live = _make_live()
        live.get_item_list_info = mock.AsyncMock(return_value=_page(["a", "b"], has_next=False))
        self.assertIs(asyncio.run(live._is_item_owned_by_self("1092838651262")), False)
        # 结果缓存：同一会话再来消息不再请求
        self.assertIs(asyncio.run(live._is_item_owned_by_self("1092838651262")), False)
        live.get_item_list_info.assert_awaited_once()
        live.get_item_info.assert_not_called()

    def test_newly_listed_item_found_in_list(self):
        live = _make_live()
        live.get_item_list_info = mock.AsyncMock(side_effect=[_page([str(i) for i in range(20)]), _page(["new"])])
        self.assertTrue(asyncio.run(live._is_item_owned_by_self("new")))
        self.assertEqual(live.get_item_list_info.await_count, 2)
        kwargs = live.get_item_list_info.await_args.kwargs
        self.assertFalse(kwargs["fetch_item_details"])

    def test_list_snapshot_reused_for_other_items(self):
        live = _make_live()
        live.get_item_list_info = mock.AsyncMock(return_value=_page(["a"], has_next=False))
        asyncio.run(live._is_item_owned_by_self("x"))
        asyncio.run(live._is_item_owned_by_self("y"))
        live.get_item_list_info.assert_awaited_once()

    def test_unknown_when_list_fails(self):
        live = _make_live()
        live.get_item_list_info = mock.AsyncMock(return_value={"success": False, "error": "x"})
        self.assertIsNone(asyncio.run(live._is_item_owned_by_self("x")))
        live.get_item_info.assert_not_called()

    def test_unknown_when_list_too_long(self):
        live = _make_live()
        live.get_item_list_info = mock.AsyncMock(return_value=_page([str(i) for i in range(20)], has_next=True))
        self.assertIsNone(asyncio.run(live._is_item_owned_by_self("x")))

    def test_placeholder_item_id_is_unknown(self):
        live = _make_live()
        live.get_item_list_info = mock.AsyncMock(side_effect=AssertionError("不该刷新列表"))
        for item_id in (None, "", "auto_None_1796777229", "未知商品"):
            self.assertIsNone(asyncio.run(live._is_item_owned_by_self(item_id)))


if __name__ == "__main__":
    unittest.main()
