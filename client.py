"""Re:Zero 中文 Fandom Wiki API 客户端（aiohttp 异步实现）。

参考 moegirl_wiki_plugin 的 aiohttp 用法，替换原先的 urllib + asyncio.to_thread。
"""

from __future__ import annotations

from typing import Any, List

import aiohttp

from .config_model import PLUGIN_VERSION

_WIKI_BASE = "https://rezero.fandom.com/zh"
_API = _WIKI_BASE + "/api.php"
ARTICLE_BASE = _WIKI_BASE + "/wiki/"
_UA = "MaiBot-ReZeroWiki/%s" % PLUGIN_VERSION


class RezeroWikiError(RuntimeError):
    """Re:Zero Wiki 接口调用失败。"""


class RezeroWikiClient:
    """Re:Zero 中文 Fandom Wiki 客户端（异步，免登录公开接口）。"""

    def __init__(self, timeout: int = 10) -> None:
        self.timeout = timeout

    async def _get(self, params: dict[str, Any]) -> Any:
        params = dict(params, format="json")
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        headers = {"User-Agent": _UA, "Accept": "application/json"}
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(_API, params=params, headers=headers) as resp:
                    if resp.status != 200:
                        raise RezeroWikiError(f"HTTP {resp.status}")
                    return await resp.json(content_type=None)
        except aiohttp.ClientError as exc:
            raise RezeroWikiError(f"网络请求失败：{exc}") from exc

    # ── 搜索 / 标题探测 / 解析 ─────────────────────────────────────────

    async def search(self, query: str, *, limit: int = 10) -> List[str]:
        """全文搜索，返回相关条目标题（按相关度排序）。"""
        data = await self._get({
            "action": "query", "list": "search", "srsearch": query, "srlimit": limit,
        })
        return [h.get("title", "") for h in (data.get("query", {}).get("search") or []) if h.get("title")]

    async def probe_titles(self, query: str) -> List[str]:
        """直接探测若干显式候选标题是否存在（解析重定向），命中的优先级最高。"""
        cands = [query] + [f"{p}:{query}" for p in ("术语", "角色", "组织", "地点", "生物", "势力")]
        data = await self._get({"action": "query", "titles": "|".join(cands), "redirects": "1"})
        pages = data.get("query", {}).get("pages", {}) or {}
        out: List[str] = []
        for pid, page in pages.items():
            try:
                exists = int(pid) > 0 and "missing" not in page
            except (TypeError, ValueError):
                exists = "missing" not in page
            if exists and page.get("title"):
                out.append(page["title"])
        return out

    async def page_html(self, title: str) -> str:
        """获取整篇条目的渲染 HTML（统一转简体）。"""
        data = await self._get({
            "action": "parse", "page": title, "prop": "text",
            "redirects": "1", "variant": "zh-hans",
        })
        return (data.get("parse", {}).get("text", {}) or {}).get("*", "") or ""

    async def random_titles(self, *, count: int = 12) -> List[str]:
        """随机抽取主命名空间页面标题。"""
        data = await self._get({
            "action": "query", "list": "random", "rnnamespace": "0", "rnlimit": str(count),
        })
        return [r.get("title", "") for r in (data.get("query", {}).get("random") or []) if r.get("title")]
