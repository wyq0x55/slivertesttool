"""Shared AI connection settings (database first, environment bootstrap defaults)."""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from flask import has_app_context
from sqlalchemy import select, text

from ...extensions import db
from ...models.setting import Setting

KEY_API_BASE = "ai_api_base"
KEY_API_KEY = "ai_api_key"
KEY_MODEL = "ai_model"
KEY_TIMEOUT = "ai_timeout"
_ENV = {
    KEY_API_BASE: "SILVERTOOL_AI_API_BASE",
    KEY_API_KEY: "SILVERTOOL_AI_API_KEY",
    KEY_MODEL: "SILVERTOOL_AI_MODEL",
    KEY_TIMEOUT: "SILVERTOOL_AI_TIMEOUT",
}
DEFAULT_TIMEOUT = 120
_MASKS = ("***set***", "***unset***")
_CONTROLS = re.compile(r"[\x00-\x1f\x7f]")
# Both are bounded by the pre-existing app_settings.value column.
_FIELD_LIMIT = 255


class SettingsError(ValueError):
    def __init__(self, message: str, code: str = "AI_SETTINGS_INVALID"):
        super().__init__(message)
        self.code = code


def base_url(value: str) -> str:
    """Accept an API base (including custom prefixes), never credentials or a query."""
    if (not isinstance(value, str) or not value or _CONTROLS.search(value)
            or any(c.isspace() or c in "\\?#" for c in value)):
        raise SettingsError("请填写 HTTP(S) API Base URL，不要包含账号、密码、查询参数或空格。")
    try:
        parts = urlsplit(value)
        valid = (parts.scheme in {"http", "https"} and parts.hostname and
                 parts.username is None and parts.password is None and
                 parts.port != 0 and not parts.netloc.endswith(":"))
        # urllib's HTTP request target accepts ASCII; reject at the form boundary.
        value.encode("ascii")
    except (ValueError, UnicodeError):
        valid = False
    if not valid:
        raise SettingsError("API Base URL 格式不正确；示例：https://api.example.com/v1")
    path = parts.path.rstrip("/")
    if path.endswith(("/chat/completions", "/models")):
        raise SettingsError("请填写 API Base URL（例如以 /v1 结尾），不要填 /models 或 /chat/completions。")
    return urlunsplit((parts.scheme, parts.netloc.lower(), path, "", ""))


def get_ai_config(*, include_secret: bool = False) -> dict[str, Any]:
    """Select the endpoint and credential in one statement (one database snapshot)."""
    rows = dict(db.session.execute(
        select(Setting.key, Setting.value).where(Setting.key.in_(_ENV))
    ).all()) if has_app_context() else {}
    resolved = {key: (rows.get(key) or "").strip() or os.environ.get(env, "").strip()
                for key, env in _ENV.items()}
    try:
        resolved[KEY_TIMEOUT] = int(resolved[KEY_TIMEOUT] or DEFAULT_TIMEOUT)
    except ValueError:
        resolved[KEY_TIMEOUT] = DEFAULT_TIMEOUT
    if not include_secret:
        # Older versions accepted URLs containing credentials. Do not round-trip
        # such a URL (or a pasted key used as a model ID) into any browser.
        resolved[KEY_API_BASE] = _previous_base(resolved[KEY_API_BASE])
        if contains_key(resolved[KEY_MODEL], resolved[KEY_API_KEY]):
            resolved[KEY_MODEL] = ""
        if contains_key(resolved[KEY_API_BASE], resolved[KEY_API_KEY]):
            resolved[KEY_API_BASE] = ""
        resolved[KEY_API_KEY] = _MASKS[0] if resolved[KEY_API_KEY] else _MASKS[1]
    return resolved


def is_configured() -> bool:
    cfg = get_ai_config(include_secret=True)
    return bool(cfg[KEY_API_BASE] and cfg[KEY_API_KEY] and cfg[KEY_MODEL])


def _resolve(values: dict, current: dict, *, require_model: bool) -> tuple[dict, dict]:
    if not isinstance(values, dict) or values.keys() - _ENV.keys():
        raise SettingsError("请求必须是包含 AI 接口设置的 JSON 对象。")
    changes = {}
    for key, val in values.items():
        if key == KEY_TIMEOUT:
            if (isinstance(val, bool) or not isinstance(val, (int, str))
                    or not re.fullmatch(r"[0-9]{1,4}", str(val)) or not 1 <= int(val) <= 3600):
                raise SettingsError("超时时间必须为 1 到 3600 秒的整数。")
            changes[key] = int(val)
            continue
        if not isinstance(val, str) or _CONTROLS.search(val):
            raise SettingsError("地址、密钥和模型必须是单行文本。")
        val = val.strip()
        if key == KEY_API_KEY and (not val or val in _MASKS):
            continue
        if not val or len(val) > _FIELD_LIMIT:
            raise SettingsError("设置不能为空，且不能超过 255 个字符。")
        if key == KEY_API_KEY and (not val.isascii() or any(c.isspace() for c in val)):
            raise SettingsError("API Key 格式无效；请使用服务商提供的密钥。")
        changes[key] = base_url(val) if key == KEY_API_BASE else val
    effective = {**current, **changes}
    effective[KEY_API_BASE] = base_url(effective[KEY_API_BASE])
    if (KEY_API_BASE in changes and current[KEY_API_KEY] and KEY_API_KEY not in changes
            and effective[KEY_API_BASE] != _previous_base(current[KEY_API_BASE])):
        raise SettingsError("接口地址已改变，请重新输入该地址的 API Key。", "AI_KEY_REQUIRED_FOR_NEW_URL")
    if not effective[KEY_API_KEY]:
        raise SettingsError("请填写 API Key。")
    if any(contains_key(effective[k], effective[KEY_API_KEY]) for k in (KEY_MODEL, KEY_API_BASE)):
        raise SettingsError("请将密钥只填在 API Key 栏中。")
    if require_model and not effective[KEY_MODEL]:
        raise SettingsError("请先选择或输入模型 ID。")
    return effective, changes


def contains_key(value: str, key: str) -> bool:
    return bool(key) and (value == key or (len(key) >= 8 and key in value))


def _previous_base(value: str) -> str:
    # An invalid legacy address is never a match for reusing a credential.
    try:
        return base_url(value)
    except SettingsError:
        return ""


def draft_config(values: dict, *, require_model: bool) -> dict:
    return _resolve(values, get_ai_config(include_secret=True), require_model=require_model)[0]


def update_ai_config(values: dict[str, Any]) -> dict[str, Any]:
    # Serialize admin saves even before a fresh installation has any settings rows.
    if db.engine.dialect.name == "postgresql":
        db.session.execute(text("SELECT pg_advisory_xact_lock(1936288882, 1634300015)"))
    _, changes = _resolve(values, get_ai_config(include_secret=True), require_model=True)
    for key, value in changes.items():
        row = db.session.get(Setting, key)
        if row is None:
            db.session.add(Setting(key=key, value=str(value)))
        else:
            row.value = str(value)
    db.session.commit()
    return get_ai_config()
