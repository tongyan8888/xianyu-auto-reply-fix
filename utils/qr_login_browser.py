"""utils/qr_login_browser.py — 用无头浏览器完成闲鱼扫码登录，并自动选择「保持登录」。

为什么需要它（2026-12-06 实测）:
  - 纯 HTTP 的 qr_login_lite 扫码确认后，闲鱼不返回「保持登录」确认地址，
    拿不到长登录票据 havana_lgc2_77 / _hvn_lgc_ / havana_lgc_exp，
    登录态只能维持约 24 小时，之后只能重新扫码。
  - 真浏览器扫码确认后，query.do 的返回里带
    feedbackPayload.dynamicUrl.dialogConfirmLoginUrl
    （login_token/login.do?...&confirm=true），页面会弹「保持登录状态」框；
    选「保持」= POST 这个地址，响应才会下发上面三个长登录 Cookie。
    8 秒不选会自动走 confirm=default（不保持）。

流程:
  打开 www.goofish.com/im（会自动弹出登录框并生成二维码）→ 监听 generate.do 拿二维码内容
  → 监听 query.do 拿扫码状态 → CONFIRMED 后在 passport 页面内 POST 确认地址
  → 等长登录 Cookie 出现 → 返回 goofish 域全部 Cookie。

接口与 qr_login_lite.qrcode_login_lite 保持一致（回调 on_qr_url / on_status，返回 (cookies, account_info)），
调用方可以先用它，失败再退回 lite。
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Callable, Dict, Optional, Tuple

from loguru import logger

from utils.xianyu_utils import generate_device_id

LONG_LOGIN_COOKIES = ("havana_lgc2_77", "_hvn_lgc_", "havana_lgc_exp")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)
_LOGIN_PAGE = "https://www.goofish.com/im"

_BROWSER_ARGS = [
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--no-first-run",
    "--no-zygote",
    "--disable-blink-features=AutomationControlled",
    "--mute-audio",
]


class QRLoginBrowserUnavailable(RuntimeError):
    """浏览器起不来或没出二维码：调用方应退回纯 HTTP 扫码。"""


def _safe_call(cb: Optional[Callable[[str], None]], value: str, name: str) -> None:
    if cb is None:
        return
    try:
        cb(value)
    except Exception:
        logger.exception(f"{name} 回调抛异常")


async def _start_playwright():
    try:
        from XianyuAutoAsync import _start_playwright_safe  # Docker 下的事件循环修复
        return await _start_playwright_safe("qr_login_browser")
    except ImportError:
        from playwright.async_api import async_playwright
        return await async_playwright().start()


async def qrcode_login_browser(
    *,
    timeout: float = 240.0,
    on_qr_url: Optional[Callable[[str], None]] = None,
    on_status: Optional[Callable[[str], None]] = None,
    proxy: Optional[str] = None,
    qr_wait_timeout: float = 45.0,
    long_login_wait: float = 15.0,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """无头浏览器扫码登录。

    Raises:
        QRLoginBrowserUnavailable: 浏览器启动失败或 qr_wait_timeout 内没拿到二维码。
        TimeoutError: 二维码过期或用户没在 timeout 内确认。
    """
    playwright = await _start_playwright()
    if not playwright:
        raise QRLoginBrowserUnavailable("Playwright 启动失败")

    browser = None
    state: Dict[str, Any] = {
        "qr_url": None,
        "status": "",
        "confirm_url": None,
        "confirmed": False,
        "polls": 0,
    }
    pending: set = set()

    async def _handle_response(resp) -> None:
        url = resp.url
        try:
            if "passport.goofish.com/newlogin/qrcode/generate.do" in url:
                data = ((await resp.json()).get("content") or {}).get("data") or {}
                code = data.get("codeContent")
                if code and code != state["qr_url"]:
                    state["qr_url"] = code
                    logger.info("浏览器扫码：拿到登录二维码")
                    _safe_call(on_qr_url, code, "on_qr_url")
            elif "passport.goofish.com/newlogin/qrcode/query.do" in url:
                data = ((await resp.json()).get("content") or {}).get("data") or {}
                state["polls"] += 1
                status = str(data.get("qrCodeStatus") or "").upper()
                if status and status != state["status"]:
                    state["status"] = status
                    logger.info(f"浏览器扫码：二维码状态 {status}")
                    _safe_call(on_status, "SCANNED" if status == "SCANED" else status, "on_status")
                if status == "CONFIRMED":
                    dyn = ((data.get("feedbackPayload") or {}).get("dynamicUrl")) or {}
                    state["confirm_url"] = dyn.get("dialogConfirmLoginUrl")
                    state["confirmed"] = True
                    logger.info(
                        "浏览器扫码：已确认，"
                        + ("拿到「保持登录」确认地址" if state["confirm_url"] else "返回里没有「保持登录」确认地址")
                    )
        except Exception as exc:  # 响应体读不到不影响主流程
            logger.debug(f"浏览器扫码：解析响应失败 {url[:80]}: {exc}")

    def _on_response(resp) -> None:
        task = asyncio.ensure_future(_handle_response(resp))
        pending.add(task)
        task.add_done_callback(pending.discard)

    try:
        launch_kwargs: Dict[str, Any] = {"headless": True, "args": _BROWSER_ARGS}
        if proxy:
            launch_kwargs["proxy"] = {"server": proxy}
        try:
            browser = await playwright.chromium.launch(**launch_kwargs)
        except Exception as exc:
            raise QRLoginBrowserUnavailable(f"浏览器启动失败: {exc}") from exc

        context = await browser.new_context(
            user_agent=_UA,
            viewport={"width": 1280, "height": 900},
            locale="zh-CN",
        )
        page = await context.new_page()
        page.on("response", _on_response)

        try:
            await page.goto(_LOGIN_PAGE, wait_until="domcontentloaded", timeout=30000)
        except Exception as exc:
            raise QRLoginBrowserUnavailable(f"打开闲鱼登录页失败: {exc}") from exc

        # 1) 等二维码
        qr_deadline = time.time() + qr_wait_timeout
        while not state["qr_url"] and time.time() < qr_deadline:
            await asyncio.sleep(0.3)
        if not state["qr_url"]:
            raise QRLoginBrowserUnavailable("浏览器登录页没有生成二维码")

        # 2) 等扫码确认
        deadline = time.time() + timeout
        while not state["confirmed"] and time.time() < deadline:
            if state["status"] in ("EXPIRED", "CANCELED", "ERROR"):
                raise TimeoutError(f"二维码状态 {state['status']}，请重新扫码")
            await asyncio.sleep(0.3)
        if not state["confirmed"]:
            logger.warning(
                f"浏览器扫码：等待确认超时 最后状态={state['status'] or '无'} 收到状态查询={state['polls']}次"
            )
            raise TimeoutError("扫码超时，未完成登录")

        # 3) 选「保持登录」：在 passport 页面里 POST 确认地址（等同点「保持」按钮）
        if state["confirm_url"]:
            target_frame = next(
                (f for f in page.frames if "passport.goofish.com" in (f.url or "")),
                None,
            )
            try:
                if target_frame is None:
                    raise RuntimeError("找不到 passport 登录框")
                result = await target_frame.evaluate(
                    """async (url) => {
                        const r = await fetch(url, {
                            method: 'POST',
                            credentials: 'include',
                            headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                            body: 'deviceId=&pageTraceId=',
                        });
                        return r.status;
                    }""",
                    state["confirm_url"],
                )
                logger.info(f"浏览器扫码：已选择「保持登录」 status={result}")
            except Exception as exc:
                logger.warning(f"浏览器扫码：选择「保持登录」失败: {exc}")
        else:
            logger.warning("浏览器扫码：闲鱼没给「保持登录」选项，本次只能拿到短期登录态")

        # 4) 等 unb + 长登录 Cookie
        wait_until = time.time() + long_login_wait
        cookies_list = []
        while time.time() < wait_until:
            cookies_list = await context.cookies()
            names = {c["name"] for c in cookies_list}
            if "unb" in names and all(k in names for k in LONG_LOGIN_COOKIES):
                break
            await asyncio.sleep(0.5)
        cookies_list = await context.cookies()

        cookies: Dict[str, str] = {}
        for c in cookies_list:
            domain = c.get("domain") or ""
            if "goofish.com" in domain or "mmstat.com" in domain:
                # 同名时 .goofish.com 优先
                if c["name"] not in cookies or domain.startswith(".goofish.com"):
                    cookies[c["name"]] = c["value"]

        unb = cookies.get("unb", "")
        if not unb:
            raise RuntimeError("浏览器扫码确认后没有拿到 unb，登录失败")

        has_long = all(cookies.get(k) for k in LONG_LOGIN_COOKIES)
        if has_long:
            logger.info(f"浏览器扫码登录成功 unb={unb}，已拿到长登录票据")
        else:
            logger.warning(f"浏览器扫码登录成功 unb={unb}，但缺长登录票据，约 24 小时后会过期")

        account_info: Dict[str, Any] = {
            "unb": unb,
            "tracknick": cookies.get("tracknick", ""),
            "device_id": generate_device_id(unb),
            "long_login": has_long,
        }
        return cookies, account_info
    finally:
        for task in list(pending):
            task.cancel()
        # Docker 里 browser.close()/playwright.stop() 偶尔会一直不返回，加时限，避免扫码会话卡死
        try:
            if browser:
                await asyncio.wait_for(browser.close(), timeout=10)
        except Exception as exc:
            logger.warning(f"浏览器扫码：关闭浏览器超时或失败: {exc!r}")
        try:
            await asyncio.wait_for(playwright.stop(), timeout=10)
        except Exception as exc:
            logger.warning(f"浏览器扫码：关闭 Playwright 超时或失败: {exc!r}")
