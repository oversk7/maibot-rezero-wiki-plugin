"""Re:从零开始的异世界生活 资料查询插件 — 入口文件

对接 Re:Zero 中文 Fandom Wiki（rezero.fandom.com/zh）的公开 MediaWiki 接口，
为 MaiBot 提供三类能力：
  1. 词条查询：角色人设 + 性格 + 背景/经历 + 能力 + 关键资料（/re0 <关键词>）
  2. 词条搜索：按关键词列出相关条目，便于定位准确词条名（/re0搜 <关键词>）
  3. 随机词条：随机抽一个角色/术语词条，适合聊天调剂（/re0随机）

设计说明：
  - 全程使用 Fandom 公开的 MediaWiki API（action=parse / query），无需任何账号或签名。
  - 仅依赖 Python 标准库（urllib + html.parser + re），无第三方依赖。
  - 抓取整篇条目（导语 + 信息框 + 正文分节），按「性格/背景/经历」等优先级裁剪，
    使机器人能了解真正的剧情与人物关系，而不只是信息框卡片。
  - 解析时保留中文（ruby 的 <rb>），剔除日文注音(<rt>)、引用、导航、模板噪音，
    并通过 variant=zh-hans 统一输出为简体中文。
  - 仅使用 maibot_sdk，不导入 src.*；输出为纯文本。

数据来源：Re:Zero 中文 Fandom Wiki，内容版权归原作者及各贡献者所有（CC-BY-SA）。
本插件仅作个人/社区查询便利之用。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

from maibot_sdk import Command, Field, HookHandler, MaiBotPlugin, PluginConfigBase, Tool
from maibot_sdk.types import HookMode, HookOrder, ToolParameterInfo, ToolParamType

logger = logging.getLogger(__name__)

PLUGIN_VERSION = "1.2.1"

# ═══════════════════════════════════════════════════════════════════════
# Wiki 接口常量
# ═══════════════════════════════════════════════════════════════════════

_WIKI_BASE = "https://rezero.fandom.com/zh"
_API = _WIKI_BASE + "/api.php"
_ARTICLE_BASE = _WIKI_BASE + "/wiki/"
_UA = "Mozilla/5.0 (compatible; MaiBot-ReZeroWiki/%s)" % PLUGIN_VERSION

# 词条标题前缀（Fandom 用 "前缀:页名" 命名约定，均位于主命名空间 ns0）
_PREFIX_PRIORITY = {
    "术语": 10, "角色": 10, "组织": 9, "地点": 9, "生物": 9, "势力": 9,
    "小说": 2, "动画": 2, "游戏": 2, "漫画": 2, "音乐": 1, "广播剧": 1,
}
_PREFIX_NOISE = {"存档", "分类", "模板", "文件", "用户", "讨论", "帮助", "MediaWiki"}
_PREFIX_LABEL = {
    "术语": "词条", "角色": "角色", "组织": "组织", "地点": "地点", "生物": "生物",
    "势力": "势力", "小说": "小说", "动画": "动画", "游戏": "游戏", "漫画": "漫画",
    "音乐": "音乐", "广播剧": "广播剧", "存档": "档案",
}

# 资料栏中价值较低的字段（翻译/配音/媒体首登/书号等），予以剔除。
_NOISE_LABELS = {
    "日文", "日文假名", "假名", "罗马字", "罗马音", "英译", "英文", "台版译名", "港版译名",
    "日语", "英语", "国语（台湾）", "國語（臺灣）", "华语（香港）", "華語（香港）", "配音", "声优", "聲優",
    "动画", "動畫", "小说", "小說", "漫画", "漫畫", "游戏", "遊戲", "广播剧", "廣播劇", "音乐", "音樂",
    "封面角色", "繁体中文", "简体中文", "繁體中文", "簡體中文", "韩语", "韓語",
    "波兰语", "波蘭語", "西班牙语", "法语", "德语", "意大利语", "俄语", "ISBN",
}

# 正文分节：始终丢弃的噪音小节
_SKIP_SECTIONS = {
    "参考", "参考资料", "參考", "參考資料", "注释", "註釋", "注释与外部链接", "註釋與外部連結",
    "外部链接", "外部連結", "来源", "來源", "画廊", "畫廊", "图库", "圖庫", "猫语", "貓語",
    "相关", "相關", "相关条目", "相關條目", "相关页面", "导航", "導航", "脚注", "腳註", "引用",
}
# 正文分节优先级（值越小越优先纳入；用于在字数预算内取舍）
_SECTION_PRIORITY = {
    "简介": 1, "簡介": 1, "概要": 1, "性格": 1, "個性": 1, "个性": 1,
    "背景": 2, "角色经历": 2, "角色經歷": 2, "经历": 2, "經歷": 2, "剧情": 2, "劇情": 2,
    "故事": 2, "生平": 2,
    "外貌": 3, "外表": 3, "样貌": 3,
    "能力": 4, "权能": 4, "權能": 4, "战力": 4, "戰力": 4, "技能": 4,
    "你知道吗": 5, "你知道嗎": 5, "趣闻": 5, "趣聞": 5, "琐事": 5, "瑣事": 5,
    "语录": 5, "語錄": 5, "台词": 5, "台詞": 5,
}


# 主线章节(Arc)页：Fandom 上以「小说:N章」承载每一章的概述与梗概
_ARC_PAGE_FMT = "小说:%d章"
_OUTLINE_HEADER = (
    "【Re:Zero 章节梗概·参考资料】以下是《Re:从零开始的异世界生活》按主线章(Arc)划分的剧情概要，"
    "仅供你把握整体剧情脉络与时间线；回答涉及具体人物、关系或设定细节时，"
    "请调用 query_rezero_wiki 工具核对真实资料，不要仅凭以下概要臆测。"
)
# “smart”注入模式下，用于判断对话是否与 Re:Zero 相关的关键词（命中才注入）
_REZERO_MARKERS = (
    "re0", "re:0", "rezero", "re:zero", "从零开始", "异世界生活", "瑞零",
    "菜月", "昴", "爱蜜莉雅", "艾米莉雅", "艾蜜莉雅", "雷姆", "拉姆", "碧翠丝", "贝阿朵",
    "艾姬多娜", "围巾多娜", "多娜狐", "罗兹瓦尔", "菲鲁特", "普莉希拉", "库珥修", "库柳修",
    "安娜塔西亚", "尤里乌斯", "由里乌斯", "莱因哈鲁特", "felt", "emilia", "subaru", "rem",
    "魔女教", "死亡回归", "死归", "王选", "嫉妒魔女", "大罪魔女", "大罪司教", "权能", "魔女因子",
    "白鲸", "圣域", "贤者塔", "暴食", "怠惰", "强欲", "傲慢", "色欲", "愤怒", "暴怒",
    "精灵", "龙历", "卢克尼卡", "佛拉基亚", "帕克", "厄齐多娜",
    # 粉丝圈常用角色简称/外号
    "486", "emt", "6154", "贝蒂", "beako", "拉姆酱", "莎缇拉", "satella",
)


class RezeroWikiError(RuntimeError):
    """Re:Zero Wiki 接口调用失败。"""


# ═══════════════════════════════════════════════════════════════════════
# MediaWiki API 客户端（线程内同步实现，供 to_thread 调用）
# ═══════════════════════════════════════════════════════════════════════


class RezeroWikiClient:
    """Re:Zero 中文 Fandom Wiki 客户端（免登录公开接口）。"""

    def __init__(self, timeout: int = 10) -> None:
        self.timeout = timeout

    def _get(self, params: Dict[str, Any]) -> dict:
        params = dict(params)
        params["format"] = "json"
        url = _API + "?" + urllib.parse.urlencode(params, encoding="utf-8")
        req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raise RezeroWikiError(f"HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise RezeroWikiError(f"网络请求失败：{exc.reason}") from exc
        try:
            return json.loads(text)
        except ValueError as exc:
            raise RezeroWikiError(f"响应解析失败：{exc}") from exc

    # ── 搜索 / 标题探测 / 解析 ─────────────────────────────────────────

    def search(self, query: str, *, limit: int = 10) -> List[str]:
        """全文搜索，返回相关条目标题（按相关度排序）。"""
        data = self._get({
            "action": "query", "list": "search", "srsearch": query, "srlimit": limit,
        })
        return [h.get("title", "") for h in (data.get("query", {}).get("search") or []) if h.get("title")]

    def probe_titles(self, query: str) -> List[str]:
        """直接探测若干显式候选标题是否存在（解析重定向），命中的优先级最高。"""
        cands = [query] + [f"{p}:{query}" for p in ("术语", "角色", "组织", "地点", "生物", "势力")]
        data = self._get({"action": "query", "titles": "|".join(cands), "redirects": "1"})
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

    def page_html(self, title: str) -> str:
        """获取整篇条目的渲染 HTML（统一转简体）。"""
        data = self._get({
            "action": "parse", "page": title, "prop": "text",
            "redirects": "1", "variant": "zh-hans",
        })
        return (data.get("parse", {}).get("text", {}) or {}).get("*", "") or ""

    def random_titles(self, *, count: int = 12) -> List[str]:
        """随机抽取主命名空间页面标题。"""
        data = self._get({
            "action": "query", "list": "random", "rnnamespace": "0", "rnlimit": str(count),
        })
        return [r.get("title", "") for r in (data.get("query", {}).get("random") or []) if r.get("title")]


# ═══════════════════════════════════════════════════════════════════════
# HTML → 结构化文本（信息框资料 + 分节正文，ruby/注音/导航感知）
# ═══════════════════════════════════════════════════════════════════════

# 这些标签的*内容*整体跳过（日文注音、脚注、音频、表格、样式脚本等）
_SKIP_TAGS = {"rt", "rp", "style", "script", "audio", "figure", "figcaption", "sup", "table", "ref"}
# 空元素：无结束标签，不入栈
_VOID_TAGS = {"br", "img", "hr", "input", "meta", "link", "source", "col", "area", "base", "wbr"}
# 这些 class 关键字标记“噪音容器”（目录、导航框、脚注、隐藏内容、引语块等），其中正文不取
_BAD_CLASS = ("toc", "navbox", "reference", "noprint", "mw-editsection",
              "navigation", "tabber", "quote")


class PageExtractor(HTMLParser):
    """抽取 portable-infobox 的 (标签,值) 对、信息框标题，以及按小节归类的正文段落。

    采用显式元素栈跟踪上下文（skip/infobox/bad），可正确处理嵌套与未闭合标签。
    sections[0] 为导语（heading 为空字符串），其后依次为各 H2/H3 小节。
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: List[Dict[str, Any]] = []
        self.title = ""
        self.pairs: List[Tuple[str, str]] = []
        self.sections: List[Tuple[str, List[str]]] = [("", [])]
        self._cap: Optional[str] = None      # 'title' | 'label' | 'value'
        self._buf: List[str] = []
        self._label: Optional[str] = None
        self._in_p = False
        self._pbuf: List[str] = []
        self._cap_head = False
        self._hbuf: List[str] = []

    def _ctx(self, key: str) -> bool:
        return any(e.get(key) for e in self.stack)

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        cls = dict(attrs).get("class", "") or ""
        in_skip = self._ctx("skip")
        in_infobox = self._ctx("infobox")
        in_bad = self._ctx("bad")
        elem: Dict[str, Any] = {
            "tag": tag,
            "skip": tag in _SKIP_TAGS,
            "infobox": tag == "aside" and "portable-infobox" in cls,
            "bad": any(k in cls for k in _BAD_CLASS),
            "cap": None,
            "head": False,
        }
        now_infobox = in_infobox or elem["infobox"]
        now_skip = in_skip or elem["skip"]

        if now_infobox and not now_skip and self._cap is None:
            if "pi-title" in cls:
                elem["cap"] = "title"
            elif "pi-data-label" in cls:
                elem["cap"] = "label"
            elif "pi-data-value" in cls:
                elem["cap"] = "value"
            if elem["cap"]:
                self._cap = elem["cap"]
                self._buf = []

        if "mw-headline" in cls:
            elem["head"] = True
            self._cap_head = True
            self._hbuf = []

        if tag == "p" and not now_infobox and not in_bad and not now_skip and not self._in_p:
            self._in_p = True
            self._pbuf = []

        if tag == "br":
            if self._cap is not None:
                self._buf.append(" ")
            elif self._in_p:
                self._pbuf.append(" ")

        if tag not in _VOID_TAGS:
            self.stack.append(elem)

    def handle_endtag(self, tag: str) -> None:
        idx = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                idx = i
                break
        if idx is None:
            return
        popped = self.stack[idx:]
        del self.stack[idx:]
        for elem in reversed(popped):
            if elem.get("cap"):
                text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
                if elem["cap"] == "title":
                    if text and not self.title:
                        self.title = text
                elif elem["cap"] == "label":
                    self._label = text
                elif elem["cap"] == "value" and text:
                    self.pairs.append((self._label or "", text))
                    self._label = None
                self._cap = None
                self._buf = []
            if elem.get("head"):
                head = re.sub(r"\s+", " ", "".join(self._hbuf)).strip()
                if head:
                    self.sections.append((head, []))
                self._cap_head = False
                self._hbuf = []
            if elem["tag"] == "p" and self._in_p:
                text = re.sub(r"\s+", " ", "".join(self._pbuf)).strip()
                if text:
                    self.sections[-1][1].append(text)
                self._in_p = False
                self._pbuf = []

    def handle_data(self, data: str) -> None:
        if self._cap_head:
            self._hbuf.append(data)
        if self._ctx("skip"):
            return
        if self._cap is not None:
            self._buf.append(data)
        elif self._in_p:
            self._pbuf.append(data)


# ═══════════════════════════════════════════════════════════════════════
# 标题/前缀工具与文本格式化
# ═══════════════════════════════════════════════════════════════════════


def _bare(title: str) -> str:
    return title.split(":", 1)[1] if ":" in title else title


def _prefix(title: str) -> str:
    return title.split(":", 1)[0] if ":" in title else ""


def _type_label(title: str) -> str:
    return _PREFIX_LABEL.get(_prefix(title), "")


def rank_pool(query: str, explicit: List[str], search: List[str]) -> List[str]:
    """合并显式探测与搜索结果，按“精确度 + 内容前缀 + 非子页”打分排序。"""
    pool: List[str] = []
    seen = set()
    for t in list(explicit) + list(search):
        if t and t not in seen:
            seen.add(t)
            pool.append(t)
    if not pool:
        return []

    # 子页（X/关系、X/图库、X/猫语 等）通常不是用户想要的目标，把其父页一并补入排序。
    # 父页常与用户输入精确同名（含跨译名重定向，如「雷古勒斯」→「雷格鲁斯·柯尼亚斯」），
    # 能纠正「搜出 /关系 子页而非人物本身」的问题。
    for t in list(pool):
        if "/" in t:
            parent = t.rsplit("/", 1)[0]
            if parent and parent not in seen:
                seen.add(parent)
                pool.append(parent)

    explicit_set = set(explicit)

    def score(item: Tuple[int, str]) -> float:
        idx, title = item
        bare, pre = _bare(title), _prefix(title)
        s = 0.0
        if bare == query:
            s += 100
        elif bare.startswith(query):
            s += 25
        elif query in bare:
            s += 8
        # 子页强惩罚：除非没有任何主页面候选，否则不让 /关系 /图库 /猫语 等成为主结果
        s += 12 if "/" not in title else -45
        s += _PREFIX_PRIORITY.get(pre, 0)
        if pre in _PREFIX_NOISE:
            s -= 30
        if title in explicit_set:     # 重定向解析出的规范页，置信度高
            s += 10
        s += max(0, 10 - idx) * 0.4   # 轻微的相关度次序加权
        return s

    ranked = sorted(enumerate(pool), key=score, reverse=True)
    return [t for _, t in ranked]


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: max(1, limit - 1)].rstrip() + "…"


def _section_text(ext: "PageExtractor", names: Tuple[str, ...]) -> str:
    """返回首个匹配小节名的正文（多段拼接），找不到返回空串。"""
    for head, paras in ext.sections[1:]:
        if head.strip() in names:
            return "\n".join(p for p in paras if len(p) >= 8)
    return ""


def _lead_text(ext: "PageExtractor") -> str:
    """返回导语（首节）正文。"""
    return "\n".join(p for p in ext.sections[0][1] if len(p) >= 8)


def _mentions_rezero(*texts: str) -> bool:
    """文本中是否出现 Re:Zero 相关标记词（用于 smart 注入门控）。"""
    hay = " ".join(str(t or "") for t in texts).lower()
    return any(mk in hay for mk in _REZERO_MARKERS)


def _infobox_rows(pairs: List[Tuple[str, str]], max_fields: int) -> List[str]:
    rows: List[str] = []
    seen = set()
    for label, value in pairs:
        label = (label or "").strip()
        if not label or label in seen or label in _NOISE_LABELS:
            continue
        seen.add(label)
        rows.append(f"{label}：{_clip(value, 80)}")
        if len(rows) >= max_fields:
            break
    return rows


def format_entry(
    page_title: str,
    ext: "PageExtractor",
    candidates: List[str],
    *,
    max_fields: int = 16,
    total_budget: int = 1600,
    section_cap: int = 500,
    show_candidates: bool = True,
) -> str:
    """渲染词条：标题 + 导语 + 关键资料 + 正文分节（按优先级在预算内裁剪）+ 相关条目 + 来源。"""
    name = _bare(page_title)
    type_label = _type_label(page_title)
    head = f"【{name}】"
    if type_label:
        head += f"（{type_label}）"
    # 信息框标题与页名不同时（如「围巾多娜」其设定名为「艾姬多娜」），补充标注
    if ext.title and ext.title != name:
        head += f"  别名/设定名：{ext.title}"
    lines: List[str] = [head]

    used = 0

    # 导语（sections[0]）
    lead_paras = [p for p in ext.sections[0][1] if len(p) >= 8]
    lead = _clip("\n".join(lead_paras), int(section_cap * 1.6)) if lead_paras else ""
    if lead:
        lines.append("")
        lines.append(lead)
        used += len(lead)

    # 信息框关键资料
    rows = _infobox_rows(ext.pairs, max_fields)
    if rows:
        lines.append("")
        lines.append("— 资料 —")
        lines.extend(rows)

    # 正文分节：先按优先级在预算内选取，再按文档顺序输出
    candidates_sec: List[Tuple[int, int, str, str]] = []
    for i, (sec_head, paras) in enumerate(ext.sections[1:], start=1):
        sec_head = sec_head.strip()
        if not sec_head or sec_head in _SKIP_SECTIONS:
            continue
        body = "\n".join(p for p in paras if len(p) >= 8)
        if len(body) < 12:
            continue
        candidates_sec.append((_SECTION_PRIORITY.get(sec_head, 6), i, sec_head, body))

    chosen: Dict[int, Tuple[str, str]] = {}
    for _pri, idx, sec_head, body in sorted(candidates_sec, key=lambda x: (x[0], x[1])):
        if used >= total_budget:
            break
        snippet = _clip(body, min(section_cap, total_budget - used))
        if len(snippet) < 12:
            continue
        chosen[idx] = (sec_head, snippet)
        used += len(snippet)

    for idx in sorted(chosen):
        sec_head, snippet = chosen[idx]
        lines.append("")
        lines.append(f"◆ {sec_head}")
        lines.append(snippet)

    if len(lines) <= 1:
        lines.append("（该条目暂无可提取的简介，可参考相关条目或访问原页）")

    others = [t for t in candidates if t != page_title][:6]
    if show_candidates and others:
        pretty = "、".join(_bare(t) + (f"({_type_label(t)})" if _type_label(t) else "") for t in others)
        lines.append("")
        lines.append(f"🔎 相关条目：{pretty}")

    lines.append(f"📖 来源：Re:Zero 中文 Wiki · {_ARTICLE_BASE}{urllib.parse.quote(page_title)}")
    return "\n".join(lines)


def format_search(query: str, titles: List[str], *, limit: int = 10) -> str:
    """把搜索结果整理成带类型标注的条目列表。"""
    titles = titles[:limit]
    if not titles:
        return f"没找到和「{query}」相关的 Re:Zero 词条，换个关键词或用更常见的译名试试。"
    lines = [f"🔎 与「{query}」相关的 Re:Zero 词条："]
    for i, t in enumerate(titles, 1):
        tl = _type_label(t)
        tag = f"（{tl}）" if tl else ""
        lines.append(f"{i}. {_bare(t)}{tag}")
    lines.append("———")
    lines.append("查看详情：/re0 <词条名>")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════
# 配置模型
# ═══════════════════════════════════════════════════════════════════════


class PluginSection(PluginConfigBase):
    """插件基本配置。"""

    __ui_label__ = "插件设置"

    name: str = Field(default="rezero_wiki_plugin", json_schema_extra={"disabled": True})
    config_version: str = Field(default=PLUGIN_VERSION, json_schema_extra={"disabled": True})
    enabled: bool = Field(default=True, description="是否启用插件", json_schema_extra={"label": "启用插件"})


class SettingsSection(PluginConfigBase):
    """查询设置。"""

    __ui_label__ = "查询设置"

    timeout: int = Field(
        default=10, ge=3, le=60, description="单次接口请求超时秒数",
        json_schema_extra={"label": "请求超时（秒）"},
    )
    max_fields: int = Field(
        default=16, ge=4, le=40, description="资料栏最多展示的字段数",
        json_schema_extra={"label": "资料字段上限"},
    )
    section_chars: int = Field(
        default=1500, ge=100, le=4000, description="每个正文小节最多保留的字符数",
        json_schema_extra={"label": "单节字数上限"},
    )
    max_chars: int = Field(
        default=3000, ge=300, le=12000, description="命令回复正文的总字数预算（超出按优先级裁剪）",
        json_schema_extra={"label": "命令正文字数预算"},
    )
    tool_max_chars: int = Field(
        default=8000, ge=300, le=20000, description="供机器人调用(Tool)时的正文总字数预算，通常可比命令更大",
        json_schema_extra={"label": "工具正文字数预算"},
    )
    search_limit: int = Field(
        default=10, ge=3, le=30, description="搜索/相关条目最多返回数量",
        json_schema_extra={"label": "搜索结果上限"},
    )
    show_candidates: bool = Field(
        default=True, description="词条详情末尾是否附带相关条目，便于在同名/译名间切换",
        json_schema_extra={"label": "附带相关条目"},
    )
    outline_inject: str = Field(
        default="smart",
        description="是否把主线章节梗概作为常驻上下文注入机器人提示词："
                    "smart=仅当对话涉及 Re:Zero 时注入；always=每次回复都注入；off=关闭",
        json_schema_extra={"label": "章节梗概注入模式", "hint": "smart / always / off"},
    )
    outline_arc_max: int = Field(
        default=10, ge=1, le=30, description="构建章节梗概时探测的最大章号（小说:N章）",
        json_schema_extra={"label": "章节探测上限"},
    )
    outline_arc_chars: int = Field(
        default=240, ge=60, le=1200, description="常驻注入时每章梗概保留的字符数（越大越详尽也越占上下文）",
        json_schema_extra={"label": "每章梗概字数"},
    )


class RezeroWikiConfig(PluginConfigBase):
    """插件完整配置。"""

    plugin: PluginSection = Field(default_factory=PluginSection)
    settings: SettingsSection = Field(default_factory=SettingsSection)


# ═══════════════════════════════════════════════════════════════════════
# 主插件类
# ═══════════════════════════════════════════════════════════════════════


class RezeroWikiPlugin(MaiBotPlugin):
    """Re:从零开始的异世界生活 资料查询插件。"""

    config_model = RezeroWikiConfig

    def __init__(self) -> None:
        super().__init__()
        # 主线章节梗概缓存（构建一次，常驻复用；进程级，重载时重建）
        self._outline_cache: str = ""
        self._outline_building: bool = False
        self._outline_lock = asyncio.Lock()

    # ── 生命周期 ──────────────────────────────────────────────────────

    async def on_load(self) -> None:
        # 后台预热章节梗概缓存，避免首次注入/查询时阻塞
        try:
            asyncio.create_task(self._ensure_outline())
        except RuntimeError:
            pass  # 无运行中的事件循环时跳过预热，留待首次调用惰性构建
        logger.info("Re:Zero 资料查询插件(v%s) 初始化完成。", PLUGIN_VERSION)

    async def on_unload(self) -> None:
        self._outline_cache = ""
        logger.info("Re:Zero 资料查询插件已卸载。")

    async def on_config_update(self, scope: str, config_data: dict, version: str) -> None:
        if scope == "self":
            logger.info("Re:Zero 资料查询插件配置已更新: version=%s", version)

    # ── 内部辅助 ──────────────────────────────────────────────────────

    def _client(self) -> RezeroWikiClient:
        return RezeroWikiClient(timeout=self.config.settings.timeout)

    async def _resolve(self, query: str) -> List[str]:
        """把关键词解析为按相关度排序的候选条目标题。"""
        query = (query or "").strip()
        if not query:
            return []
        client = self._client()
        explicit = await asyncio.to_thread(client.probe_titles, query)
        search = await asyncio.to_thread(client.search, query, limit=self.config.settings.search_limit)
        return rank_pool(query, explicit, search)

    async def _build_entry(self, query: str, *, budget: int) -> Tuple[Optional[str], List[str]]:
        """解析关键词到最佳条目并抓取整篇内容组装详情文本。"""
        pool = await self._resolve(query)
        if not pool:
            return None, []
        best = pool[0]
        html = await asyncio.to_thread(self._client().page_html, best)
        ext = PageExtractor()
        ext.feed(html)
        s = self.config.settings
        text = format_entry(
            best, ext, pool,
            max_fields=s.max_fields, total_budget=budget,
            section_cap=s.section_chars, show_candidates=s.show_candidates,
        )
        return text, pool

    async def _do_search(self, query: str) -> List[str]:
        return await self._resolve(query)

    async def _random_entry(self) -> Optional[str]:
        """随机抽一个角色/术语主词条并返回详情。

        Wiki 中子页(/图库 /猫语 等)与小说/动画页远多于角色/术语主词条，
        单批随机可能全是噪音，这里多取几批以保证命中干净的主词条。
        """
        client = self._client()
        good = ("角色", "术语", "组织", "地点", "生物", "势力")
        pick: Optional[str] = None
        for _ in range(4):
            titles = await asyncio.to_thread(client.random_titles, count=30)
            pick = next((t for t in titles if _prefix(t) in good and "/" not in t), None)
            if pick:
                break
        if pick is None:
            return None
        html = await asyncio.to_thread(client.page_html, pick)
        ext = PageExtractor()
        ext.feed(html)
        s = self.config.settings
        return format_entry(
            pick, ext, [],
            max_fields=s.max_fields, total_budget=s.max_chars,
            section_cap=s.section_chars, show_candidates=False,
        )

    # ── 主线章节梗概（常驻上下文） ────────────────────────────────────

    async def _build_outline(self) -> str:
        """抓取「小说:N章」各章概述，拼成紧凑的主线章节梗概骨架。"""
        client = self._client()
        per = self.config.settings.outline_arc_chars
        arc_max = self.config.settings.outline_arc_max
        lines: List[str] = [_OUTLINE_HEADER]
        found = 0
        for n in range(1, arc_max + 1):
            try:
                html = await asyncio.to_thread(client.page_html, _ARC_PAGE_FMT % n)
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
            lines.append(f"【第{n}章】{_clip(text, per)}")
        return "\n".join(lines) if found else ""

    async def _ensure_outline(self) -> str:
        """惰性构建并缓存章节梗概（并发安全）。"""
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
        """某一章的较详细梗概（概述 + 梗概），用于按章查询。"""
        s = self.config.settings
        try:
            html = await asyncio.to_thread(self._client().page_html, _ARC_PAGE_FMT % arc_no)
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
            lines += ["", _clip(overview, max(s.outline_arc_chars, 400))]
        if synopsis:
            lines += ["", "— 详细梗概 —", _clip(synopsis, s.max_chars)]
        lines.append(f"（来源：Re:Zero 中文 Wiki · {_ARTICLE_BASE}{urllib.parse.quote(_ARC_PAGE_FMT % arc_no)}）")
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
            detail, _pool = await self._build_entry(query, budget=self.config.settings.max_chars)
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
            titles = await self._do_search(query)
        except Exception as exc:  # noqa: BLE001
            logger.error("Re:Zero 词条搜索异常: %s", exc, exc_info=True)
            await self.ctx.send.text("❌ 搜索出错，请稍后再试", stream_id)
            return False, "搜索异常", 1
        await self.ctx.send.text(format_search(query, titles, limit=self.config.settings.search_limit), stream_id)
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

    # ── Hook：把章节梗概作为常驻上下文注入回复提示词 ──────────────────

    @HookHandler(
        "maisaka.replyer.before_request",
        name="rezero_inject_outline",
        mode=HookMode.BLOCKING,
        order=HookOrder.NORMAL,
    )
    async def hook_inject_outline(self, **kwargs: Any):
        """在 replyer 发起请求前，把 Re:Zero 主线章节梗概追加进 extra_prompt。

        - off：不注入；always：每次都注入；smart：仅当参考信息/回复理由涉及 Re:Zero。
        - 仅使用已构建的缓存，绝不在回复热路径上发起网络请求；任何异常都静默放行。
        """
        try:
            mode = (self.config.settings.outline_inject or "smart").strip().lower()
            if mode == "off":
                return None
            outline = self._outline_cache
            if not outline:
                # 缓存未就绪：后台构建，本轮不注入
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
        except Exception:  # noqa: BLE001 — 回复热路径，绝不抛出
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
                description="要查询的角色名/术语/设定名，如 爱蜜莉雅、雷姆、围巾多娜、魔女教、死亡回归、权能",
            ),
        ],
    )
    async def tool_query_wiki(self, keyword: str = "", **kwargs: Any):
        keyword = (keyword or "").strip()
        if not keyword:
            return {"name": "query_rezero_wiki", "content": "未提供要查询的关键词"}
        try:
            detail, _pool = await self._build_entry(keyword, budget=self.config.settings.tool_max_chars)
        except Exception as exc:  # noqa: BLE001
            logger.error("工具查询 Re:Zero 词条失败: %s", exc, exc_info=True)
            return {"name": "query_rezero_wiki", "content": f"查询 Re:Zero 词条失败：{exc}"}
        return {
            "name": "query_rezero_wiki",
            "content": detail or (
                f"Wiki 中没找到「{keyword}」的精确词条，可能是译名不同，"
                f"可改用 search_rezero_wiki 搜索近似条目名后再查。"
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
            titles = await self._do_search(keyword)
        except Exception as exc:  # noqa: BLE001
            logger.error("工具搜索 Re:Zero 词条失败: %s", exc, exc_info=True)
            return {"name": "search_rezero_wiki", "content": f"搜索 Re:Zero 词条失败：{exc}"}
        return {
            "name": "search_rezero_wiki",
            "content": format_search(keyword, titles, limit=self.config.settings.search_limit),
        }

    @Tool(
        "query_rezero_story_outline",
        description=(
            "获取《Re:从零开始的异世界生活》(Re:Zero) 按主线章(Arc)划分的剧情梗概总览，"
            "用于把握整体剧情脉络、时间线与各章主题，快速判断某事件/人物属于第几章。"
            "聊到 Re:Zero 剧情走向、章节顺序、『某段剧情发生在哪一章』时调用；"
            "需要具体人物/设定细节，再用 query_rezero_wiki 查对应词条。"
            "可选参数 arc 指定查看某一章更详细的梗概（如 arc=4）。"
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
