"""发帖限额：管理员按「用户 × 版面」限定滚动时间窗内最多发几帖。

计数口径：主题 + 回复都算一帖；软删除的内容同样计数（避免“发完就删”绕过限额）。
生效优先级：该用户在该版面的规则 > 该用户的全站规则；停用的规则不生效。
"""

from datetime import timedelta

from .extensions import db
from .models import ROLE_LABELS, BoardLimit, Post, PostLimit, Topic, utcnow

WINDOW_UNITS = {"minute": 60, "hour": 3600, "day": 86400}
WINDOW_UNIT_LABELS = {"minute": "分钟", "hour": "小时", "day": "天"}
MAX_POSTS = 10000
MAX_WINDOW_SECONDS = 90 * 86400


def humanize_window(seconds):
    seconds = int(seconds or 0)
    if seconds % 86400 == 0 and seconds >= 86400:
        return "%d 天" % (seconds // 86400)
    if seconds % 3600 == 0 and seconds >= 3600:
        return "%d 小时" % (seconds // 3600)
    if seconds % 60 == 0 and seconds >= 60:
        return "%d 分钟" % (seconds // 60)
    return "%d 秒" % seconds


def describe(rule):
    """"每 24 小时最多 3 帖" 这类可读描述；0 帖表示该范围内禁止发帖。"""
    if rule.max_posts == 0:
        return "禁止发帖"
    return "每 %s最多 %d 帖" % (humanize_window(rule.window_seconds), rule.max_posts)


def source_label(rule):
    """规则来源：指定用户 / 某角色 / 全部用户。"""
    if isinstance(rule, PostLimit):
        return "指定用户"
    if rule.role:
        return "%s规则" % ROLE_LABELS.get(rule.role, rule.role)
    return "全部用户规则"


def find_rule(user, board_id):
    """返回生效中的规则；优先级：指定用户 > 角色规则 > 全部用户；版面规则 > 全站规则。"""
    user_id = getattr(user, "id", user)
    role = getattr(user, "role", None)
    best, best_priority = None, 0

    for rule in PostLimit.query.filter_by(user_id=user_id, is_enabled=True).all():
        if rule.board_id == board_id:
            priority = 6
        elif rule.board_id is None:
            priority = 5
        else:
            continue
        if priority > best_priority:
            best, best_priority = rule, priority

    for rule in BoardLimit.query.filter_by(is_enabled=True).all():
        if rule.board_id is not None and rule.board_id != board_id:
            continue
        if rule.role is not None and rule.role != role:
            continue
        if rule.role:
            priority = 4 if rule.board_id is not None else 2
        else:
            priority = 3 if rule.board_id is not None else 1
        if priority > best_priority:
            best, best_priority = rule, priority
    return best


def _stamps(user_id, board_id, window_seconds):
    """窗口内该用户发出的全部时间戳（升序）；board_id 为空表示不限版面。"""
    since = utcnow() - timedelta(seconds=int(window_seconds))
    topics = db.session.query(Topic.created_at).filter(
        Topic.author_id == user_id, Topic.created_at >= since
    )
    posts = db.session.query(Post.created_at).join(Topic, Topic.id == Post.topic_id).filter(
        Post.author_id == user_id, Post.created_at >= since
    )
    if board_id:
        topics = topics.filter(Topic.board_id == board_id)
        posts = posts.filter(Topic.board_id == board_id)
    stamps = [row[0] for row in topics.all()] + [row[0] for row in posts.all()]
    stamps.sort()
    return stamps


def usage_count(user_id, board_id, window_seconds):
    return len(_stamps(user_id, board_id, window_seconds))


def quota_state(user, board_id):
    """当前用户的额度快照；没有生效规则（或对象是官方号）时返回 None。

    返回字段：rule / label / used / remaining / next_at / global / scope / max_posts。
    """
    if getattr(user, "is_official", False):
        return None  # 站点官方号发帖不限量
    user_id = getattr(user, "id", None)
    rule = find_rule(user, board_id)
    if rule is None:
        return None
    stamps = _stamps(user_id, rule.board_id, rule.window_seconds)
    used = len(stamps)
    remaining = max(0, rule.max_posts - used)
    next_at = None
    if used >= rule.max_posts:
        # 需要再有 (used - max_posts + 1) 帖过期；最后一帖的下标是 used - max_posts
        index = used - rule.max_posts
        if 0 <= index < len(stamps):
            next_at = stamps[index] + timedelta(seconds=int(rule.window_seconds))
    return {
        "rule": rule,
        "label": describe(rule),
        "max_posts": rule.max_posts,
        "window_seconds": rule.window_seconds,
        "used": used,
        "remaining": remaining,
        "next_at": next_at,
        "global": rule.board_id is None,
        "source": source_label(rule),
        "scope": "全站所有版面"
        if rule.board_id is None
        else (rule.board.name if rule.board else "该版面"),
    }


def block_message(state, action="发帖"):
    """额度用尽时给用户的提示；还有额度或没有规则时返回 None。"""
    if state is None or state["remaining"] > 0:
        return None
    where = "全站" if state["global"] else "「%s」" % state["scope"]
    if state["max_posts"] == 0:
        return "你在%s被设置为「禁止发帖」，无法在这里发帖或回复" % where
    text = "你在%s的限额为「%s」，额度已用完（已发 %d 帖）" % (
        where,
        state["label"],
        state["used"],
    )
    if state["next_at"]:
        text += "，预计 %s（UTC）后可再次%s" % (
            state["next_at"].strftime("%Y-%m-%d %H:%M"),
            action,
        )
    return text
