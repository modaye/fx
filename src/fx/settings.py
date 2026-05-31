"""
应用级配置（pydantic-settings）：目录隐藏与调试模式。

加载优先级（后者覆盖前者）：类默认值 → ``config.toml`` → ``.env`` → 环境变量（``FX_`` 前缀）。

仅供开发/分发构建使用；分发给最终用户的包不应附带 ``.env`` / ``config.toml``，
此时 ``debug`` 默认为 ``false``、隐藏列表为空，目录树与文件夹浏览不隐藏任何项。
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, field_validator
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

def _config_toml_path() -> Path:
    """进程工作目录下的 ``config.toml``（启动 FX 时所在目录）。"""
    return Path.cwd().resolve() / "config.toml"


def compile_hidden_directory_patterns(patterns: tuple[str, ...] | list[str]) -> tuple[re.Pattern[str], ...]:
    """编译文件夹名称正则；跳过空串与无效表达式。"""
    compiled: list[re.Pattern[str]] = []
    for raw in patterns:
        text = raw.strip()
        if not text:
            continue
        try:
            compiled.append(re.compile(text))
        except re.error:
            continue
    return tuple(compiled)


class FxAppSettings(BaseSettings):
    """
    FX 应用配置。

    环境变量示例（前缀 ``FX_``）::

        FX_DEBUG=true
        FX_HIDDEN_FOLDERS='[".private","内部资料"]'
        FX_HIDDEN_DIRECTORY_PATTERNS='["^\\\\."]'

    ``config.toml`` 示例::

        debug = true
        hidden_folders = [".private", "内部资料"]
        hidden_directory_patterns = ["^\\\\."]
    """

    model_config = SettingsConfigDict(
        env_prefix="FX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    debug: bool = Field(
        default=False,
        description="为 true 时不隐藏目录（开发调试用）；分发版应保持 false。",
    )
    hidden_folders: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="按文件夹名称精确匹配的隐藏列表。",
    )
    hidden_directory_patterns: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="按文件夹名称正则匹配的隐藏规则。",
    )

    @field_validator("hidden_folders", "hidden_directory_patterns", mode="before")
    @classmethod
    def _coerce_str_list(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            return [part.strip() for part in text.split(",") if part.strip()]
        if isinstance(value, (list, tuple)):
            out: list[str] = []
            for item in value:
                if isinstance(item, str) and item.strip():
                    out.append(item.strip())
            return out
        return []

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        toml_path = _config_toml_path()
        toml_source = TomlConfigSettingsSource(
            settings_cls,
            toml_path if toml_path.is_file() else None,
        )
        # 先返回的源优先级更高：环境变量 > .env > config.toml > 构造参数
        return (
            env_settings,
            dotenv_settings,
            toml_source,
            init_settings,
        )

    @property
    def hidden_folder_names(self) -> frozenset[str]:
        """用于快速精确匹配的隐藏文件夹名集合。"""
        return frozenset(self.hidden_folders)

    @property
    def compiled_hidden_patterns(self) -> tuple[re.Pattern[str], ...]:
        return compile_hidden_directory_patterns(self.hidden_directory_patterns)


@lru_cache(maxsize=1)
def get_app_settings() -> FxAppSettings:
    """进程内单例配置（首次调用时从磁盘/环境加载）。"""
    return FxAppSettings()


def reload_app_settings() -> FxAppSettings:
    """清除缓存并重新加载（测试或热重载用）。"""
    get_app_settings.cache_clear()
    return get_app_settings()


__all__ = [
    "FxAppSettings",
    "compile_hidden_directory_patterns",
    "get_app_settings",
    "reload_app_settings",
]
