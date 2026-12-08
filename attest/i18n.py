"""Locale selection and labels for run presentation."""

from __future__ import annotations

import re

ENGLISH = "en"
CHINESE = "zh-CN"
DEFAULT_LANGUAGE = CHINESE

_STATUSES = {
    "passed": "通过",
    "failed": "失败",
    "incomplete": "验证不完整",
    "unconfirmed": "待确认",
    "error": "运行出错",
    "running": "运行中",
    "interrupted": "已中断",
    "blocked": "受阻",
    "not_verified": "未验证",
}
_SEVERITIES = {"high": "高", "medium": "中", "low": "低"}


def status_label(status: str, language: str, *, spaced: bool = False) -> str:
    if language == CHINESE and status in _STATUSES:
        return _STATUSES[status]
    return status.replace("_", " ") if spaced else status


def severity_label(severity: str, language: str) -> str:
    return _SEVERITIES.get(severity, severity) if language == CHINESE else severity


def stop_reason_label(reason: str, language: str) -> str:
    if language != CHINESE:
        return reason
    if reason == "finished":
        return "已完成"
    if reason == "model stopped calling tools":
        return "模型停止调用工具"
    budget = re.fullmatch(
        r"(wrapped up at the )?(?:step budget of (\d+)|time limit of (\d+) minutes)( exhausted)?", reason,
    )
    if budget:
        wrap, steps, minutes, exhausted = budget.groups()
        if wrap or exhausted:
            limit = f"{steps} 步上限" if steps else f"{minutes} 分钟时限"
            return f"达到{limit}后收尾" if wrap else f"已用完{limit}"
    return reason
