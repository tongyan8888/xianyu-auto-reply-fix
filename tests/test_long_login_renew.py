"""长登录票据（havana_lgc2_77）续登录：过期时先走浏览器静默续登录，再考虑密码登录。"""
import asyncio
import unittest
from unittest import mock

from XianyuAutoAsync import XianyuLive


def _make_live(cookies_str: str) -> XianyuLive:
    live = XianyuLive.__new__(XianyuLive)
    live.cookie_id = "test_account"
    live.cookies_str = cookies_str
    live.last_session_keepalive_error_message = None
    live.LONG_LOGIN_RENEW_RETRY_WAIT = 0
    return live


class LongLoginRenewTest(unittest.TestCase):
    def test_skips_without_long_login_ticket(self):
        live = _make_live("unb=1; cookie2=old; sgcookie=s")
        live._refresh_cookies_via_browser = mock.AsyncMock(return_value=True)
        live.keep_session_alive = mock.AsyncMock(return_value=True)

        result = asyncio.run(live._try_long_login_browser_renew("Session过期"))

        self.assertFalse(result)
        live._refresh_cookies_via_browser.assert_not_called()
        live.keep_session_alive.assert_not_called()

    def test_renews_with_ticket_and_verifies_session(self):
        live = _make_live("unb=1; cookie2=old; havana_lgc2_77=ticket")

        async def _refresh(triggered_by_refresh_token=False):
            self.assertFalse(triggered_by_refresh_token)  # 不在刷新函数里重启实例，由调用方接着重试
            live.cookies_str = "unb=1; cookie2=new; havana_lgc2_77=ticket"
            return True

        live._refresh_cookies_via_browser = _refresh
        live.keep_session_alive = mock.AsyncMock(return_value=True)

        self.assertTrue(asyncio.run(live._try_long_login_browser_renew("Session过期")))
        live.keep_session_alive.assert_awaited_once()

    def test_reports_failure_when_session_still_invalid(self):
        live = _make_live("unb=1; cookie2=old; havana_lgc2_77=ticket")
        live._refresh_cookies_via_browser = mock.AsyncMock(return_value=True)
        live.keep_session_alive = mock.AsyncMock(return_value=False)

        self.assertFalse(asyncio.run(live._try_long_login_browser_renew("Session过期")))
        self.assertEqual(live._refresh_cookies_via_browser.await_count, 3)
        self.assertEqual(live.keep_session_alive.await_count, 3)

    def test_retries_until_silent_login_completes(self):
        """12-07 实测：第一次浏览器太快没等到静默登录，第二次 sgcookie 换了才成功，cookie2 不变。"""
        live = _make_live("unb=1; cookie2=same; sgcookie=old; havana_lgc2_77=ticket")
        calls = {"n": 0}

        async def _refresh(triggered_by_refresh_token=False):
            calls["n"] += 1
            if calls["n"] >= 2:
                live.cookies_str = (
                    "unb=1; cookie2=same; sgcookie=new; havana_lgc2_77=ticket; last_u_xianyu_xianyu_sdkSilent=1"
                )
            return True

        async def _keepalive():
            return "sgcookie=new" in live.cookies_str

        live._refresh_cookies_via_browser = _refresh
        live.keep_session_alive = _keepalive

        with mock.patch("XianyuAutoAsync.asyncio.sleep", new=mock.AsyncMock()) as sleep:
            self.assertTrue(asyncio.run(live._try_long_login_browser_renew("Session过期")))
        self.assertEqual(calls["n"], 2)
        sleep.assert_awaited_once()

    def test_retries_after_browser_exception(self):
        live = _make_live("unb=1; cookie2=old; havana_lgc2_77=ticket")
        live._refresh_cookies_via_browser = mock.AsyncMock(side_effect=[RuntimeError("boom"), True])
        live.keep_session_alive = mock.AsyncMock(return_value=True)

        self.assertTrue(asyncio.run(live._try_long_login_browser_renew("Session过期")))
        self.assertEqual(live._refresh_cookies_via_browser.await_count, 2)
        live.keep_session_alive.assert_awaited_once()

    def test_failure_starts_alert_grace_and_success_clears_it(self):
        """12-08 实测：续登录 70 分钟后才自己成功，宽限期内不该推告警。"""
        live = _make_live("unb=1; cookie2=old; havana_lgc2_77=ticket")
        live._refresh_cookies_via_browser = mock.AsyncMock(return_value=True)
        live.keep_session_alive = mock.AsyncMock(return_value=False)

        self.assertEqual(live._long_login_renew_grace_remaining(), 0)
        self.assertFalse(asyncio.run(live._try_long_login_browser_renew("Session过期")))
        first_fail = live._long_login_renew_fail_since
        self.assertIsNotNone(first_fail)
        self.assertGreater(live._long_login_renew_grace_remaining(), 89 * 60)

        # 再失败一轮，起点不变
        self.assertFalse(asyncio.run(live._try_long_login_browser_renew("Session过期")))
        self.assertEqual(live._long_login_renew_fail_since, first_fail)

        # 超过 90 分钟就该告警
        live._long_login_renew_fail_since = first_fail - 91 * 60
        self.assertEqual(live._long_login_renew_grace_remaining(), 0)

        # 成功后清零
        live.keep_session_alive = mock.AsyncMock(return_value=True)
        self.assertTrue(asyncio.run(live._try_long_login_browser_renew("Session过期")))
        self.assertIsNone(live._long_login_renew_fail_since)
        self.assertEqual(live._long_login_renew_grace_remaining(), 0)

    def test_no_grace_without_long_login_ticket(self):
        live = _make_live("unb=1; cookie2=old")
        import time as _t
        live._long_login_renew_fail_since = _t.time()
        self.assertEqual(live._long_login_renew_grace_remaining(), 0)


if __name__ == "__main__":
    unittest.main()
