"""有声书一键执行方针：校验、缺省合并、序列化与指纹。

方针是「这本书的意图」：一次确认、可反复执行。写入时只校验取值与结构，
不改项目既有生效设置，也不在此处检查音色/引擎是否仍在线（留给预检与执行复核）。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from app.producers.base import ProducerError
from app.producers.builtin.audiobook.assist import voice_scope
from app.producers.builtin.audiobook.patterns import CHAPTER_PATTERNS
from app.producers.builtin.audiobook.rules import (
    DEFAULT_QUOTE,
    QUOTE_STYLE_MAP,
    SPLIT_MODES,
)

__all__ = [
    "NARRATOR_STRATEGIES",
    "POLICY_VERSION",
    "QC_STRATEGIES",
    "ROLE_STRATEGIES",
    "effective_policy",
    "parse_policy",
    "policy_fingerprint",
    "serialize_policy",
    "validate_policy",
]

POLICY_VERSION = 1
NARRATOR_STRATEGIES: tuple[str, ...] = ("keep", "voice", "random", "manual")
ROLE_STRATEGIES: tuple[str, ...] = ("keep", "random", "ai", "manual")
QC_STRATEGIES: tuple[str, ...] = ("off", "on", "block")
SAMPLE_MODES: tuple[str, ...] = ("emotion", "fixed")
_PATTERN_KEYS = {item.key for item in CHAPTER_PATTERNS}


def _unsupported(message: str) -> ProducerError:
    return ProducerError(
        message,
        code="auto_policy_unsupported",
        status=400,
        error_type="invalid_request_error",
    )


def _as_bool(value: Any, field: str) -> bool:
    if isinstance(value, bool):
        return value
    raise _unsupported(f"方针字段 {field} 必须是布尔值。")


def _validate_scope(raw: Any, field: str) -> list[str]:
    if raw is None:
        return [voice_scope.ALL]
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise _unsupported(f"方针字段 {field} 必须是范围数组。")
    entries: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise _unsupported(f"方针字段 {field} 的每一项必须是字符串。")
        text = item.strip()
        if not text:
            continue
        valid = (
            text == voice_scope.ALL
            or (text.startswith(voice_scope.LOCAL) and bool(text[len(voice_scope.LOCAL) :].strip()))
            or (
                text.startswith(voice_scope.ENGINE)
                and bool(text[len(voice_scope.ENGINE) :].strip())
            )
        )
        if not valid:
            raise _unsupported(f"方针字段 {field} 包含不认识的范围键：{text}。")
        entries.append(text)
    if not entries:
        return [voice_scope.ALL]
    return voice_scope.normalize(entries) or [voice_scope.ALL]


def _validate_sample(mapping: Mapping[str, Any], prefix: str) -> tuple[str, str]:
    mode = str(mapping.get("sample_mode") or "emotion").strip()
    if mode not in SAMPLE_MODES:
        raise _unsupported(f"方针字段 {prefix}.sample_mode 不合法：{mode}。")
    sample_file = str(mapping.get("sample_file") or "").strip()
    if mode == "fixed" and not sample_file:
        raise _unsupported(f"方针字段 {prefix} 固定样例模式缺少 sample_file。")
    return mode, sample_file if mode == "fixed" else ""


def validate_policy(payload: Mapping[str, Any]) -> dict[str, Any]:
    """校验并规整一份方针；未知字段忽略，非法取值抛 ``auto_policy_unsupported``。"""
    if not isinstance(payload, Mapping):
        raise _unsupported("方针必须是 JSON 对象。")
    version = payload.get("version", POLICY_VERSION)
    if isinstance(version, bool) or version != POLICY_VERSION:
        raise _unsupported(f"不支持的方针版本：{version}。")

    out: dict[str, Any] = {"version": POLICY_VERSION}

    if "dialogue" in payload and payload["dialogue"] is not None:
        out["dialogue"] = _as_bool(payload["dialogue"], "dialogue")

    chapters_raw = payload.get("chapters")
    if chapters_raw is not None:
        if not isinstance(chapters_raw, Mapping):
            raise _unsupported("方针字段 chapters 必须是对象。")
        pattern_key = str(chapters_raw.get("pattern_key") or "").strip()
        if pattern_key and pattern_key not in _PATTERN_KEYS:
            raise _unsupported(f"分章模式不认识：{pattern_key}。")
        if pattern_key:
            out["chapters"] = {"pattern_key": pattern_key}

    split_raw = payload.get("split")
    if split_raw is not None:
        if not isinstance(split_raw, Mapping):
            raise _unsupported("方针字段 split 必须是对象。")
        split_out: dict[str, Any] = {}
        if "mode" in split_raw and split_raw["mode"] is not None:
            mode = str(split_raw["mode"]).strip()
            if mode not in SPLIT_MODES:
                raise _unsupported(f"拆句模式不认识：{mode}。")
            split_out["mode"] = mode
        if "quote" in split_raw and split_raw["quote"] is not None:
            quote = str(split_raw["quote"]).strip()
            if quote not in QUOTE_STYLE_MAP:
                raise _unsupported(f"对白引号写法不认识：{quote}。")
            split_out["quote"] = quote
        if "max_chars" in split_raw and split_raw["max_chars"] is not None:
            raw_max = split_raw["max_chars"]
            if isinstance(raw_max, bool) or not isinstance(raw_max, int):
                raise _unsupported("单行字数上限必须是整数。")
            if not 50 <= raw_max <= 2000:
                raise _unsupported("单行字数上限要在 50–2000 之间。")
            split_out["max_chars"] = raw_max
        if split_out:
            out["split"] = split_out

    narrator_raw = payload.get("narrator")
    if narrator_raw is not None:
        if not isinstance(narrator_raw, Mapping):
            raise _unsupported("方针字段 narrator 必须是对象。")
        strategy = str(narrator_raw.get("strategy") or "keep").strip()
        if strategy not in NARRATOR_STRATEGIES:
            raise _unsupported(f"旁白分配策略不认识：{strategy}。")
        sample_mode, sample_file = _validate_sample(narrator_raw, "narrator")
        narrator_out: dict[str, Any] = {
            "strategy": strategy,
            "engine": str(narrator_raw.get("engine") or "").strip(),
            "voice_id": str(narrator_raw.get("voice_id") or "").strip(),
            "voice_name": str(narrator_raw.get("voice_name") or "").strip(),
            "sample_mode": sample_mode,
            "sample_file": sample_file,
            "scope": _validate_scope(narrator_raw.get("scope"), "narrator.scope"),
            "overwrite": _as_bool(narrator_raw.get("overwrite", False), "narrator.overwrite"),
        }
        chapters_list = narrator_raw.get("chapters")
        if chapters_list is not None:
            if not isinstance(chapters_list, Sequence) or isinstance(chapters_list, (str, bytes)):
                raise _unsupported("方针字段 narrator.chapters 必须是数组。")
            cleaned_chapters: list[dict[str, Any]] = []
            for idx, item in enumerate(chapters_list):
                if not isinstance(item, Mapping):
                    raise _unsupported(f"方针字段 narrator.chapters[{idx}] 必须是对象。")
                cid = str(item.get("chapter_id") or "").strip()
                if not cid:
                    raise _unsupported(f"方针字段 narrator.chapters[{idx}] 缺少 chapter_id。")
                c_mode, c_file = _validate_sample(item, f"narrator.chapters[{idx}]")
                cleaned_chapters.append(
                    {
                        "chapter_id": cid,
                        "engine": str(item.get("engine") or "").strip(),
                        "voice_id": str(item.get("voice_id") or "").strip(),
                        "voice_name": str(item.get("voice_name") or "").strip(),
                        "sample_mode": c_mode,
                        "sample_file": c_file,
                    }
                )
            if cleaned_chapters:
                narrator_out["chapters"] = cleaned_chapters
        out["narrator"] = narrator_out

    roles_raw = payload.get("roles")
    if roles_raw is not None:
        if not isinstance(roles_raw, Mapping):
            raise _unsupported("方针字段 roles 必须是对象。")
        strategy = str(roles_raw.get("strategy") or "keep").strip()
        if strategy not in ROLE_STRATEGIES:
            raise _unsupported(f"角色分配策略不认识：{strategy}。")
        choices_raw = roles_raw.get("choices")
        choices_out: dict[str, dict[str, Any]] = {}
        if choices_raw is not None:
            if not isinstance(choices_raw, Mapping):
                raise _unsupported("方针字段 roles.choices 必须是对象。")
            for speaker, pref in choices_raw.items():
                name = str(speaker or "").strip()
                if not name:
                    continue
                if not isinstance(pref, Mapping):
                    raise _unsupported(f"方针字段 roles.choices.{name} 必须是对象。")
                entry: dict[str, Any] = {}
                for key in ("engine", "mode", "design_prompt"):
                    val = str(pref.get(key) or "").strip()
                    if val:
                        entry[key] = val
                if entry:
                    choices_out[name] = entry
        out["roles"] = {
            "strategy": strategy,
            "scope": _validate_scope(roles_raw.get("scope"), "roles.scope"),
            "choices": choices_out,
            "overwrite": _as_bool(roles_raw.get("overwrite", False), "roles.overwrite"),
        }

    qc_raw = payload.get("qc")
    if qc_raw is not None:
        if not isinstance(qc_raw, Mapping):
            raise _unsupported("方针字段 qc 必须是对象。")
        strategy = str(qc_raw.get("strategy") or "").strip()
        if strategy and strategy not in QC_STRATEGIES:
            raise _unsupported(f"预检策略不认识：{strategy}。")
        if strategy:
            out["qc"] = {"strategy": strategy}

    merge_raw = payload.get("merge")
    if merge_raw is not None:
        if not isinstance(merge_raw, Mapping):
            raise _unsupported("方针字段 merge 必须是对象。")
        out["merge"] = {
            "force": _as_bool(merge_raw.get("force", False), "merge.force"),
        }

    if "allow_destructive" in payload and payload["allow_destructive"] is not None:
        out["allow_destructive"] = _as_bool(payload["allow_destructive"], "allow_destructive")

    return out


def parse_policy(raw: str) -> dict[str, Any] | None:
    """解析库里保存的方针 JSON；空串或损坏数据返回 ``None``（视为未确认）。"""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if not isinstance(parsed, Mapping):
        return None
    try:
        return validate_policy(parsed)
    except ProducerError:
        return None


def serialize_policy(policy: Mapping[str, Any]) -> str:
    return json.dumps(policy, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _default_qc_strategy(settings: Any) -> str:
    if not bool(getattr(settings, "qc_enabled", False)):
        return "off"
    if bool(getattr(settings, "qc_block_merge", False)):
        return "block"
    return "on"


def effective_policy(
    stored: Mapping[str, Any] | None,
    *,
    project: Mapping[str, Any],
    settings: Any,
    has_dialogue: bool = False,
) -> dict[str, Any]:
    """合并已存方针与缺省值，生成供预检、执行与前端渲染的完整视图。"""
    data = dict(stored or {})
    kind = str(project.get("kind") or "book")
    if "dialogue" in data:
        dialogue: bool | None = bool(data["dialogue"])
    elif kind == "subtitle":
        dialogue = bool(has_dialogue)
    else:
        dialogue = None

    chapters_in = data.get("chapters") if isinstance(data.get("chapters"), Mapping) else {}
    pattern_key = str(chapters_in.get("pattern_key") or project.get("pattern_key") or "").strip()

    split_in = data.get("split") if isinstance(data.get("split"), Mapping) else {}
    split_mode = str(split_in.get("mode") or project.get("split_mode") or "rule")
    if split_mode not in SPLIT_MODES:
        split_mode = "rule"
    split_quote = str(split_in.get("quote") or project.get("split_quote") or DEFAULT_QUOTE)
    if split_quote not in QUOTE_STYLE_MAP:
        split_quote = DEFAULT_QUOTE
    raw_max = split_in.get("max_chars", project.get("split_max_chars", 200))
    try:
        split_max = max(50, min(2000, int(raw_max or 200)))
    except (TypeError, ValueError):
        split_max = 200

    narrator_in = data.get("narrator") if isinstance(data.get("narrator"), Mapping) else {}
    narrator = {
        "strategy": str(narrator_in.get("strategy") or "keep"),
        "engine": str(narrator_in.get("engine") or ""),
        "voice_id": str(narrator_in.get("voice_id") or ""),
        "voice_name": str(narrator_in.get("voice_name") or ""),
        "sample_mode": str(narrator_in.get("sample_mode") or "emotion"),
        "sample_file": str(narrator_in.get("sample_file") or ""),
        "scope": list(narrator_in.get("scope") or [voice_scope.ALL]),
        "overwrite": bool(narrator_in.get("overwrite", False)),
        "chapters": list(narrator_in.get("chapters") or []),
    }

    roles_in = data.get("roles") if isinstance(data.get("roles"), Mapping) else {}
    roles = {
        "strategy": str(roles_in.get("strategy") or "keep"),
        "scope": list(roles_in.get("scope") or [voice_scope.ALL]),
        "choices": dict(roles_in.get("choices") or {}),
        "overwrite": bool(roles_in.get("overwrite", False)),
    }

    qc_in = data.get("qc") if isinstance(data.get("qc"), Mapping) else {}
    qc_strategy = str(qc_in.get("strategy") or _default_qc_strategy(settings))

    merge_in = data.get("merge") if isinstance(data.get("merge"), Mapping) else {}
    merge = {"force": bool(merge_in.get("force", False))}

    return {
        "version": POLICY_VERSION,
        "dialogue": dialogue,
        "chapters": {"pattern_key": pattern_key},
        "split": {
            "mode": split_mode,
            "quote": split_quote,
            "max_chars": split_max,
        },
        "narrator": narrator,
        "roles": roles,
        "qc": {"strategy": qc_strategy},
        "merge": merge,
        "allow_destructive": bool(data.get("allow_destructive", False)),
    }


def policy_fingerprint(
    project_id: str,
    policy: Mapping[str, Any],
    body: Mapping[str, Any] | None = None,
) -> str:
    """幂等指纹：项目 id + 生效方针 + 请求体（不含时间）。"""
    blob = json.dumps(
        {
            "project_id": project_id,
            "policy": policy,
            "body": dict(body or {}),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
