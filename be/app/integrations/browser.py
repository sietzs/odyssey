from __future__ import annotations

import asyncio
import ipaddress
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

from .settings import BrowserToolRequest


MAX_PAGE_BYTES = 2_000_000
MAX_TEXT_CHARS = 100_000


def browser_error(error: Exception) -> str:
    if "Executable doesn't exist" in str(error):
        # The Python package ships without a browser; say so plainly instead of a
        # launch trace the model keeps retrying against.
        return (
            "The browser is not installed on this machine, so the browser tool is unavailable. "
            "Do not retry it; continue without a browser. (Setup: `uv run playwright install chromium` in be/.)"
        )
    return str(error)[:1_000]


class BrowserAdapter:
    def __init__(self):
        self.pages: dict[str, Any] = {}
        self.contexts: dict[str, Any] = {}
        self.statuses: dict[str, int | None] = {}
        self._playwright: Any = None
        self._browser: Any = None
        self._lock = asyncio.Lock()

    async def execute(
        self,
        scope: str,
        arguments: dict[str, Any],
        screenshot_path: Path | None = None,
    ) -> dict[str, Any]:
        request = BrowserToolRequest.from_dict(arguments)
        if request.action == "open_url":
            return await self._open(scope, request.url or "")
        page = self.pages.get(scope)
        if page is None:
            return {"ok": False, "error": "Open a URL before using the browser page."}
        try:
            if request.action == "click":
                await page.locator(request.selector).click(timeout=10_000)
                self.statuses[scope] = None
                return {"ok": True, "action": "click", **await self._read(scope, page)}
            if request.action == "type_text":
                await page.locator(request.selector).fill(request.text or "", timeout=10_000)
                return {
                    "ok": True,
                    "action": "type_text",
                    "characters": len(request.text or ""),
                    **await self._read(scope, page),
                }
            if request.action == "screenshot":
                return await self._screenshot(page, screenshot_path)
            return {"ok": True, **await self._read(scope, page)}
        except (PlaywrightError, OSError, ValueError) as error:
            return {"ok": False, "error": browser_error(error)}

    async def _page(self, scope: str):
        if scope in self.pages:
            return self.pages[scope]
        async with self._lock:
            if scope in self.pages:
                return self.pages[scope]
            if self._playwright is None:
                self._playwright = await async_playwright().start()
                try:
                    self._browser = await self._playwright.chromium.launch(headless=True)
                except Exception:
                    await self._playwright.stop()
                    self._playwright = None
                    raise
            context = await self._browser.new_context(
                accept_downloads=False,
                service_workers="block",
                viewport={"width": 1280, "height": 720},
            )
            await context.route("**/*", self._guard_request)
            page = await context.new_page()
            self.contexts[scope] = context
            self.pages[scope] = page
            self.statuses[scope] = None
            return page

    async def _guard_request(self, route) -> None:
        try:
            await require_public_or_loopback(route.request.url)
        except (ValueError, OSError):
            await route.abort("blockedbyclient")
        else:
            await route.continue_()

    async def _open(self, scope: str, url: str) -> dict[str, Any]:
        await require_public_or_loopback(url)
        try:
            page = await self._page(scope)
            response = await page.goto(url, wait_until="commit", timeout=30_000)
            if response is None:
                return {"ok": False, "error": "The browser did not receive a response."}
            headers = await response.all_headers()
            content_length = headers.get("content-length")
            if content_length and int(content_length) > MAX_PAGE_BYTES:
                await self.close(scope)
                return {"ok": False, "error": "Page exceeded the 2 MB browser limit."}
            content_type = headers.get("content-type", "").lower()
            allowed = (
                "text/",
                "application/json",
                "application/xml",
                "application/xhtml+xml",
            )
            if content_type and not content_type.startswith(allowed):
                return {
                    "ok": False,
                    "error": f"Unsupported content type: {content_type}",
                }
            self.statuses[scope] = response.status
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=30_000)
            except PlaywrightTimeoutError:
                pass
            return {"ok": True, **await self._read(scope, page)}
        except (PlaywrightError, OSError, ValueError) as error:
            return {"ok": False, "error": browser_error(error)}

    async def _read(self, scope: str, page) -> dict[str, Any]:
        text = await page.locator("body").inner_text(timeout=10_000)
        if len(text.encode()) > MAX_PAGE_BYTES:
            raise ValueError("Page exceeded the 2 MB browser limit.")
        result: dict[str, Any] = {
            "url": page.url,
            "title": await page.title(),
            "text": text[:MAX_TEXT_CHARS],
            "truncated": len(text) > MAX_TEXT_CHARS,
        }
        if self.statuses.get(scope) is not None:
            result["status"] = self.statuses[scope]
        return result

    async def _screenshot(self, page, path: Path | None) -> dict[str, Any]:
        if path is None:
            return {"ok": False, "error": "A screenshot output path is required."}
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = await page.screenshot(type="png", full_page=False)
        if len(payload) > MAX_PAGE_BYTES:
            return {"ok": False, "error": "Screenshot exceeded the 2 MB browser limit."}
        path.write_bytes(payload)
        viewport = page.viewport_size or {}
        return {
            "ok": True,
            "action": "screenshot",
            "url": page.url,
            "bytes": len(payload),
            "width": viewport.get("width"),
            "height": viewport.get("height"),
        }

    async def close(self, scope: str) -> None:
        async with self._lock:
            self.pages.pop(scope, None)
            self.statuses.pop(scope, None)
            context = self.contexts.pop(scope, None)
            if context is not None:
                await context.close()
            if not self.contexts and self._browser is not None:
                await self._browser.close()
                await self._playwright.stop()
                self._browser = None
                self._playwright = None


async def require_public_or_loopback(url: str) -> None:
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if parsed.scheme not in {"http", "https"} or not host:
        raise ValueError("Only HTTP and HTTPS browser URLs are allowed.")
    if host in {"localhost", "127.0.0.1", "::1"}:
        return
    try:
        addresses = await asyncio.to_thread(
            socket.getaddrinfo,
            host,
            parsed.port or (443 if parsed.scheme == "https" else 80),
        )
    except OSError as error:
        raise ValueError("Browser host could not be resolved.") from error
    for address in {item[4][0] for item in addresses}:
        if not ipaddress.ip_address(address).is_global:
            raise ValueError("Browser access to private or local network addresses is blocked.")
