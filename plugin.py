"""Re:从零开始的异世界生活 资料查询插件 — 入口文件

对接 Re:Zero 中文 Fandom Wiki（rezero.fandom.com/zh）的公开 MediaWiki 接口，
为 MaiBot 提供三类能力：
  1. 词条查询：角色人设 + 性格 + 背景/经历 + 能力 + 关键资料（/re0 <关键词>）
  2. 词条搜索：按关键词列出相关条目，便于定位准确词条名（/re0搜 <关键词>）
  3. 随机词条：随机抽一个角色/术语词条，适合聊天调剂（/re0随机）

v1.3.0 改进（参考 moegirl_wiki_plugin）：
  - 模块化拆分：client / parser / models / config_model
  - aiohttp 异步 HTTP 替换 urllib + asyncio.to_thread
  - 查询归一化：去除"请问""是谁"等口语前后缀
  - TTL 本地缓存：避免重复请求同一词条
  - Tool 增加 mode 参数：summary / candidates 双模式

数据来源：Re:Zero 中文 Fandom Wiki，内容版权归原作者及各贡献者所有（CC-BY-SA）。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from maibot_sdk import Command, HookHandler, MaiBotPlugin, Tool
from maibot_sdk.types import HookMode, HookOrder, ToolParameterInfo, ToolParamType

from .client import ARTICLE_BASE, RezeroWikiClient, RezeroWikiError
from .config_model import PLUGIN_VERSION, RezeroWikiConfig
from .models import LookupResult
from .parser import (
    PageExtractor,
    _clip,
    _lead_text,
    _prefix,
    _section_text,
    format_entry,
    format_search,
    normalize_query,
    rank_pool,
)

logger = logging.getLogger(__name__)

# 主线章节页：Fandom 上以「小说:N章」承载每一章的概述与梗概
_ARC_PAGE_FMT = "小说:%d章"
_OUTLINE_HEADER = (
    "【Re:Zero 章节梗概·参考资料】以下是《Re:从零开始的异世界生活》按主线章(Arc)划分的剧情概要，"
    "仅供你把握整体剧情脉络与时间线；回答涉及具体人物、关系或设定细节时，"
    "请调用 query_rezero_wiki 工具核对真实资料，不要仅凭以下概要臆测。"
)

# smart 注入门控关键词
_REZERO_MARKERS = (
    "re0", "re:0", "rezero", "re:zero", "从零开始", "异世界生活", "瑞零",
    "菜月", "昴", "爱蜜莉雅", "艾米莉雅", "艾蜜莉雅", "雷姆", "拉姆", "碧翠丝", "贝阿朵",
    "艾姬多娜", "围巾多娜", "多娜狐", "罗兹瓦尔", "菲鲁特", "普莉希拉", "库珥修", "库柳修",
    "安娜塔西亚", "尤里乌斯", "由里乌斯", "莱因哈鲁特", "felt", "emilia", "subaru", "rem",
    "魔女教", "死亡回归", "死归", "王选", "嫉妒魔女", "大罪魔女", "大罪司教", "权能", "魔女因子",
    "白鲸", "圣域", "贤者塔", "暴食", "怠惰", "强欲", "傲慢", "色欲", "愤怒", "暴怒",
    "精灵", "龙历", "卢克尼卡", "佛拉基亚", "帕克", "厄齐多娜",
    "486", "emt", "6154", "贝蒂", "beako", "拉姆酱", "莎缇拉", "satella",
)


def _mentions_rezero(*texts: str) -> bool:
    hay = " ".join(str(t or "") for t in texts).lower()
    return any(mk in hay for mk in _REZERO_MARKERS)


# ═══════════════════════════════════════════════════════════════════════
# TTL 缓存（参考 moegirl_wiki_plugin）
# ═══════════════════════════════════════════════════════════════════════


class _TTLCache:
    """简单 TTL 缓存，按 key 缓存查询结果。超过 max_entries 时淘汰最旧条目。"""

    def __init__(self, ttl: int = 300, max_entries: int = 64) -> None:
        self.ttl = ttl
        self.max_entries = max_entries
        self._store: Dict[str, Tuple[float, Any]] = {}

    def get(self, key: str) -> Optional[Any]:
        if self.ttl <= 0:
            return None
        entry = self._store.get(key)
        if entry is None:
            return None
        ts, value = entry
        if time.monotonic() - ts > self.ttl:
            self._store.pop(key, None)
            return None
        return value

    def put(self, key: str, value: Any) -> None:
        if self.ttl <= 0:
            return
        # 淘汰最旧
        if len(self._store) >= self.max_entries:
            oldest_key = min(self._store, key=lambda k: self._store[k][0])
            self._store.pop(oldest_key, None)
        self._store[key] = (time.monotonic(), value)

    def clear(self) -> None:
        self._store.clear()


# ═══════════════════════════════════════════════════════════════════════
# 主插件类
# ═══════════════════════════════════════════════════════════════════════


class RezeroWikiPlugin(MaiBotPlugin):
    """Re:从零开始的异世界生活 资料查询插件。"""

    config_model = RezeroWikiConfig

    def __init__(self) -> None:
        super().__init__()
        self._outline_cache: str = ""
        self._outline_building: bool = False
        self._outline_lock = asyncio.Lock()
        self._query_cache = _TTLCache()

    # ── 生命周期 ──────────────────────────────────────────────────────

    async def on_load(self) -> None:
        self._query_cache = _TTLCache(
            ttl=self.config.cache.ttl_seconds,
            max_entries=self.config.cache.max_entries,
        )
        try:
            asyncio.create_task(self._ensure_outline())
        except RuntimeError:
            pass
        logger.info("Re:Zero 资料查询插件(v%s) 初始化完成。", PLUGIN_VERSION)

    async def on_unload(self) -> None:
        self._outline_cache = ""
        self._query_cache.clear()
        logger.info("Re:Zero 资料查询插件已卸载。")

    async def on_config_update(self, scope: str, config_data: dict, version: str) -> None:
        if scope == "self":
            self._query_cache = _TTLCache(
                ttl=self.config.cache.ttl_seconds,
                max_entries=self.config.cache.max_entries,
            )
            logger.info("Re:Zero 资料查询插件配置已更新: version=%s", version)

    # ── 内部辅助 ──────────────────────────────────────────────────────

    def _client(self) -> RezeroWikiClient:
        return RezeroWikiClient(timeout=self.config.network.timeout)

    async def _resolve(self, query: str) -> List[str]:
        """把关键词解析为按相关度排序的候选条目标题。"""
        query = normalize_query(query)
        if not query:
            return []

        # 检查缓存
        cache_key = f"resolve:{query}"
        cached = self._query_cache.get(cache_key)
        if cached is not None:
            return cached

        client = self._client()
        explicit = await client.probe_titles(query)
        search = await client.search(query, limit=self.config.display.search_limit)
        result = rank_pool(query, explicit, search)

        self._query_cache.put(cache_key, result)
        return result

    async def _build_entry(self, query: str, *, budget: int) -> Tuple[Optional[str], List[str]]:
        """解析关键词到最佳条目并抓取内容组装详情文本。"""
        pool = await self._resolve(query)
        if not pool:
            return None, []

        best = pool[0]

        # 页面 HTML 缓存
        cache_key = f"html:{best}"
        html = self._query_cache.get(cache_key)
        if html is None:
            html = await self._client().page_html(best)
            self._query_cache.put(cache_key, html)

        ext = PageExtractor()
        ext.feed(html)
        d = self.config.display
        text = format_entry(
            best, ext, pool,
            max_fields=d.max_fields, total_budget=budget,
            section_cap=d.section_chars, show_candidates=d.show_candidates,
        )
        return text, pool

    async def _random_entry(self) -> Optional[str]:
        """随机抽一个角色/术语主词条并返回详情。"""
        client = self._client()
        good = ("角色", "术语", "组织", "地点", "生物", "势力")
        pick: Optional[str] = None
        for _ in range(4):
            titles = await client.random_titles(count=30)
            pick = next((t for t in titles if _prefix(t) in good and "/" not in t), None)
            if pick:
                break
        if pick is None:
            return None
        html = await client.page_html(pick)
        ext = PageExtractor()
        ext.feed(html)
        d = self.config.display
        return format_entry(
            pick, ext, [],
            max_fields=d.max_fields, total_budget=d.max_chars,
            section_cap=d.section_chars, show_candidates=False,
        )

    # ── 主线章节梗概 ──────────────────────────────────────────────────

    async def _build_outline(self) -> str:
        client = self._client()
        o = self.config.outline
        lines: List[str] = [_OUTLINE_HEADER]
        found = 0
        for n in range(1, o.arc_max + 1):
            try:
                html = await client.page_html(_ARC_PAGE_FMT % n)
            except Exception:  # noqa: BLE001
                continue
            if not html:
                continue
            ext = PageExtractor()
            ext.feed(html)
            text = _section_text(ext, ("概述", "概要", "简介")) or _lead_text(ext) \
                or _section_text(ext, ("梗概",))
            text = re.sub(r"\s+", " ", text).strip()
            if len(text) < 12:
                continue
            found += 1
            lines.append(f"【第{n}章】{_clip(text, o.arc_chars)}")
        return "\n".join(lines) if found else ""

    async def _ensure_outline(self) -> str:
        if self._outline_cache:
            return self._outline_cache
        async with self._outline_lock:
            if self._outline_cache:
                return self._outline_cache
            self._outline_building = True
            try:
                self._outline_cache = await self._build_outline()
            except Exception as exc:  # noqa: BLE001
                logger.error("构建 Re:Zero 章节梗概失败: %s", exc, exc_info=True)
                self._outline_cache = ""
            finally:
                self._outline_building = False
            return self._outline_cache

    async def _arc_detail(self, arc_no: int) -> Optional[str]:
        d = self.config.display
        o = self.config.outline
        try:
            html = await self._client().page_html(_ARC_PAGE_FMT % arc_no)
        except Exception:  # noqa: BLE001
            return None
        if not html:
            return None
        ext = PageExtractor()
        ext.feed(html)
        overview = _section_text(ext, ("概述", "概要", "简介")) or _lead_text(ext)
        synopsis = _section_text(ext, ("梗概",))
        if not overview and not synopsis:
            return None
        lines = [f"📖 《Re:Zero》第{arc_no}章 剧情梗概"]
        if overview:
            lines += ["", _clip(overview, max(o.arc_chars, 400))]
        if synopsis:
            lines += ["", "— 详细梗概 —", _clip(synopsis, d.max_chars)]
        import urllib.parse
        lines.append(f"（来源：Re:Zero 中文 Wiki · {ARTICLE_BASE}{urllib.parse.quote(_ARC_PAGE_FMT % arc_no)}）")
        return "\n".join(lines)

    # ── 命令：词条查询 ─────────────────────────────────────────────────

    @Command(
        "rezero_wiki_lookup",
        description="查询 Re:Zero（从零开始的异世界生活）角色/术语/设定词条。格式：/re0 <关键词>",
        pattern=r"^[/／](?:re0|RE0|Re0|瑞零)\s+(.+)$",
        aliases=["瑞零查", "查瑞零"],
    )
    async def handle_lookup(self, stream_id: str = "", text: str = "", **kwargs: Any):
        m = re.match(r"^(?:[/／](?:re0|RE0|Re0|瑞零)|瑞零查|查瑞零)\s*(.+)$", (text or "").strip())
        query = m.group(1).strip() if m else ""
        if not query:
            await self.ctx.send.text("用法：/re0 <关键词>，例如 /re0 爱蜜莉雅 或 /re0 魔女教", stream_id)
            return False, "缺少关键词", 1
        try:
            detail, _pool = await self._build_entry(query, budget=self.config.display.max_chars)
        except RezeroWikiError as exc:
            await self.ctx.send.text(f"❌ 查询失败：{exc}", stream_id)
            return False, "查询失败", 1
        except Exception as exc:  # noqa: BLE001
            logger.error("Re:Zero 词条查询异常: %s", exc, exc_info=True)
            await self.ctx.send.text("❌ 查询出错，请稍后再试", stream_id)
            return False, "查询异常", 1
        if detail is None:
            await self.ctx.send.text(
                f"❌ 没找到「{query}」相关的 Re:Zero 词条，换个关键词或用 /re0搜 {query} 搜搜看。",
                stream_id,
            )
            return False, "未找到词条", 1
        await self.ctx.send.text(detail, stream_id)
        return True, "词条查询完成", 1

    # ── 命令：词条搜索 ─────────────────────────────────────────────────

    @Command(
        "rezero_wiki_search",
        description="搜索 Re:Zero 相关词条，列出候选条目名。格式：/re0搜 <关键词>",
        pattern=r"^[/／](?:re0|RE0|Re0|瑞零)(?:搜索|搜)\s+(.+)$",
        aliases=[],
    )
    async def handle_search(self, stream_id: str = "", text: str = "", **kwargs: Any):
        m = re.match(r"^[/／](?:re0|RE0|Re0|瑞零)(?:搜索|搜)\s+(.+)$", (text or "").strip())
        query = m.group(1).strip() if m else ""
        if not query:
            await self.ctx.send.text("用法：/re0搜 <关键词>，例如 /re0搜 魔女", stream_id)
            return False, "缺少关键词", 1
        try:
            titles = await self._resolve(query)
        except Exception as exc:  # noqa: BLE001
            logger.error("Re:Zero 词条搜索异常: %s", exc, exc_info=True)
            await self.ctx.send.text("❌ 搜索出错，请稍后再试", stream_id)
            return False, "搜索异常", 1
        await self.ctx.send.text(format_search(query, titles, limit=self.config.display.search_limit), stream_id)
        return True, "词条搜索完成", 1

    # ── 命令：随机词条 ─────────────────────────────────────────────────

    @Command(
        "rezero_wiki_random",
        description="随机抽取一个 Re:Zero 角色/术语词条。格式：/re0随机",
        pattern=r"^[/／](?:re0|RE0|Re0|瑞零)随机$",
        aliases=[],
    )
    async def handle_random(self, stream_id: str = "", **kwargs: Any):
        try:
            detail = await self._random_entry()
        except Exception as exc:  # noqa: BLE001
            logger.error("Re:Zero 随机词条异常: %s", exc, exc_info=True)
            await self.ctx.send.text("❌ 抽取出错，请稍后再试", stream_id)
            return False, "随机异常", 1
        if detail is None:
            await self.ctx.send.text("❌ 没抽到合适的词条，再试一次吧", stream_id)
            return False, "无随机结果", 1
        await self.ctx.send.text("🎲 随机词条\n" + detail, stream_id)
        return True, "随机词条完成", 1

    # ── 命令：主线章节梗概 ─────────────────────────────────────────────

    @Command(
        "rezero_wiki_outline",
        description="查看 Re:Zero 主线章节梗概总览或某一章详情。格式：/re0剧情 [章号]",
        pattern=r"^[/／](?:re0|RE0|Re0|瑞零)剧情(?:\s+(\d+))?$",
        aliases=[],
    )
    async def handle_outline(self, stream_id: str = "", text: str = "", **kwargs: Any):
        m = re.match(r"^[/／](?:re0|RE0|Re0|瑞零)剧情(?:\s+(\d+))?$", (text or "").strip())
        arc_str = (m.group(1) if (m and m.group(1)) else "")
        try:
            if arc_str:
                detail = await self._arc_detail(int(arc_str))
                if detail is None:
                    await self.ctx.send.text(f"❌ 没找到第{arc_str}章的梗概（章号可能超出范围）", stream_id)
                    return False, "无该章节", 1
                await self.ctx.send.text(detail, stream_id)
            else:
                outline = await self._ensure_outline()
                if not outline:
                    await self.ctx.send.text("❌ 暂时取不到章节梗概，请稍后再试", stream_id)
                    return False, "无梗概", 1
                await self.ctx.send.text(outline, stream_id)
        except Exception as exc:  # noqa: BLE001
            logger.error("Re:Zero 章节梗概查询异常: %s", exc, exc_info=True)
            await self.ctx.send.text("❌ 查询出错，请稍后再试", stream_id)
            return False, "梗概异常", 1
        return True, "章节梗概完成", 1

    # ── Hook：章节梗概常驻上下文注入 ──────────────────────────────────

    @HookHandler(
        "maisaka.replyer.before_request",
        name="rezero_inject_outline",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def hook_inject_outline(self, **kwargs: Any):
        """在 replyer 发起请求前，把 Re:Zero 主线章节梗概追加进 extra_prompt。"""
        try:
            mode = (self.config.outline.inject_mode or "smart").strip().lower()
            if mode == "off":
                return None
            outline = self._outline_cache
            if not outline:
                if not self._outline_building:
                    asyncio.create_task(self._ensure_outline())
                return None
            if mode not in ("always", "smart"):
                mode = "smart"
            if mode == "smart" and not _mentions_rezero(
                kwargs.get("reference_info"), kwargs.get("reply_reason")
            ):
                return None
            prev = str(kwargs.get("extra_prompt") or "")
            kwargs["extra_prompt"] = (prev + "\n\n" + outline) if prev.strip() else outline
            return {"action": "continue", "modified_kwargs": kwargs}
        except Exception:  # noqa: BLE001
            return None

    # ── 工具：供机器人在对话中自主调用 ────────────────────────────────

    @Tool(
        "query_rezero_wiki",
        description=(
            "查询《Re:从零开始的异世界生活》(Re:Zero) 角色/术语/设定/地点/组织的真实资料，"
            "返回该条目的简介、性格、背景与经历、能力及关键属性。"
            "只要对话涉及 Re:Zero 的任意人物、剧情、设定、人物关系，都应先调用本工具核对，再据此回答或吐槽；"
            "切勿凭记忆作答——Re:Zero 设定庞杂、人物众多，且常有同名或译名差异，仅凭印象极易张冠李戴。"
            "若问题涉及两个角色的关系，可分别对两者各查询一次。"
            "若只是想把握剧情脉络或某事件属于第几章，可改用 query_rezero_story_outline。"
        ),
        parameters=[
            ToolParameterInfo(
                name="keyword", param_type=ToolParamType.STRING, required=True,
                description="要查询的角色名/术语/设定名，如 爱蜜莉雅、雷姆、围巾多娜、魔女教、死亡回归",
            ),
            ToolParameterInfo(
                name="mode", param_type=ToolParamType.STRING, required=False,
                description="查询模式：summary（返回主词条详细信息，默认）或 candidates（返回候选列表）",
                enum_values=["summary", "candidates"],
                default="summary",
            ),
        ],
    )
    async def tool_query_wiki(self, keyword: str = "", mode: str = "summary", **kwargs: Any):
        keyword = (keyword or "").strip()
        if not keyword:
            return {"name": "query_rezero_wiki", "content": "未提供要查询的关键词"}

        mode = (mode or "summary").strip()
        if mode not in ("summary", "candidates"):
            mode = "summary"

        try:
            if mode == "candidates":
                titles = await self._resolve(keyword)
                return {
                    "name": "query_rezero_wiki",
                    "content": format_search(keyword, titles, limit=self.config.display.search_limit),
                }

            detail, _pool = await self._build_entry(keyword, budget=self.config.display.tool_max_chars)
        except Exception as exc:  # noqa: BLE001
            logger.error("工具查询 Re:Zero 词条失败: %s", exc, exc_info=True)
            return {"name": "query_rezero_wiki", "content": f"查询 Re:Zero 词条失败：{exc}"}

        return {
            "name": "query_rezero_wiki",
            "content": detail or (
                f"Wiki 中没找到「{keyword}」的精确词条，可能是译名不同，"
                f"可改用 mode=candidates 搜索近似条目名后再查。"
            ),
        }

    @Tool(
        "search_rezero_wiki",
        description=(
            "在《Re:从零开始的异世界生活》(Re:Zero) Wiki 中按关键词搜索相关条目，返回候选条目名与类型。"
            "当不确定准确的角色/术语名称（译名差异、昵称、模糊记忆）时，先用本工具找到正确条目名，"
            "再用 query_rezero_wiki 查看详情。"
        ),
        parameters=[
            ToolParameterInfo(
                name="keyword", param_type=ToolParamType.STRING, required=True,
                description="搜索关键词，如 魔女、骑士、精灵、王选、多娜狐",
            ),
        ],
    )
    async def tool_search_wiki(self, keyword: str = "", **kwargs: Any):
        keyword = (keyword or "").strip()
        if not keyword:
            return {"name": "search_rezero_wiki", "content": "未提供搜索关键词"}
        try:
            titles = await self._resolve(keyword)
        except Exception as exc:  # noqa: BLE001
            logger.error("工具搜索 Re:Zero 词条失败: %s", exc, exc_info=True)
            return {"name": "search_rezero_wiki", "content": f"搜索 Re:Zero 词条失败：{exc}"}
        return {
            "name": "search_rezero_wiki",
            "content": format_search(keyword, titles, limit=self.config.display.search_limit),
        }

    @Tool(
        "query_rezero_story_outline",
        description=(
            "获取《Re:从零开始的异世界生活》(Re:Zero) 按主线章(Arc)划分的剧情梗概总览，"
            "用于把握整体剧情脉络、时间线与各章主题，快速判断某事件/人物属于第几章。"
            "聊到 Re:Zero 剧情走向、章节顺序、『某段剧情发生在哪一章』时调用；"
            "需要具体人物/设定细节，再用 query_rezero_wiki 查对应词条。"
        ),
        parameters=[
            ToolParameterInfo(
                name="arc", param_type=ToolParamType.STRING, required=False,
                description="章号（如 4）；留空返回全部主线章节总览",
            ),
        ],
    )
    async def tool_query_outline(self, arc: str = "", **kwargs: Any):
        arc = str(arc or "").strip()
        try:
            if arc.isdigit():
                detail = await self._arc_detail(int(arc))
                return {
                    "name": "query_rezero_story_outline",
                    "content": detail or f"未找到第{arc}章的梗概",
                }
            outline = await self._ensure_outline()
        except Exception as exc:  # noqa: BLE001
            logger.error("工具查询章节梗概失败: %s", exc, exc_info=True)
            return {"name": "query_rezero_story_outline", "content": f"查询章节梗概失败：{exc}"}
        return {
            "name": "query_rezero_story_outline",
            "content": outline or "暂时取不到章节梗概",
        }


# ═══════════════════════════════════════════════════════════════════════
# 工厂函数
# ═══════════════════════════════════════════════════════════════════════


def create_plugin() -> RezeroWikiPlugin:
    """创建 Re:Zero 资料查询插件实例。"""
    return RezeroWikiPlugin()
