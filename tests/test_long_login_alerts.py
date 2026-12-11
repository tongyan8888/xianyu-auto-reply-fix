"""12-11 修：长登录宽限期内不推告警、Token 告警冷却不被缓存清理提前删掉、续登录浏览器停留到静默登录完成。"""
import asyncio
import time
import unittest
from unittest import mock

import XianyuAutoAsync
from XianyuAutoAsync import XianyuLive


def _make_live(cookies_str: str = "unb=1; cookie2=old; havana_lgc2_77=ticket") -> XianyuLive:
    live = XianyuLive.__new__(XianyuLive)
    live.cookie_id = "test_account"
    live.cookies_str = cookies_str
    live.cookies = dict(p.split("=", 1) for p in cookies_str.split("; "))
    live.last_notification_time = {}
    live.pending_notification_keys = set()
    live.notification_lock = asyncio.Lock()
    live.notification_cooldown = 300
    live.token_refresh_notification_cooldown = 18000
    live.message_stream_notification_cooldown = 1800
    live.last_delivery_time = {}
    live.confirmed_orders = {}
    return live


class GraceAlertHoldTest(unittest.TestCase):
    def test_held_during_grace(self):
        live = _make_live()
        live._long_login_renew_fail_since = time.time()
        dispatch = mock.AsyncMock(return_value=True)
        with mock.patch.object(XianyuAutoAsync, "dispatch_account_notifications", dispatch):
            asyncio.run(live.send_token_refresh_notification(
                "Token定时刷新失败，将自动重试", "token_scheduled_refresh_failed"))
            asyncio.run(live.send_token_refresh_notification(
                "检测到Session过期，但未配置用户名或密码", "no_credentials"))
        dispatch.assert_not_called()

    def test_sent_after_grace_and_then_cooldown(self):
        live = _make_live()
        live._long_login_renew_fail_since = time.time() - 91 * 60
        dispatch = mock.AsyncMock(return_value=True)
        with mock.patch.object(XianyuAutoAsync, "dispatch_account_notifications", dispatch):
            asyncio.run(live.send_token_refresh_notification(
                "Token定时刷新失败，将自动重试", "token_scheduled_refresh_failed"))
            self.assertEqual(dispatch.await_count, 1)
            # 40 分钟后缓存清理跑过，冷却记录不能被删
            key = "token:token_scheduled_refresh_failed"
            live.last_notification_time[key] -= 40 * 60
            live._cleanup_instance_caches()
            self.assertIn(key, live.last_notification_time)
            asyncio.run(live.send_token_refresh_notification(
                "Token定时刷新失败，将自动重试", "token_scheduled_refresh_failed"))
        self.assertEqual(dispatch.await_count, 1)

    def test_verification_alert_not_held(self):
        live = _make_live()
        live._long_login_renew_fail_since = time.time()
        self.assertFalse(live._should_hold_alert_for_long_login_grace(
            "token_refresh", verification_url="https://passport.goofish.com/x"))
        self.assertFalse(live._should_hold_alert_for_long_login_grace("captcha_verification_failed"))
        self.assertTrue(live._should_hold_alert_for_long_login_grace("token_refresh"))

    def test_not_held_without_grace(self):
        live = _make_live()
        self.assertFalse(live._should_hold_alert_for_long_login_grace("token_scheduled_refresh_failed"))

    def test_cleanup_still_drops_old_message_records(self):
        live = _make_live()
        live.last_notification_time = {"chat_1_buyer": time.time() - 3600, "token:x": time.time() - 3600}
        live._cleanup_instance_caches()
        self.assertNotIn("chat_1_buyer", live.last_notification_time)
        self.assertIn("token:x", live.last_notification_time)


class _FakeContext:
    def __init__(self, timeline):
        self.timeline = timeline  # 第 N 次读取 Cookie 时返回的 dict
        self.reads = 0
        self.added = None

    async def add_cookies(self, cookies):
        self.added = cookies

    async def new_page(self):
        return _FakePage()

    async def cookies(self):
        value = self.timeline[min(self.reads, len(self.timeline) - 1)]
        self.reads += 1
        return [{"name": k, "value": v} for k, v in value.items()]


class _FakePage:
    def __init__(self):
        self.evaluated = 0
        self.reloaded = 0

    def on(self, *_):
        pass

    async def goto(self, *a, **k):
        pass

    async def evaluate(self, *_):
        self.evaluated += 1
        return "FAIL_SYS_SESSION_EXPIRED::Session过期"

    async def reload(self, *a, **k):
        self.reloaded += 1


class _FakeBrowser:
    def __init__(self, ctx):
        self.ctx = ctx

    async def new_context(self, **_):
        return self.ctx


class _FakePlaywright:
    def __init__(self, ctx):
        self.chromium = mock.Mock()
        self.chromium.launch = mock.AsyncMock(return_value=_FakeBrowser(ctx))


FULL = "unb=1; cookie2=c; sgcookie=old; havana_lgc2_77=ticket; _m_h5_tk=a_1; _m_h5_tk_enc=e; t=t1; cna=n"


class LongLoginBrowserVisitTest(unittest.TestCase):
    def _run(self, live, ctx):
        clock = {"t": 1000.0}

        async def _sleep(sec):
            clock["t"] += sec

        live.update_config_cookies = mock.AsyncMock()
        live._async_close_browser = mock.AsyncMock()
        live._set_runtime_cookie_state = lambda cookies_dict=None, source=None, **_: setattr(live, "cookies", cookies_dict)
        with mock.patch.object(XianyuAutoAsync, "_start_playwright_safe", mock.AsyncMock(return_value=_FakePlaywright(ctx))), \
             mock.patch.object(XianyuAutoAsync.db_manager, "get_cookie_details", return_value={}), \
             mock.patch.object(XianyuAutoAsync.asyncio, "sleep", _sleep), \
             mock.patch.object(XianyuAutoAsync.time, "time", lambda: clock["t"]):
            ok = asyncio.run(live._long_login_browser_visit())
        return ok, clock["t"] - 1000.0

    def test_stops_early_when_silent_login_cookie_changes(self):
        live = _make_live(FULL)
        base = dict(live.cookies)
        ctx = _FakeContext([base, base, {**base, "sgcookie": "new", "csg": "x"}])
        ok, waited = self._run(live, ctx)
        self.assertTrue(ok)
        self.assertEqual(live.cookies["sgcookie"], "new")
        self.assertLess(waited, 20)
        live.update_config_cookies.assert_awaited_once()

    def test_waits_full_time_and_tries_page_mtop_and_reload(self):
        live = _make_live(FULL)
        base = dict(live.cookies)
        ctx = _FakeContext([{**base, "cbc": "changing"}])
        page_holder = {}
        orig_new_page = ctx.new_page

        async def _new_page():
            p = await orig_new_page()
            page_holder["p"] = p
            return p

        ctx.new_page = _new_page
        ok, waited = self._run(live, ctx)
        self.assertTrue(ok)  # Cookie 照样写回，是否恢复由保活判断
        self.assertGreaterEqual(waited, 45)
        self.assertEqual(page_holder["p"].evaluated, 1)
        self.assertEqual(page_holder["p"].reloaded, 1)


if __name__ == "__main__":
    unittest.main()
