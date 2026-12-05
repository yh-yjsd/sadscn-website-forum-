"""名称规则与改名配额。

- 用户名：英文字母、数字、连字符，2~32 位，首尾必须是字母或数字
- 昵称：中文 / 字母 / 数字 / 下划线 / 连字符，2~20 位（不含空格）
- 改名额度：滚动 5 个月内最多修改 2 次，用户名与昵称共用同一份额度
"""

import calendar
import re

from flask import current_app

from .extensions import db
from .models import NameChange, utcnow

USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,30}[A-Za-z0-9]$")
NICKNAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fa5]{2,20}$")
USERNAME_MIN, USERNAME_MAX = 2, 32
NICKNAME_MIN, NICKNAME_MAX = 2, 20


def valid_username(value):
    return bool(USERNAME_RE.fullmatch(value or ""))


def valid_nickname(value):
    return bool(NICKNAME_RE.fullmatch(value or ""))


def normalized(value):
    return (value or "").strip()


def minus_months(moment, months):
    """按自然月回退（跨年、月末都能处理），用于滚动窗口。"""
    year, month = divmod(moment.month - 1 - months, 12)
    year += moment.year
    month += 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def plus_months(moment, months):
    return minus_months(moment, -months)


def window_start(now=None):
    months = current_app.config["NAME_CHANGE_WINDOW_MONTHS"]
    return minus_months(now or utcnow(), months)


def changes_in_window(user, now=None):
    return (
        NameChange.query.filter(
            NameChange.user_id == user.id, NameChange.changed_at >= window_start(now)
        )
        .order_by(NameChange.changed_at.asc())
        .all()
    )


def name_change_state(user, now=None):
    """返回 {used, limit, remaining, next_available}，next_available 为 None 表示还能改。"""
    now = now or utcnow()
    limit = current_app.config["NAME_CHANGE_LIMIT"]
    rows = changes_in_window(user, now)
    used = len(rows)
    remaining = max(0, limit - used)
    next_available = None
    if remaining == 0 and rows:
        next_available = plus_months(
            rows[0].changed_at, current_app.config["NAME_CHANGE_WINDOW_MONTHS"]
        )
    return {
        "used": used,
        "limit": limit,
        "remaining": remaining,
        "next_available": next_available,
        "window_months": current_app.config["NAME_CHANGE_WINDOW_MONTHS"],
    }


def record_change(user, kind, now=None):
    """登记一次改名；kind ∈ {username, nickname}。"""
    row = NameChange(user_id=user.id, kind=kind, changed_at=now or utcnow())
    db.session.add(row)
    return row
