"""论坛内容：版块 / 主题 / 楼层 / 编辑 / 软删除 / 收藏 / 草稿 / 搜索 / 个人主页 / 沙箱。"""

import re
from datetime import datetime
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError

from .extensions import db
from .helpers import (
    MAX_INLINE_CARDS,
    accessible_boards,
    can_access_board,
    can_modify,
    count_card_markers,
    inline_card_ids,
    notify_mentions,
    page_arg,
    paginate,
    post_allowed,
    visible_to_query,
    visible_topic_ids_select,
)
from .limits import block_message, quota_state
from .models import (
    AttachmentTopic,
    MAX_VISIBILITY_USERS,
    REPORT_REASONS,
    VISIBILITY_OPTIONS,
    Board,
    CodeCard,
    Draft,
    Favorite,
    Like,
    TopicLike,
    Notification,
    Post,
    Report,
    Topic,
    TopicVisibilityUser,
    User,
    utcnow,
)

bp = Blueprint("forum", __name__)

TOPICS_PER_PAGE = 20
POSTS_PER_PAGE = 30
TITLE_MAX = 120
CONTENT_MAX = 20000


def _clean_text(value, max_len):
    value = (value or "").strip()
    if len(value) > max_len:
        value = value[:max_len]
    return value


def _valid_post_text(title=None, content=None):
    if title is not None and not (1 <= len(title) <= TITLE_MAX):
        return "标题长度需在 1~%d 字之间" % TITLE_MAX
    if content is not None and not (1 <= len(content) <= CONTENT_MAX):
        return "正文长度需在 1~%d 字之间" % CONTENT_MAX
    if content is not None and count_card_markers(content) > MAX_INLINE_CARDS:
        return "正文最多放 %d 个代码卡片（[[card:编号]]）" % MAX_INLINE_CARDS
    return None


def _clean_license(value):
    from .models import LICENSE_OPTIONS

    value = (value or "default").strip()
    if value not in LICENSE_OPTIONS:
        value = "default"
    return None if value == "default" else value


NAME_LIST_SPLIT_RE = re.compile(r"[,，]")


def _parse_name_list(raw):
    """「用户名或昵称，逗号分隔」→ 去重后的名字列表（保持输入顺序）。"""
    names = []
    for chunk in NAME_LIST_SPLIT_RE.split(raw or ""):
        name = chunk.strip()
        if name and name not in names:
            names.append(name)
    return names


def _parse_visibility_form(form, topic_obj=None):
    """解析 visibility + 名单，返回 (visibility, users, error)。

    - 表单里没有 visibility 字段时：新主题默认 public；编辑时保持原可见性且不动名单。
    - 仅当 visibility 是 allow/deny 时才解析对应名单，另一个输入框忽略。
    - 名单超过 MAX_VISIBILITY_USERS → 报错；名字找不到对应用户 → 报错。
    """
    if "visibility" not in form:
        if topic_obj is not None:
            return topic_obj.visibility or "public", None, None
        return "public", [], None
    visibility = (form.get("visibility") or "public").strip()
    if visibility not in VISIBILITY_OPTIONS:
        visibility = "public"
    if visibility not in ("allow", "deny"):
        return visibility, [], None
    raw = form.get("allow_names" if visibility == "allow" else "deny_names") or ""
    names = _parse_name_list(raw)
    if len(names) > MAX_VISIBILITY_USERS:
        return None, None, "名单最多 %d 人" % MAX_VISIBILITY_USERS
    users = []
    for name in names:
        target = User.find_by_login(name)
        if target is None:
            return None, None, "找不到用户：%s" % name
        if all(target.id != user.id for user in users):
            users.append(target)
    return visibility, users, None


def _save_visibility(topic_obj, visibility, users):
    """写入主题可见性；users 为 None 表示保持原名单不动。"""
    topic_obj.visibility = visibility
    if users is None:
        return
    TopicVisibilityUser.query.filter_by(topic_id=topic_obj.id).delete()
    kind = "allow" if visibility == "allow" else ("deny" if visibility == "deny" else None)
    if kind is None:
        return
    for target in users:
        db.session.add(
            TopicVisibilityUser(topic_id=topic_obj.id, user_id=target.id, kind=kind)
        )


def _visibility_names(topic_obj):
    """作者/管理员编辑时展示的名单名字（按名称/昵称显示）。"""
    rows = (
        TopicVisibilityUser.query.filter_by(topic_id=topic_obj.id)
        .order_by(TopicVisibilityUser.id.asc())
        .all()
    )
    return [row.user.display_name for row in rows if row.user is not None]


def _visibility_form_state(topic_obj=None):
    """给模板回填可见性表单的初始值。"""
    visibility = (topic_obj.visibility if topic_obj is not None else "public") or "public"
    allow_names = deny_names = ""
    if topic_obj is not None and visibility in ("allow", "deny"):
        names = _visibility_names(topic_obj)
        if visibility == "allow":
            allow_names = "，".join(names)
        else:
            deny_names = "，".join(names)
    return {
        "visibility": visibility,
        "allow_names": allow_names,
        "deny_names": deny_names,
    }


def _topic_or_404(tid):
    topic = db.session.get(Topic, tid)
    if topic is None:
        abort(404)
    return topic


def _can_view_topic(topic_obj, user=None):
    """版块门槛 + 主题可见性「取最严格」判定。"""
    user = current_user if user is None else user
    return can_access_board(topic_obj.board, user) and topic_obj.is_visible_to(user)


# --------------------------------------------------------------------------- #
# 首页 / 版块
# --------------------------------------------------------------------------- #

ATTACH_RE = re.compile(r"/attachment/(\d+)")


def _sync_attachment_topics(topic_obj):
    """重建「附件 → 主题」关联：正文里出现的 /attachment/<id> 记为引用。"""
    ids = set()
    texts = [topic_obj.content or ""]
    texts += [
        post.content or ""
        for post in Post.query.filter_by(topic_id=topic_obj.id).all()
    ]
    for text in texts:
        ids.update(int(value) for value in ATTACH_RE.findall(text))
    AttachmentTopic.query.filter_by(topic_id=topic_obj.id).delete()
    for aid in ids:
        db.session.add(AttachmentTopic(attachment_id=aid, topic_id=topic_obj.id))
    db.session.commit()


def _hot_order():
    """热度：回复数×3 + 点赞×4 + 精华 +25（SQLite 兼容）。"""
    like_count = (
        db.session.query(func.count(TopicLike.user_id))
        .filter(TopicLike.topic_id == Topic.id)
        .correlate(Topic)
        .scalar_subquery()
    )
    return (
        (Topic.reply_count * 3)
        + like_count * 4
        + case((Topic.is_digest.is_(True), 25), else_=0)
    )


def _sorted(order_by_time, sort):
    """置顶永远最前；sort=hot 时按热度，否则按最后回复时间。"""
    if sort == "hot":
        return order_by_time.order_by(
            Topic.is_pinned.desc(), _hot_order().desc(), Topic.last_reply_at.desc()
        )
    return order_by_time.order_by(Topic.is_pinned.desc(), Topic.last_reply_at.desc())


def _sort_arg():
    value = (request.args.get("sort") or "time").strip().lower()
    return value if value in ("time", "hot") else "time"


@bp.route("/")
def index():
    boards = accessible_boards(current_user)
    sort = _sort_arg()
    visible_topics = visible_to_query(Topic.query.filter_by(is_deleted=False), current_user)
    latest = _sorted(visible_topics, sort).limit(15).all()
    stats = {
        "topics": visible_topics.count(),
        "posts": Post.query.filter_by(is_deleted=False).count(),
        "users": User.query.filter_by(is_active=True).count(),
    }
    return render_template("index.html", boards=boards, latest=latest, stats=stats, sort=sort)


@bp.route("/b/<slug>")
def board(slug):
    board_obj = Board.query.filter_by(slug=slug).first()
    if board_obj is None or not can_access_board(board_obj, current_user):
        abort(404)
    page = page_arg()
    sort = _sort_arg()
    query = _sorted(
        visible_to_query(
            Topic.query.filter_by(board_id=board_obj.id, is_deleted=False), current_user
        ),
        sort,
    )
    pager = paginate(query, page, TOPICS_PER_PAGE)
    return render_template("board.html", board=board_obj, pager=pager, sort=sort)


# --------------------------------------------------------------------------- #
# 主题详情
# --------------------------------------------------------------------------- #

@bp.route("/topic/<int:tid>")
def topic(tid):
    topic_obj = _topic_or_404(tid)
    if topic_obj.is_deleted:
        abort(404)
    if not _can_view_topic(topic_obj):
        abort(404)
    page = page_arg()
    query = Post.query.filter_by(topic_id=tid).order_by(Post.floor.asc())
    pager = paginate(query, page, POSTS_PER_PAGE)
    posts = pager.items

    # 正文里用 [[card:N]] 内嵌的卡片不再在底部重复展示
    inline_ids = inline_card_ids(topic_obj.content)
    for post_obj in posts:
        inline_ids |= inline_card_ids(post_obj.content)

    post_ids = [post.id for post in posts if not post.is_deleted]
    likes = {}
    liked = set()
    if post_ids:
        rows = (
            db.session.query(Like.post_id, func.count(Like.user_id))
            .filter(Like.post_id.in_(post_ids))
            .group_by(Like.post_id)
            .all()
        )
        likes = dict(rows)
        liked = {
            row.post_id
            for row in Like.query.filter(
                Like.user_id == current_user.id, Like.post_id.in_(post_ids)
            ).all()
        }

    cards = (
        CodeCard.query.filter_by(topic_id=tid)
        .filter(CodeCard.post_id.is_(None))
        .order_by(CodeCard.id.asc())
        .all()
    )
    cards = [card for card in cards if card.id not in inline_ids]
    cards_by_post = {}
    reply_cards = (
        CodeCard.query.filter_by(topic_id=tid)
        .filter(CodeCard.post_id.isnot(None))
        .order_by(CodeCard.id.asc())
        .all()
    )
    for card in reply_cards:
        if card.id in inline_ids:
            continue
        cards_by_post.setdefault(card.post_id, []).append(card)

    is_favorited = (
        Favorite.query.filter_by(user_id=current_user.id, topic_id=tid).first() is not None
    )
    my_reports = {
        row.target_type + ":" + str(row.target_id)
        for row in Report.query.filter_by(reporter_id=current_user.id, status="pending").all()
    }
    author = db.session.get(User, topic_obj.author_id)
    visibility_names = []
    if topic_obj.visibility in ("allow", "deny") and (
        current_user.is_admin or current_user.id == topic_obj.author_id
    ):
        visibility_names = _visibility_names(topic_obj)

    return render_template(
        "topic.html",
        topic=topic_obj,
        author=author,
        pager=pager,
        posts=posts,
        likes=likes,
        liked=liked,
        topic_like_count=TopicLike.query.filter_by(topic_id=tid).count(),
        topic_liked=TopicLike.query.filter_by(
            topic_id=tid, user_id=current_user.id
        ).first()
        is not None,
        cards=cards,
        cards_by_post=cards_by_post,
        is_favorited=is_favorited,
        my_reports=my_reports,
        can_modify=can_modify,
        reasons=REPORT_REASONS,
        reply_quota=quota_state(current_user, topic_obj.board_id),
        visibility_names=visibility_names,
    )


# --------------------------------------------------------------------------- #
# 发帖 / 回帖
# --------------------------------------------------------------------------- #

@bp.route("/topic/new", methods=["GET", "POST"])
@login_required
def new_topic():
    boards = accessible_boards(current_user)
    draft = None
    draft_id = request.args.get("draft", type=int)
    if draft_id:
        draft = Draft.query.filter_by(id=draft_id, user_id=current_user.id).first()
    selected = request.args.get("board") or (draft and _board_slug(draft.board_id)) or ""

    if request.method == "POST":
        board_obj = None
        slug = request.form.get("board", "").strip()
        if slug:
            board_obj = Board.query.filter_by(slug=slug).first()
        if board_obj is None:
            board_id = request.form.get("board_id", type=int)
            board_obj = db.session.get(Board, board_id) if board_id else None
        if board_obj is None:
            abort(400)
        # 版块访问级别低于门槛：既不显示也不能发帖
        if not can_access_board(board_obj, current_user):
            abort(404)

        title = _clean_text(request.form.get("title"), TITLE_MAX)
        content = (request.form.get("content") or "").strip()
        visibility, visibility_users, visibility_error = _parse_visibility_form(request.form)
        error = visibility_error or _valid_post_text(title=title, content=content)
        if error:
            flash(error, "error")
            return render_template(
                "new_topic.html",
                boards=boards,
                selected=slug,
                title=title,
                content=content,
                draft=None,
                quota=quota_state(current_user, board_obj.id),
                visibility=request.form.get("visibility") or "public",
                allow_names=request.form.get("allow_names") or "",
                deny_names=request.form.get("deny_names") or "",
                license=request.form.get("license") or "default",
            )
        blocked = block_message(quota_state(current_user, board_obj.id), "发帖")
        if blocked:
            flash(blocked, "error")
            return redirect(url_for("forum.new_topic", board=board_obj.slug))
        if not post_allowed(current_user.id):
            flash("发帖过于频繁，请 %d 秒后再试" % current_app.config["POST_INTERVAL_SECONDS"], "error")
            return redirect(url_for("forum.new_topic", board=board_obj.slug))

        topic_obj = Topic(
            board_id=board_obj.id,
            author_id=current_user.id,
            title=title,
            content=content,
            license=_clean_license(request.form.get("license")),
            visibility=visibility,
            created_at=utcnow(),
            last_reply_at=utcnow(),
        )
        db.session.add(topic_obj)
        db.session.flush()
        _save_visibility(topic_obj, visibility, visibility_users)
        notify_mentions(content, current_user, topic_obj, post=None)

        draft_to_delete = request.form.get("draft_id", type=int)
        if draft_to_delete:
            Draft.query.filter_by(id=draft_to_delete, user_id=current_user.id).delete()

        db.session.commit()
        _sync_attachment_topics(topic_obj)
        current_app.logger.info("topic_created id=%s board=%s", topic_obj.id, board_obj.id)
        return redirect(url_for("forum.topic", tid=topic_obj.id))

    return render_template(
        "new_topic.html",
        boards=boards,
        selected=selected,
        title=(draft.title if draft else ""),
        content=(draft.content if draft else ""),
        draft=draft,
        quota=quota_state(current_user, _board_id_by_slug(selected)),
        **_visibility_form_state(),
    )


def _board_slug(board_id):
    board_obj = db.session.get(Board, board_id) if board_id else None
    return board_obj.slug if board_obj else ""


def _board_id_by_slug(slug):
    if not slug:
        return None
    board_obj = Board.query.filter_by(slug=slug).first()
    return board_obj.id if board_obj else None


@bp.route("/topic/<int:tid>/reply", methods=["POST"])
@login_required
def reply(tid):
    topic_obj = _topic_or_404(tid)
    if topic_obj.is_deleted:
        abort(404)
    if not _can_view_topic(topic_obj):
        abort(404)
    content = (request.form.get("content") or "").strip()
    error = _valid_post_text(content=content)
    if error:
        flash(error, "error")
        return redirect(url_for("forum.topic", tid=tid))
    blocked = block_message(quota_state(current_user, topic_obj.board_id), "回复")
    if blocked:
        flash(blocked, "error")
        return redirect(url_for("forum.topic", tid=tid))
    if not post_allowed(current_user.id):
        flash("回复过于频繁，请 %d 秒后再试" % current_app.config["POST_INTERVAL_SECONDS"], "error")
        return redirect(url_for("forum.topic", tid=tid))

    # 事务内取最大楼层 +1，唯一约束兜底重试一次
    for attempt in range(2):
        max_floor = (
            db.session.query(func.max(Post.floor)).filter_by(topic_id=tid).scalar() or 1
        )
        post = Post(
            topic_id=tid,
            author_id=current_user.id,
            floor=max_floor + 1,
            content=content,
            created_at=utcnow(),
        )
        db.session.add(post)
        topic_obj.reply_count = (topic_obj.reply_count or 0) + 1
        topic_obj.last_reply_at = utcnow()
        try:
            db.session.flush()
        except IntegrityError:
            db.session.rollback()
            if attempt == 1:
                flash("楼层冲突，请重试", "error")
                return redirect(url_for("forum.topic", tid=tid))
            continue
        notify_mentions(content, current_user, topic_obj, post=post)
        db.session.commit()
        current_app.logger.info("reply_created topic=%s post=%s floor=%s", tid, post.id, post.floor)
        return redirect(url_for("forum.topic", tid=tid) + "#floor-%d" % post.floor)

    return redirect(url_for("forum.topic", tid=tid))


# --------------------------------------------------------------------------- #
# 编辑 / 删除
# --------------------------------------------------------------------------- #

@bp.route("/topic/<int:tid>/edit", methods=["GET", "POST"])
@login_required
def edit_topic(tid):
    topic_obj = _topic_or_404(tid)
    if not can_modify(topic_obj):
        abort(403)
    if not _can_view_topic(topic_obj):
        abort(404)
    if request.method == "POST":
        title = _clean_text(request.form.get("title"), TITLE_MAX)
        content = (request.form.get("content") or "").strip()
        visibility, visibility_users, visibility_error = _parse_visibility_form(
            request.form, topic_obj
        )
        error = visibility_error or _valid_post_text(title=title, content=content)
        if error:
            flash(error, "error")
        else:
            topic_obj.title = title
            topic_obj.content = content
            topic_obj.license = _clean_license(request.form.get("license"))
            _save_visibility(topic_obj, visibility, visibility_users)
            notify_mentions(content, current_user, topic_obj, post=None)
            db.session.commit()
            _sync_attachment_topics(topic_obj)
            current_app.logger.info("topic_edited id=%s by=%s", tid, current_user.id)
            flash("主题已更新", "success")
            return redirect(url_for("forum.topic", tid=tid))
    return render_template(
        "edit.html",
        mode="topic",
        topic=topic_obj,
        post=None,
        **_visibility_form_state(topic_obj),
    )


@bp.route("/post/<int:pid>/edit", methods=["GET", "POST"])
@login_required
def edit_post(pid):
    post = db.session.get(Post, pid)
    if post is None:
        abort(404)
    if not can_modify(post):
        abort(403)
    topic_obj = _topic_or_404(post.topic_id)
    if not _can_view_topic(topic_obj):
        abort(404)
    if request.method == "POST":
        content = (request.form.get("content") or "").strip()
        error = _valid_post_text(content=content)
        if error:
            flash(error, "error")
        else:
            post.content = content
            notify_mentions(content, current_user, topic_obj, post=post)
            db.session.commit()
            _sync_attachment_topics(topic_obj)
            current_app.logger.info("post_edited id=%s by=%s", pid, current_user.id)
            flash("回复已更新", "success")
            return redirect(url_for("forum.topic", tid=post.topic_id) + "#floor-%d" % post.floor)
    return render_template("edit.html", mode="post", topic=topic_obj, post=post)


@bp.route("/topic/<int:tid>/delete", methods=["POST"])
@login_required
def delete_topic(tid):
    topic_obj = _topic_or_404(tid)
    if not can_modify(topic_obj):
        abort(403)
    if not _can_view_topic(topic_obj):
        abort(404)
    if not topic_obj.is_deleted:
        topic_obj.is_deleted = True
        db.session.commit()
        current_app.logger.info("topic_soft_deleted id=%s by=%s", tid, current_user.id)
        flash("主题已删除（保留记录占位）", "success")
    return redirect(url_for("forum.board", slug=topic_obj.board.slug))


@bp.route("/post/<int:pid>/delete", methods=["POST"])
@login_required
def delete_post(pid):
    post = db.session.get(Post, pid)
    if post is None:
        abort(404)
    if not can_modify(post):
        abort(403)
    parent_topic = db.session.get(Topic, post.topic_id)
    if parent_topic is None or not _can_view_topic(parent_topic):
        abort(404)
    if not post.is_deleted:
        post.is_deleted = True
        topic_obj = db.session.get(Topic, post.topic_id)
        if topic_obj is not None and topic_obj.reply_count:
            topic_obj.reply_count -= 1
        db.session.commit()
        current_app.logger.info("post_soft_deleted id=%s by=%s", pid, current_user.id)
        flash("回复已删除（保留楼层占位）", "success")
    return redirect(url_for("forum.topic", tid=post.topic_id) + "#floor-%d" % post.floor)


# --------------------------------------------------------------------------- #
# 收藏 / 草稿
# --------------------------------------------------------------------------- #

@bp.route("/topic/<int:tid>/favorite", methods=["POST"])
@login_required
def favorite(tid):
    topic_obj = _topic_or_404(tid)
    if topic_obj.is_deleted:
        abort(404)
    if not _can_view_topic(topic_obj):
        abort(404)
    row = Favorite.query.filter_by(user_id=current_user.id, topic_id=tid).first()
    if row is None:
        db.session.add(Favorite(user_id=current_user.id, topic_id=tid))
        flash("已加入收藏", "success")
    else:
        db.session.delete(row)
        flash("已取消收藏", "info")
    db.session.commit()
    return redirect(url_for("forum.topic", tid=tid))


@bp.route("/favorites")
@login_required
def favorites():
    page = page_arg()
    query = (
        Topic.query.join(Favorite, Favorite.topic_id == Topic.id)
        .filter(Favorite.user_id == current_user.id, Topic.is_deleted.is_(False))
        .order_by(Favorite.created_at.desc())
    )
    query = visible_to_query(query, current_user)
    pager = paginate(query, page, TOPICS_PER_PAGE)
    return render_template("favorites.html", pager=pager)


@bp.route("/drafts")
@login_required
def drafts():
    rows = (
        Draft.query.filter_by(user_id=current_user.id)
        .order_by(Draft.updated_at.desc())
        .all()
    )
    return render_template("drafts.html", drafts=rows)


@bp.route("/drafts/<int:did>/delete", methods=["POST"])
@login_required
def delete_draft(did):
    row = Draft.query.filter_by(id=did, user_id=current_user.id).first()
    if row is None:
        abort(404)
    db.session.delete(row)
    db.session.commit()
    flash("草稿已删除", "success")
    return redirect(url_for("forum.drafts"))


@bp.route("/notifications")
@login_required
def notifications():
    rows = (
        Notification.query.filter_by(user_id=current_user.id)
        .order_by(Notification.created_at.desc())
        .limit(100)
        .all()
    )
    return render_template("notifications.html", notifications=rows)


# --------------------------------------------------------------------------- #
# 搜索（应用内解密扫描）
# --------------------------------------------------------------------------- #

@bp.route("/search")
@login_required
def search():
    keyword = (request.args.get("q") or "").strip()
    results = []
    total_scanned = 0
    if keyword:
        needle = keyword.lower()
        topic_hits = {}
        for topic_obj in (
            visible_to_query(Topic.query.filter_by(is_deleted=False), current_user)
            .order_by(Topic.created_at.desc())
            .limit(5000)
            .all()
        ):
            total_scanned += 1
            if needle in (topic_obj.title or "").lower() or needle in (topic_obj.content or "").lower():
                topic_hits[topic_obj.id] = "主题"
        if len(topic_hits) < 100:
            visible_topic_ids = visible_topic_ids_select(current_user)
            for post in (
                Post.query.filter(
                    Post.is_deleted.is_(False), Post.topic_id.in_(visible_topic_ids)
                )
                .order_by(Post.created_at.desc())
                .limit(5000)
                .all()
            ):
                total_scanned += 1
                if post.topic_id not in topic_hits and needle in (post.content or "").lower():
                    topic_hits[post.topic_id] = "回复"
        if topic_hits:
            rows = (
                visible_to_query(
                    Topic.query.filter(
                        Topic.id.in_(list(topic_hits)[:100]), Topic.is_deleted.is_(False)
                    ),
                    current_user,
                )
                .order_by(Topic.last_reply_at.desc())
                .all()
            )
            results = [(row, topic_hits[row.id]) for row in rows]
    return render_template(
        "search.html", q=keyword, results=results, total_scanned=total_scanned
    )


# --------------------------------------------------------------------------- #
# 使用指南（docs/使用指南.md 渲染成站内页面，改文档即改页面）
# --------------------------------------------------------------------------- #

GUIDE_FILE = Path(__file__).resolve().parent.parent / "docs" / "使用指南.md"
_guide_cache = {"mtime": None, "text": ""}


def _load_guide():
    try:
        stat = GUIDE_FILE.stat()
    except OSError:
        return None, None
    if _guide_cache["mtime"] != stat.st_mtime:
        _guide_cache["text"] = GUIDE_FILE.read_text(encoding="utf-8")
        _guide_cache["mtime"] = stat.st_mtime
    return _guide_cache["text"], datetime.fromtimestamp(stat.st_mtime)


@bp.route("/about")
def about():
    if not current_user.is_authenticated:
        # 未登录：跳到公开文档站
        return redirect(current_app.config["DOCS_URL"], code=302)
    text, updated = _load_guide()
    if text is None:
        abort(404)
    return render_template("about.html", body=text, updated=updated)


# --------------------------------------------------------------------------- #
# 个人主页
# --------------------------------------------------------------------------- #

@bp.route("/user/<int:uid>")
@login_required
def user_profile(uid):
    user = db.session.get(User, uid)
    if user is None:
        abort(404)
    topics = (
        visible_to_query(
            Topic.query.filter_by(author_id=uid, is_deleted=False), current_user
        )
        .order_by(Topic.created_at.desc())
        .limit(10)
        .all()
    )
    posts = (
        Post.query.filter(
            Post.author_id == uid,
            Post.is_deleted.is_(False),
            Post.topic_id.in_(visible_topic_ids_select(current_user)),
        )
        .order_by(Post.created_at.desc())
        .limit(10)
        .all()
    )
    return render_template("user.html", user=user, topics=topics, posts=posts)


# --------------------------------------------------------------------------- #
# 代码卡片沙箱
# --------------------------------------------------------------------------- #

SANDBOX_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; img-src data: blob:; "
    "font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'"
)


@bp.route("/sandbox/<int:cid>")
@login_required
def sandbox(cid):
    card = db.session.get(CodeCard, cid)
    if card is None or card.is_disabled:
        abort(404)
    doc = (
        "<!doctype html><html><head><meta charset=\"utf-8\">"
        '<meta http-equiv="Content-Security-Policy" content="%s">'
        "<style>%s</style></head>"
        "<body>%s<script>%s</script></body></html>"
        % (SANDBOX_CSP, card.css or "", card.html or "", card.js or "")
    )
    resp = make_response(doc)
    resp.headers["Content-Security-Policy"] = SANDBOX_CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --------------------------------------------------------------------------- #
# 举报（v7）
# --------------------------------------------------------------------------- #

@bp.route("/report", methods=["POST"])
@login_required
def report():
    start_of_day = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    today_count = Report.query.filter(
        Report.reporter_id == current_user.id, Report.created_at >= start_of_day
    ).count()
    if today_count >= current_app.config["REPORT_DAILY_LIMIT"]:
        abort(429)

    target_type = request.form.get("target_type")
    reason = request.form.get("reason")
    if target_type not in ("topic", "post") or reason not in REPORT_REASONS:
        abort(400)
    target_id = request.form.get("target_id", type=int)
    if not target_id:
        abort(400)

    target = db.session.get(Topic if target_type == "topic" else Post, target_id)
    if target is None or target.is_deleted:
        abort(400)

    target_topic_id = target.id if target_type == "topic" else target.topic_id

    duplicate = Report.query.filter_by(
        reporter_id=current_user.id,
        target_type=target_type,
        target_id=target_id,
        status="pending",
    ).first()
    if duplicate:
        flash("你已举报过该内容，管理员正在处理", "info")
        return redirect(url_for("forum.topic", tid=target_topic_id))

    detail = (request.form.get("detail") or "").strip()[:500] or None
    row = Report(
        reporter_id=current_user.id,
        target_type=target_type,
        target_id=target_id,
        reason=reason,
        detail=detail,
        created_at=utcnow(),
    )
    db.session.add(row)
    db.session.flush()

    # 通知所有在职管理员与站主（举报人自己是管理岗时不通知自己）
    admins = User.query.filter(
        User.role.in_(("admin", "owner")), User.is_active.is_(True)
    ).all()
    for admin in admins:
        if admin.id != current_user.id:
            db.session.add(
                Notification(
                    user_id=admin.id,
                    actor_id=current_user.id,
                    kind="report",
                    report_id=row.id,
                )
            )
    db.session.commit()
    current_app.logger.info(
        "report_new id=%s reporter=%s target=%s:%s",
        row.id, current_user.id, target_type, target_id,
    )
    flash("举报已提交，管理员会尽快处理", "success")
    return redirect(url_for("forum.topic", tid=target_topic_id))
