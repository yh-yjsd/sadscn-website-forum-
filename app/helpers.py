"""通用工具：渲染清洗、权限装饰器、限速、@提及、颜色校验、分页。"""

import colorsys
import re
import threading
import time
from datetime import datetime
from functools import wraps

import bleach
import markdown
from flask import abort, current_app, request, url_for
from flask_login import current_user
from markupsafe import Markup
from sqlalchemy import and_, or_, select

from .crypto import constant_time_equals
from .extensions import db
from .models import (
    ROLE_RANK,
    Board,
    Notification,
    Post,
    Topic,
    TopicVisibilityUser,
    User,
)

# --------------------------------------------------------------------------- #
# Markdown + bleach 白名单
# --------------------------------------------------------------------------- #

_MD = markdown.Markdown(
    extensions=["extra", "sane_lists", "nl2br"],
    output_format="html",
)

ALLOWED_TAGS = [
    "p", "br", "hr", "strong", "em", "del", "ins", "blockquote",
    "code", "pre", "a", "ul", "ol", "li",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "table", "thead", "tbody", "tr", "th", "td",
    "img", "span", "sup", "sub",
]
ALLOWED_ATTRS = {
    "a": ["href", "title", "rel"],
    "img": ["src", "alt", "title", "data-align"],
    "code": ["class"],
    "span": ["class"],
    "th": ["align"],
    "td": ["align"],
}
ALLOWED_PROTOCOLS = ["http", "https", "mailto"]

MENTION_RE = re.compile(r"@([A-Za-z0-9_\u4e00-\u9fa5-]{2,32})")
MENTION_SPLIT_RE = re.compile(r"(@[A-Za-z0-9_\u4e00-\u9fa5-]{2,32})")


def _link_mentions(html):
    """在已清洗的 HTML 文本节点里把 @用户名 变成站内链接（跳过标签与代码块）。"""
    parts = re.split(r"(<[^>]+>)", html)
    stack = []
    out = []
    for part in parts:
        if part.startswith("<"):
            tag = part[1:].split()[0].rstrip("/>").lower() if len(part) > 1 else ""
            if tag in ("pre", "code", "a"):
                if part.endswith("/>"):
                    pass
                elif tag in ("pre", "code", "a"):
                    if part[1] == "/":
                        if stack and stack[-1] == tag:
                            stack.pop()
                    elif not part.endswith("/>"):
                        stack.append(tag)
            out.append(part)
            continue
        if stack:
            out.append(part)
            continue
        pieces = []
        for chunk in MENTION_SPLIT_RE.split(part):
            if not chunk.startswith("@"):
                pieces.append(chunk)
                continue
            name = chunk[1:]
            target = User.find_by_login(name)
            if target:
                pieces.append(
                    '<a class="mention" href="%s">@%s</a>'
                    % (url_for("forum.user_profile", uid=target.id), bleach.clean(name))
                )
            else:
                pieces.append(chunk)
        out.append("".join(pieces))
    return "".join(out)


IMG_ALIGN_RE = re.compile(r"!\[([^\]]*)\]\((\S+?)\)\{align=(left|center|right)\}")
IMG_ALIGN_TAG_RE = re.compile(r"<img([^>]*?)\sdata-align=\"(left|center|right)\"([^>]*?)>")
INLINE_CARD_RE = re.compile(r"\[\[card:(\d+)\]\]")
MAX_INLINE_CARDS = 7


def count_card_markers(text):
    """统计正文里 [[card:N]] 标记数量（发帖/编辑时校验上限）。"""
    return len(INLINE_CARD_RE.findall(text or ""))


def inline_card_ids(text):
    """正文里引用到的卡片 id 集合（用于避免底部重复展示）。"""
    return {int(value) for value in INLINE_CARD_RE.findall(text or "")}


def _preprocess_images(text):
    """把 ![alt](url){align=center} 转成带 data-align 的 img，交给后面统一包裹。"""

    def repl(match):
        alt = bleach.clean(match.group(1), tags=[], strip=True)
        src = bleach.clean(match.group(2), tags=[], strip=True)
        return '<img src="%s" alt="%s" data-align="%s">' % (src, alt, match.group(3))

    return IMG_ALIGN_RE.sub(repl, text)


def _wrap_aligned_images(html):
    """把 data-align 的图片包成 span，交给 CSS 控制居中/靠左/靠右。"""

    def repl(match):
        align = match.group(2)
        rest = (match.group(1) + " " + match.group(3)).strip()
        return '<span class="img-align-%s"><img %s></span>' % (align, rest)

    return IMG_ALIGN_TAG_RE.sub(repl, html)


def _inline_cards(html, limit=MAX_INLINE_CARDS):
    """把 [[card:N]] 渲染成沙箱 iframe；超过上限的标记原样保留。"""
    from .models import CodeCard

    used = {"count": 0}

    def repl(match):
        if used["count"] >= limit:
            return match.group(0)
        used["count"] += 1
        card = db.session.get(CodeCard, int(match.group(1)))
        if card is None or card.is_disabled:
            return '<span class="muted">[代码卡片不可用]</span>'
        return (
            '<div class="inline-card"><iframe class="code-card-frame" src="%s"'
            ' sandbox="allow-scripts" loading="lazy" title="代码卡片"></iframe></div>'
            % url_for("forum.sandbox", cid=card.id)
        )

    return INLINE_CARD_RE.sub(repl, html)


def render_markdown(text):
    """Markdown → 白名单 HTML（含 @提及、图片对齐、内嵌代码卡片）。"""
    if not text:
        return Markup("")
    _MD.reset()
    raw_html = _MD.convert(_preprocess_images(text))
    clean = bleach.clean(
        raw_html,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRS,
        protocols=ALLOWED_PROTOCOLS,
        strip=True,
        strip_comments=True,
    )
    clean = _wrap_aligned_images(clean)
    clean = _link_mentions(clean)
    clean = _inline_cards(clean)
    return Markup(clean)


def excerpt(text, limit=120):
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


# --------------------------------------------------------------------------- #
# 权限
# --------------------------------------------------------------------------- #

def admin_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_admin:
            abort(404)
        return func(*args, **kwargs)

    return wrapper


def owner_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_owner:
            abort(404)
        return func(*args, **kwargs)

    return wrapper


def can_modify(obj):
    """作者本人或管理员+ 可编辑/删除内容。"""
    if not current_user.is_authenticated:
        return False
    if current_user.is_admin:
        return True
    return getattr(obj, "author_id", None) == current_user.id


# --------------------------------------------------------------------------- #
# 版块访问级别 + 主题可见性（取最严格：先过版块门槛，再过主题可见性）
# --------------------------------------------------------------------------- #

def _active_user(user):
    """Flask-Login 的 UserMixin.is_authenticated 跟随 is_active：被封禁/注销视为未登录。"""
    return user is not None and bool(getattr(user, "is_authenticated", False))


def is_admin_user(user=None):
    user = current_user if user is None else user
    return _active_user(user) and bool(getattr(user, "is_admin", False))


def can_access_board(board, user=None):
    """当前用户角色是否达到版块最低角色（member/contributor/admin/owner）。"""
    user = current_user if user is None else user
    if board is None or not _active_user(user):
        return False
    return getattr(user, "rank", 0) >= ROLE_RANK.get(board.min_role or "member", 1)


def accessible_boards(user=None):
    """当前用户能看到的版块（按排序返回），首页/发帖页使用。"""
    user = current_user if user is None else user
    rows = Board.query.order_by(Board.sort_order.asc(), Board.id.asc()).all()
    return [row for row in rows if can_access_board(row, user)]


def _topic_visibility_conditions(user):
    """构造主题查询的过滤条件：版块门槛 + 主题可见性（管理员不过滤可见性）。"""
    conditions = []
    board_ids = [row.id for row in Board.query.all() if can_access_board(row, user)]
    conditions.append(Topic.board_id.in_(board_ids) if board_ids else db.false())
    if not is_admin_user(user):
        allow_ids = select(TopicVisibilityUser.topic_id).where(
            TopicVisibilityUser.user_id == user.id,
            TopicVisibilityUser.kind == "allow",
        )
        deny_ids = select(TopicVisibilityUser.topic_id).where(
            TopicVisibilityUser.user_id == user.id,
            TopicVisibilityUser.kind == "deny",
        )
        conditions.append(
            or_(
                Topic.author_id == user.id,
                Topic.visibility == "public",
                Topic.visibility.is_(None),
                and_(Topic.visibility == "allow", Topic.id.in_(allow_ids)),
                and_(Topic.visibility == "deny", Topic.id.notin_(deny_ids)),
            )
        )
    return conditions


def visible_to_query(query, user=None):
    """给实体为 Topic 的查询追加版块门槛 + 主题可见性过滤（管理员只过版块门槛）。"""
    user = current_user if user is None else user
    if not _active_user(user):
        return query.filter(db.false())
    for condition in _topic_visibility_conditions(user):
        query = query.filter(condition)
    return query


def visible_topic_ids_select(user=None):
    """可见主题 id 的 SELECT，用于给 Post 等关联查询做子查询过滤。"""
    user = current_user if user is None else user
    stmt = select(Topic.id)
    if not _active_user(user):
        return stmt.where(db.false())
    for condition in _topic_visibility_conditions(user):
        stmt = stmt.where(condition)
    return stmt


def safe_next_url(target, fallback_endpoint="forum.index"):
    """防开放重定向：只接受站内相对路径。"""
    if not target:
        return url_for(fallback_endpoint)
    if target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for(fallback_endpoint)


# --------------------------------------------------------------------------- #
# 限速（单进程内存，配合 Waitress 4 线程；Fail2Ban 级需求请上 Nginx limit_req）
# --------------------------------------------------------------------------- #

class RateLimiter:
    def __init__(self):
        self._lock = threading.Lock()
        self._hits = {}

    def _prune(self, key, window):
        now = time.monotonic()
        hits = [t for t in self._hits.get(key, []) if now - t < window]
        if hits:
            self._hits[key] = hits
        else:
            self._hits.pop(key, None)
        return hits

    def too_many(self, key, limit, window):
        with self._lock:
            return len(self._prune(key, window)) >= limit

    def hit(self, key, window):
        with self._lock:
            now = time.monotonic()
            hits = [t for t in self._hits.get(key, []) if now - t < window]
            hits.append(now)
            self._hits[key] = hits
            return len(hits)

    def clear(self, key):
        with self._lock:
            self._hits.pop(key, None)

    def remaining(self, key, limit, window):
        with self._lock:
            return max(0, limit - len(self._prune(key, window)))

    def retry_after(self, key, window):
        with self._lock:
            hits = self._prune(key, window)
            if not hits:
                return 0
            return max(1, int(window - (time.monotonic() - hits[0])))


limiter = RateLimiter()

LOGIN_WINDOW = 600
TOTP_WINDOW = 600


def client_ip():
    if current_app.config.get("TRUST_PROXY"):
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def login_key(username):
    return "login:%s:%s" % (client_ip(), (username or "").strip().lower())


def login_blocked(username):
    return limiter.too_many(login_key(username), current_app.config["LOGIN_MAX_FAILURES"], LOGIN_WINDOW)


def login_retry_after(username):
    return limiter.retry_after(login_key(username), LOGIN_WINDOW)


def record_login_failure(username):
    limiter.hit(login_key(username), LOGIN_WINDOW)


def clear_login_failures(username):
    limiter.clear(login_key(username))


def totp_key(uid):
    return "totp:%s" % uid


def totp_blocked(uid):
    return limiter.too_many(totp_key(uid), current_app.config["TOTP_MAX_FAILURES"], TOTP_WINDOW)


def totp_retry_after(uid):
    return limiter.retry_after(totp_key(uid), TOTP_WINDOW)


def record_totp_failure(uid):
    limiter.hit(totp_key(uid), TOTP_WINDOW)


def clear_totp_failures(uid):
    limiter.clear(totp_key(uid))


def post_allowed(uid):
    key = "post:%s" % uid
    if limiter.too_many(key, 1, current_app.config["POST_INTERVAL_SECONDS"]):
        return False
    limiter.hit(key, current_app.config["POST_INTERVAL_SECONDS"])
    return True


# --------------------------------------------------------------------------- #
# 头衔颜色
# --------------------------------------------------------------------------- #

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def valid_hex_color(value):
    return bool(HEX_COLOR_RE.fullmatch(value or ""))


def is_blue_family(hex_color):
    """HSV 色相 180°~270° 且饱和度 ≥0.2 判为蓝色系（近灰不算）。"""
    if not valid_hex_color(hex_color):
        return False
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, s, _ = colorsys.rgb_to_hsv(r, g, b)
    return s >= 0.2 and 0.5 <= h <= 0.75


def check_title_color(target, color, setter):
    """蓝色系头衔只允许出现在管理岗身上，且设置者是本人或站主。"""
    if not valid_hex_color(color):
        abort(400)
    if is_blue_family(color):
        if not target.is_admin or not (setter.id == target.id or setter.is_owner):
            abort(403)


# --------------------------------------------------------------------------- #
# @提及
# --------------------------------------------------------------------------- #

def notify_mentions(content_md, actor, topic, post=None):
    """解析 @用户名/昵称 → 盲索引查人 → 写站内通知（同帖/同主题去重，不通知自己）。"""
    names = set(MENTION_RE.findall(content_md or ""))
    created = 0
    for name in names:
        target = User.find_by_login(name)
        if not target or target.id == actor.id or not target.is_active:
            continue
        exists = Notification.query.filter_by(user_id=target.id, kind="mention")
        if post is not None:
            if exists.filter_by(post_id=post.id).first():
                continue
        else:
            if exists.filter_by(topic_id=topic.id).filter(Notification.post_id.is_(None)).first():
                continue
        db.session.add(
            Notification(
                user_id=target.id,
                actor_id=actor.id,
                kind="mention",
                topic_id=topic.id,
                post_id=post.id if post is not None else None,
            )
        )
        created += 1
    return created


# --------------------------------------------------------------------------- #
# 分页 / 杂项
# --------------------------------------------------------------------------- #

def page_arg():
    try:
        page = int(request.args.get("page", 1))
    except (TypeError, ValueError):
        page = 1
    return max(1, page)


def paginate(query, page, per_page):
    return query.paginate(page=page, per_page=per_page, error_out=False)


def fmt_time(dt):
    if not dt:
        return ""
    return dt.strftime("%Y-%m-%d %H:%M")


def humanize(dt):
    if not dt:
        return ""
    now = datetime.utcnow()
    delta = (now - dt).total_seconds()
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return "%d 分钟前" % (delta // 60)
    if delta < 86400:
        return "%d 小时前" % (delta // 3600)
    if delta < 86400 * 7:
        return "%d 天前" % (delta // 86400)
    return dt.strftime("%Y-%m-%d")


def wants_json():
    return request.path.startswith("/api/") or request.accept_mimetypes.best == "application/json"


def role_at_least_min(user, min_role):
    return user.rank >= ROLE_RANK.get(min_role, 1)


def flash_once(message, category="info"):
    flash(message, category)


def get_or_404(model, ident):
    return db.session.get(model, ident) or abort(404)


def load_topic_or_404(tid):
    topic = db.session.get(Topic, tid)
    if topic is None:
        abort(404)
    return topic


def load_post_or_404(pid):
    post = db.session.get(Post, pid)
    if post is None:
        abort(404)
    return post


def constant_time_str_eq(a, b):
    return constant_time_equals(a, b)
