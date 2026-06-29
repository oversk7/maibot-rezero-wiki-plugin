"""Re:Zero Wiki 插件配置模型。

参考 moegirl_wiki_plugin 的分节式配置，按功能拆分为 Network/Cache/Settings 等独立 section，
每个 section 对应 WebUI 面板中的一个折叠区域。
"""

from __future__ import annotations

from maibot_sdk import Field, PluginConfigBase

PLUGIN_VERSION = "1.3.0"


class PluginSection(PluginConfigBase):
    """插件基本信息。"""

    __ui_label__ = "插件"
    __ui_icon__ = "package"
    __ui_order__ = 0

    name: str = Field(default="rezero_wiki_plugin", json_schema_extra={"disabled": True})
    config_version: str = Field(default=PLUGIN_VERSION, json_schema_extra={"disabled": True})
    enabled: bool = Field(default=True, description="是否启用插件", json_schema_extra={"label": "启用插件"})


class NetworkSection(PluginConfigBase):
    """网络请求配置。"""

    __ui_label__ = "网络"
    __ui_icon__ = "globe"
    __ui_order__ = 1

    timeout: int = Field(
        default=10, ge=3, le=60, description="单次接口请求超时秒数",
        json_schema_extra={"label": "请求超时（秒）"},
    )


class CacheSection(PluginConfigBase):
    """本地缓存配置。"""

    __ui_label__ = "缓存"
    __ui_icon__ = "database"
    __ui_order__ = 2

    ttl_seconds: int = Field(
        default=300, ge=0, le=3600,
        description="词条查询缓存生存时间（秒），0 表示禁用缓存",
        json_schema_extra={"label": "缓存 TTL（秒）"},
    )
    max_entries: int = Field(
        default=64, ge=0, le=500,
        description="缓存最大条目数，超出时淘汰最旧条目",
        json_schema_extra={"label": "缓存上限"},
    )


class DisplaySection(PluginConfigBase):
    """显示与裁剪配置。"""

    __ui_label__ = "显示"
    __ui_icon__ = "eye"
    __ui_order__ = 3

    max_fields: int = Field(
        default=16, ge=4, le=40, description="资料栏最多展示的字段数",
        json_schema_extra={"label": "资料字段上限"},
    )
    section_chars: int = Field(
        default=1500, ge=100, le=4000, description="每个正文小节最多保留的字符数",
        json_schema_extra={"label": "单节字数上限"},
    )
    max_chars: int = Field(
        default=3000, ge=300, le=12000, description="命令回复正文的总字数预算",
        json_schema_extra={"label": "命令正文字数预算"},
    )
    tool_max_chars: int = Field(
        default=8000, ge=300, le=20000, description="供机器人调用(Tool)时的正文总字数预算",
        json_schema_extra={"label": "工具正文字数预算"},
    )
    search_limit: int = Field(
        default=10, ge=3, le=30, description="搜索/相关条目最多返回数量",
        json_schema_extra={"label": "搜索结果上限"},
    )
    show_candidates: bool = Field(
        default=True, description="词条详情末尾是否附带相关条目",
        json_schema_extra={"label": "附带相关条目"},
    )


class OutlineSection(PluginConfigBase):
    """主线章节梗概（常驻上下文）。"""

    __ui_label__ = "章节梗概"
    __ui_icon__ = "book-open"
    __ui_order__ = 4

    inject_mode: str = Field(
        default="smart",
        description="章节梗概注入模式：smart=仅当对话涉及 Re:Zero 时注入；always=每次；off=关闭",
        json_schema_extra={"label": "注入模式", "hint": "smart / always / off"},
    )
    arc_max: int = Field(
        default=10, ge=1, le=30, description="构建章节梗概时探测的最大章号",
        json_schema_extra={"label": "章节探测上限"},
    )
    arc_chars: int = Field(
        default=240, ge=60, le=1200, description="常驻注入时每章梗概保留的字符数",
        json_schema_extra={"label": "每章梗概字数"},
    )


class RezeroWikiConfig(PluginConfigBase):
    """Re:Zero 资料查询插件完整配置。"""

    plugin: PluginSection = Field(default_factory=PluginSection)
    network: NetworkSection = Field(default_factory=NetworkSection)
    cache: CacheSection = Field(default_factory=CacheSection)
    display: DisplaySection = Field(default_factory=DisplaySection)
    outline: OutlineSection = Field(default_factory=OutlineSection)
