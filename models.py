"""Re:Zero Wiki 数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class WikiPageData:
    """从 HTML 解析出的页面结构化数据。"""

    title: str = ""
    infobox_title: str = ""
    pairs: list[tuple[str, str]] = field(default_factory=list)
    sections: list[tuple[str, list[str]]] = field(default_factory=list)


@dataclass(slots=True)
class LookupResult:
    """单次查询的结果。"""

    status: str = "ok"  # "ok" | "not_found" | "ambiguous" | "error"
    text: str = ""
    candidates: list[str] = field(default_factory=list)
    message: str = ""
