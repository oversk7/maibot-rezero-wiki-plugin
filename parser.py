"""Re:Zero Wiki HTML 解析、格式化与查询归一化。

PageExtractor: 从 Fandom Wiki 的渲染 HTML 中提取信息框 + 分节正文。
format_entry / format_search: 渲染查询结果为聊天友好的纯文本。
normalize_query: 去除口语前后缀，提取核心关键词。
"""

from __future__ import annotations

import re
import urllib.parse
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

from .client import ARTICLE_BASE

# ═══════════════════════════════════════════════════════════════════════
# 常量
# ═══════════════════════════════════════════════════════════════════════

# 词条标题前缀优先级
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

# 资料栏中价值较低的字段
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
# 正文分节优先级（值越小越优先纳入）
_SECTION_PRIORITY = {
    "简介": 1, "簡介": 1, "概要": 1, "性格": 1, "個性": 1, "个性": 1,
    "背景": 2, "角色经历": 2, "角色經歷": 2, "经历": 2, "經歷": 2, "剧情": 2, "劇情": 2,
    "故事": 2, "生平": 2,
    "外貌": 3, "外表": 3, "样貌": 3,
    "能力": 4, "权能": 4, "權能": 4, "战力": 4, "戰力": 4, "技能": 4,
    "你知道吗": 5, "你知道嗎": 5, "趣闻": 5, "趣聞": 5, "琐事": 5, "瑣事": 5,
    "语录": 5, "語錄": 5, "台词": 5, "台詞": 5,
}

# HTML 解析用
_SKIP_TAGS = {"rt", "rp", "style", "script", "audio", "figure", "figcaption", "sup", "table", "ref"}
_VOID_TAGS = {"br", "img", "hr", "input", "meta", "link", "source", "col", "area", "base", "wbr"}
_BAD_CLASS = ("toc", "navbox", "reference", "noprint", "mw-editsection",
              "navigation", "tabber", "quote")

# ── 查询归一化（参考 moegirl_wiki_plugin） ──────────────────────────

_LEADING_PATTERNS = (
    "请问", "请帮我查", "帮我查", "帮我看看", "给我介绍一下", "介绍一下", "介绍下",
    "我想知道", "想知道", "你知道", "关于", "查一下", "查查", "帮忙查",
    "re0里的", "re0中的", "re:zero里的", "re:zero中的",
    "从零开始里的", "从零里的", "从零中的",
)

_TRAILING_PATTERNS = (
    "是哪个作品的", "是哪部作品的", "是什么角色", "是什么梗",
    "到底是谁", "到底是什么", "是谁啊", "是什么啊",
    "是谁", "是什么", "是啥", "怎么样", "什么来历",
    "的资料", "的信息", "的介绍", "的详情", "的设定",
)


def normalize_query(query: str) -> str:
    """去除口语前后缀，提取核心关键词。

    参考 moegirl_wiki_plugin 的 normalize_lookup_query，
    增加 Re:Zero 特有的前缀处理。
    """
    normalized = query.strip().strip(" \t\r\n\"'""''")
    normalized = re.sub(r"[？?！!。,.，、；;：:~～]+$", "", normalized)

    changed = True
    while changed and normalized:
        changed = False
        for prefix in _LEADING_PATTERNS:
            if normalized.lower().startswith(prefix) and len(normalized) > len(prefix):
                normalized = normalized[len(prefix):].strip()
                changed = True
        for suffix in _TRAILING_PATTERNS:
            if normalized.lower().endswith(suffix) and len(normalized) > len(suffix):
                normalized = normalized[: -len(suffix)].strip()
                changed = True

    normalized = normalized.strip(" \t\r\n\"'""''")
    normalized = re.sub(r"[？?！!。,.，、；;：:~～]+$", "", normalized)
    return normalized or query.strip()


# ═══════════════════════════════════════════════════════════════════════
# HTML → 结构化文本
# ═══════════════════════════════════════════════════════════════════════


class PageExtractor(HTMLParser):
    """抽取 portable-infobox 的 (标签,值) 对、信息框标题，以及按小节归类的正文段落。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: List[Dict[str, Any]] = []
        self.title = ""
        self.pairs: List[Tuple[str, str]] = []
        self.sections: List[Tuple[str, List[str]]] = [("", [])]
        self._cap: Optional[str] = None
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
    """合并显式探测与搜索结果，按精确度 + 内容前缀 + 非子页打分排序。"""
    pool: List[str] = []
    seen = set()
    for t in list(explicit) + list(search):
        if t and t not in seen:
            seen.add(t)
            pool.append(t)
    if not pool:
        return []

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
        s += 12 if "/" not in title else -45
        s += _PREFIX_PRIORITY.get(pre, 0)
        if pre in _PREFIX_NOISE:
            s -= 30
        if title in explicit_set:
            s += 10
        s += max(0, 10 - idx) * 0.4
        return s

    ranked = sorted(enumerate(pool), key=score, reverse=True)
    return [t for _, t in ranked]


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: max(1, limit - 1)].rstrip() + "…"


def _section_text(ext: PageExtractor, names: Tuple[str, ...]) -> str:
    for head, paras in ext.sections[1:]:
        if head.strip() in names:
            return "\n".join(p for p in paras if len(p) >= 8)
    return ""


def _lead_text(ext: PageExtractor) -> str:
    return "\n".join(p for p in ext.sections[0][1] if len(p) >= 8)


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
    ext: PageExtractor,
    candidates: List[str],
    *,
    max_fields: int = 16,
    total_budget: int = 1600,
    section_cap: int = 500,
    show_candidates: bool = True,
) -> str:
    """渲染词条详情。"""
    name = _bare(page_title)
    type_label = _type_label(page_title)
    head = f"【{name}】"
    if type_label:
        head += f"（{type_label}）"
    if ext.title and ext.title != name:
        head += f"  别名/设定名：{ext.title}"
    lines: List[str] = [head]

    used = 0

    # 导语
    lead_paras = [p for p in ext.sections[0][1] if len(p) >= 8]
    lead = _clip("\n".join(lead_paras), int(section_cap * 1.6)) if lead_paras else ""
    if lead:
        lines.append("")
        lines.append(lead)
        used += len(lead)

    # 信息框
    rows = _infobox_rows(ext.pairs, max_fields)
    if rows:
        lines.append("")
        lines.append("— 资料 —")
        lines.extend(rows)

    # 正文分节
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

    lines.append(f"📖 来源：Re:Zero 中文 Wiki · {ARTICLE_BASE}{urllib.parse.quote(page_title)}")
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
