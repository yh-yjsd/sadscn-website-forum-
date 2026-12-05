"""发帖限额：管理员按「用户 × 版面」限定滚动时间窗内最多发几帖。

计数口径：主题 + 回复都算一帖；软删除的内容同样计数（避免“发完就删”绕过限额）。
生效优先级：该用户在该版面的规则 > 该用户的全站规则；停用的规则不生效。
"""

from datetime import timedelta

from .extensions import db
from .models import Post, PostLimit, Topic, utcnow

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
    """"每 24 小时最多 3 帖" 这类可读描述。"""
    return "每 %s最多 %d 帖" % (humanize_window(rule.window_seconds), rule.max_posts)


def find_rule(user_id, board_id):
    """返回生效中的规则：版面规则优先，其次全站规则；都没有则 None。"""
    if board_id:
        rule = PostLimit.query.filter_by(
            user_id=user_id, board_id=board_id, is_enabled=True
        ).first()
        if rule is not None:
            return rule
    return PostLimit.query.filter(
        PostLimit.user_id == user_id,
        PostLimit.board_id.is_(None),
        PostLimit.is_enabled.is_(True),
    ).first()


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


def quota_state(user_id, board_id):
    """当前用户的额度快照；没有生效规则时返回 None。

    返回字段：rule / label / used / remaining / next_at / global / scope / max_posts。
    """
    rule = find_rule(user_id, board_id)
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
        "scope": "全站所有版面"
        if rule.board_id is None
        else (rule.board.name if rule.board else "该版面"),
    }


def block_message(state, action="发帖"):
    """额度用尽时给用户的提示；还有额度或没有规则时返回 None。"""
    if state is None or state["remaining"] > 0:
        return None
    where = "全站" if state["global"] else "「%s」" % state["scope"]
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
