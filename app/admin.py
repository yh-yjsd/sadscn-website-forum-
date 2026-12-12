"""管理后台：版块 / 置顶加精 / 举报处理 / 头像治理 / 代码卡片下架 / 站主账号管理。"""

import re
import secrets
from datetime import timedelta

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from .crypto import blind_index, hash_token
from .extensions import db
from .helpers import (
    admin_required,
    check_title_color,
    owner_required,
    page_arg,
    paginate,
)
from .mail import send_activation_mail, smtp_configured
from .models import (
    Site,
    SitePage,
    REPORT_REASONS,
    REPORT_STATUS_LABELS,
    ROLE_LABELS,
    ROLE_RANK,
    Board,
    BoardLimit,
    CodeCard,
    EmailToken,
    Notification,
    Post,
    PostLimit,
    Meta,
    RecoveryCode,
    Report,
    Topic,
    User,
    utcnow,
)

from .limits import MAX_POSTS, MAX_WINDOW_SECONDS, WINDOW_UNITS, describe, usage_count
from .names import valid_nickname, valid_username

bp = Blueprint("admin", __name__, url_prefix="/admin")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

REPORTS_PER_PAGE = 50


def _user_or_404(uid):
    user = db.session.get(User, uid)
    if user is None:
        abort(404)
    if user.is_official:
        abort(403)  # 站点官方号不受站主/管理员管辖（不能封禁、降级、限额、重置）
    return user


def _target_info(report):
    model = Topic if report.target_type == "topic" else Post
    target = db.session.get(model, report.target_id)
    if target is None:
        return {"title": "（内容不存在）", "excerpt": "", "url": None, "deleted": True}
    if report.target_type == "topic":
        return {
            "title": target.title,
            "excerpt": (target.content or "")[:200],
            "url": url_for("forum.topic", tid=target.id),
            "deleted": bool(target.is_deleted),
        }
    topic_obj = db.session.get(Topic, target.topic_id)
    return {
        "title": "回复（主题：%s）" % (topic_obj.title if topic_obj else target.topic_id),
        "excerpt": (target.content or "")[:200],
        "url": url_for("forum.topic", tid=target.topic_id) + "#floor-%d" % target.floor,
        "deleted": bool(target.is_deleted),
        "floor": target.floor,
    }


# --------------------------------------------------------------------------- #
# 后台首页
# --------------------------------------------------------------------------- #

@bp.route("")
@login_required
@admin_required
def dashboard():
    stats = {
        "pending": Report.query.filter_by(status="pending").count(),
        "today_reports": Report.query.filter(
            Report.created_at >= utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        ).count(),
        "users": User.query.count(),
        "topics": Topic.query.filter_by(is_deleted=False).count(),
        "posts": Post.query.filter_by(is_deleted=False).count(),
        "cards": CodeCard.query.count(),
    }
    recent = (
        Report.query.order_by(Report.created_at.desc()).limit(5).all()
    )
    return render_template(
        "admin.html",
        stats=stats,
        recent=[(row, _target_info(row)) for row in recent],
    )


# --------------------------------------------------------------------------- #
# 举报列表 / 处理（记录永久保留，无删除接口）
# --------------------------------------------------------------------------- #

@bp.route("/reports")
@login_required
@admin_required
def reports():
    status = request.args.get("status", "pending")
    if status not in ("pending", "resolved", "dismissed", "all"):
        status = "pending"
    query = Report.query
    if status != "all":
        query = query.filter_by(status=status)
    pager = paginate(query.order_by(Report.created_at.desc()), page_arg(), REPORTS_PER_PAGE)
    items = [(row, _target_info(row)) for row in pager.items]
    counts = {
        "pending": Report.query.filter_by(status="pending").count(),
        "resolved": Report.query.filter_by(status="resolved").count(),
        "dismissed": Report.query.filter_by(status="dismissed").count(),
        "all": Report.query.count(),
    }
    return render_template(
        "admin_reports.html",
        pager=pager,
        items=items,
        status=status,
        counts=counts,
        reasons=REPORT_REASONS,
        status_labels=REPORT_STATUS_LABELS,
    )


@bp.route("/reports/<int:rid>/handle", methods=["POST"])
@login_required
@admin_required
def handle_report(rid):
    report = db.session.get(Report, rid)
    if report is None:
        abort(404)
    if report.status != "pending":
        abort(400)  # 已处理过的不可重复处理
    action = request.form.get("action")
    note = (request.form.get("note") or "").strip()[:500]
    if action not in ("remove", "dismiss") or not note:
        abort(400)  # 处理必须留备注

    if action == "remove":
        model = Topic if report.target_type == "topic" else Post
        target = db.session.get(model, report.target_id)
        if target is not None:
            target.is_deleted = True  # 软删除，内容本体留存
        report.status = "resolved"
    else:
        report.status = "dismissed"
    report.handled_by = current_user.id
    report.handled_at = utcnow()
    report.handle_note = note
    Notification.query.filter_by(report_id=rid).update({"is_read": True})
    db.session.commit()
    current_app.logger.info(
        "report_handle id=%s action=%s operator=%s", rid, action, current_user.id
    )
    flash("举报已处理", "success")
    return redirect(url_for("admin.reports", status=request.form.get("status", "pending")))


# --------------------------------------------------------------------------- #
# 版块 / 置顶 / 加精
# --------------------------------------------------------------------------- #

@bp.route("/boards", methods=["GET", "POST"])
@login_required
@admin_required
def boards():
    role_options = [
        (key, ROLE_LABELS[key]) for key in sorted(ROLE_RANK, key=ROLE_RANK.get)
    ]
    role_labels = ROLE_LABELS
    if request.method == "POST":
        board_id = request.form.get("id", type=int)
        name = (request.form.get("name") or "").strip()[:64]
        slug = (request.form.get("slug") or "").strip().lower()
        description = (request.form.get("description") or "").strip()[:255]
        sort_order = request.form.get("sort_order", 0, type=int) or 0
        min_role = (request.form.get("min_role") or "member").strip()
        if min_role not in ROLE_RANK:
            flash("最低角色不合法", "error")
            return redirect(url_for("admin.boards"))
        if not name or not SLUG_RE.fullmatch(slug):
            flash("版块名称必填，slug 只能是小写字母/数字/下划线/短横线（≤32）", "error")
            return redirect(url_for("admin.boards"))
        clash = Board.query.filter((Board.slug == slug) | (Board.name == name))
        if board_id:
            clash = clash.filter(Board.id != board_id)
        if clash.first():
            flash("版块名称或 slug 已存在", "error")
            return redirect(url_for("admin.boards"))
        if board_id:
            board_obj = db.session.get(Board, board_id) or abort(404)
            board_obj.name, board_obj.slug = name, slug
            board_obj.description, board_obj.sort_order = description, sort_order
            board_obj.min_role = min_role
            current_app.logger.info("board_updated id=%s", board_id)
        else:
            db.session.add(
                Board(
                    name=name,
                    slug=slug,
                    description=description,
                    sort_order=sort_order,
                    min_role=min_role,
                )
            )
            current_app.logger.info("board_created slug=%s", slug)
        db.session.commit()
        flash("版块已保存", "success")
        return redirect(url_for("admin.boards"))

    rows = Board.query.order_by(Board.sort_order.asc(), Board.id.asc()).all()
    return render_template(
        "admin_boards.html",
        boards=rows,
        role_options=role_options,
        role_labels=role_labels,
    )


@bp.route("/topic/<int:tid>/pin", methods=["POST"])
@login_required
@admin_required
def pin_topic(tid):
    topic_obj = db.session.get(Topic, tid) or abort(404)
    topic_obj.is_pinned = not topic_obj.is_pinned
    db.session.commit()
    flash("已置顶" if topic_obj.is_pinned else "已取消置顶", "success")
    return redirect(request.referrer or url_for("forum.topic", tid=tid))


@bp.route("/topic/<int:tid>/digest", methods=["POST"])
@login_required
@admin_required
def digest_topic(tid):
    topic_obj = db.session.get(Topic, tid) or abort(404)
    topic_obj.is_digest = not topic_obj.is_digest
    db.session.commit()
    flash("已加精" if topic_obj.is_digest else "已取消加精", "success")
    return redirect(request.referrer or url_for("forum.topic", tid=tid))


# --------------------------------------------------------------------------- #
# 头像 / 代码卡片治理
# --------------------------------------------------------------------------- #

@bp.route("/users/<int:uid>/avatar/reset", methods=["POST"])
@login_required
@admin_required
def reset_avatar(uid):
    user = _user_or_404(uid)
    if user.is_owner and user.id != current_user.id:
        abort(403)
    user.avatar_att_id = None  # 置空回默认头像，原附件留存审计
    db.session.commit()
    current_app.logger.info("avatar_reset operator=%s target=%s", current_user.id, uid)
    flash("已重置为默认头像", "success")
    return redirect(request.referrer or url_for("admin.users"))


@bp.route("/users/<int:uid>/avatar", methods=["POST"])
@login_required
@admin_required
def set_avatar(uid):
    """站主 / 管理员给任意账号（含官方号）设置或清除头像。"""
    from .auth import _owned_attachment

    user = db.session.get(User, uid)
    if user is None:
        abort(404)
    if user.is_owner and user.id != current_user.id:
        abort(403)
    if request.form.get("clear_avatar") == "1":
        user.avatar_att_id = None
        message = "已重置为默认头像"
    else:
        att_id = request.form.get("avatar_att_id", type=int)
        if not att_id:
            flash("请先选择并上传一张头像图片", "error")
            return redirect(url_for("admin.users"))
        att = _owned_attachment(att_id, "avatar")
        user.avatar_att_id = att.id
        message = "已为该账号设置头像"
    db.session.commit()
    current_app.logger.info(
        "avatar_set_by_owner target=%s att=%s operator=%s",
        uid, user.avatar_att_id, current_user.id,
    )
    flash(message, "success")
    return redirect(url_for("admin.users"))


@bp.route("/codecard/<int:cid>/disable", methods=["POST"])
@login_required
@admin_required
def disable_card(cid):
    card = db.session.get(CodeCard, cid) or abort(404)
    card.is_disabled = True  # 下架只置标记，原代码留存备查
    db.session.commit()
    current_app.logger.info("codecard_disabled id=%s operator=%s", cid, current_user.id)
    flash("代码卡片已下架", "success")
    return redirect(request.referrer or url_for("forum.index"))


# --------------------------------------------------------------------------- #
# 站主：账号管理
# --------------------------------------------------------------------------- #

def _password_policy(password):
    return isinstance(password, str) and 8 <= len(password) <= 128


@bp.route("/users")
@login_required
@owner_required
def users():
    rows = User.query.filter_by(is_deleted=False).order_by(User.id.asc()).all()
    return render_template("admin_users.html", users=rows)


@bp.route("/users/new", methods=["GET", "POST"])
@login_required
@owner_required
def new_user():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        nickname = (request.form.get("nickname") or "").strip()
        email = (request.form.get("email") or "").strip()
        role = request.form.get("role", "member")
        if role not in ("guest", "member", "contributor", "admin"):
            role = "member"
        if not valid_username(username):
            flash("用户名只能用英文字母、数字和连字符（2~32 位，首尾须为字母或数字）", "error")
            return redirect(url_for("admin.new_user"))
        if nickname and not valid_nickname(nickname):
            flash("昵称可用中文、字母、数字、下划线和连字符（2~20 位，不能有空格）", "error")
            return redirect(url_for("admin.new_user"))
        if email and not EMAIL_RE.fullmatch(email):
            flash("邮箱格式不正确", "error")
            return redirect(url_for("admin.new_user"))
        if smtp_configured() and not email:
            flash("已配置 SMTP 时必须填写邮箱（用于发送激活邮件）", "error")
            return redirect(url_for("admin.new_user"))
        if User.find_by_username(username) or User.find_by_nickname(username):
            flash("用户名已存在", "error")
            return redirect(url_for("admin.new_user"))
        if nickname and (User.find_by_nickname(nickname) or User.find_by_username(nickname)):
            flash("昵称已被占用", "error")
            return redirect(url_for("admin.new_user"))
        if email and User.find_by_email(email):
            flash("邮箱已被使用", "error")
            return redirect(url_for("admin.new_user"))

        user = User(
            username=username,
            username_bidx=blind_index(username),
            nickname=nickname or None,
            nickname_bidx=blind_index(nickname) if nickname else None,
            email=email or None,
            email_bidx=blind_index(email) if email else None,
            role=role,
            is_active=False,
            must_change_password=True,
            created_at=utcnow(),
        )
        temp_password = None
        use_mail = bool(smtp_configured() and email)
        if use_mail:
            user.password_hash = None  # 等激活链接里自行设密码
        else:
            # 无 SMTP：线下发临时密码，账号立即生效但首登强制改密
            temp_password = secrets.token_urlsafe(9)
            user.set_password(temp_password)
            user.is_active = True
        db.session.add(user)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("用户名或邮箱已存在", "error")
            return redirect(url_for("admin.new_user"))

        if use_mail:
            raw_token = secrets.token_urlsafe(32)
            db.session.add(
                EmailToken(
                    user_id=user.id,
                    purpose="activate",
                    token_hash=hash_token(raw_token),
                    expires_at=utcnow() + timedelta(hours=48),
                )
            )
            db.session.commit()
            sent = send_activation_mail(user, raw_token, current_app.config["SITE_URL"])
            current_app.logger.info("user_created id=%s by=%s mail=%s", user.id, current_user.id, sent)
            if sent:
                flash("账号已创建，激活邮件已发送至 %s" % email, "success")
            else:
                flash("账号已创建，但激活邮件发送失败；请用后台“重置密码”线下发放", "warn")
        else:
            current_app.logger.info("user_created id=%s by=%s temp_password=1", user.id, current_user.id)
            flash("账号已创建。临时密码（仅显示一次，首登强制改密）：%s" % temp_password, "success")
        return redirect(url_for("admin.users"))

    return render_template("admin_user_new.html")


@bp.route("/users/<int:uid>/ban", methods=["POST"])
@login_required
@owner_required
def ban_user(uid):
    user = _user_or_404(uid)
    if user.is_deleted:
        abort(404)
    if user.is_owner:
        abort(403)  # 站主不可被封禁
    if user.id == current_user.id:
        abort(403)
    hours = request.form.get("duration", type=int) or 0
    user.is_active = False
    user.banned_until = utcnow() + timedelta(hours=hours) if hours > 0 else None
    db.session.commit()
    current_app.logger.info(
        "user_banned id=%s hours=%s operator=%s", uid, hours, current_user.id
    )
    if hours > 0:
        flash("账号已封禁 %d 小时，到期自动解封" % hours, "success")
    else:
        flash("账号已永久封禁（可随时手动解禁）", "success")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:uid>/delete", methods=["POST"])
@login_required
@owner_required
def delete_user(uid):
    from .models import soft_delete_user

    user = _user_or_404(uid)
    if user.is_owner or user.id == current_user.id:
        abort(403)
    soft_delete_user(user)
    db.session.commit()
    current_app.logger.info("user_deleted id=%s operator=%s", uid, current_user.id)
    flash("账号已注销：内容保留，显示为「已注销用户」", "success")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:uid>/unban", methods=["POST"])
@login_required
@owner_required
def unban_user(uid):
    user = _user_or_404(uid)
    if user.is_deleted:
        abort(404)
    user.is_active = True
    user.banned_until = None
    db.session.commit()
    current_app.logger.info("user_unbanned id=%s operator=%s", uid, current_user.id)
    flash("账号已解封", "success")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:uid>/reset", methods=["POST"])
@login_required
@owner_required
def reset_password(uid):
    user = _user_or_404(uid)
    if user.is_owner and user.id != current_user.id:
        abort(403)
    temp_password = secrets.token_urlsafe(9)
    user.set_password(temp_password)
    user.must_change_password = True
    synced = False
    if user.is_owner:
        # 站主重置自己的密码时，官方号同步成同一个临时密码
        from .auth import sync_official_password

        synced = sync_official_password(temp_password)
    db.session.commit()
    current_app.logger.info(
        "password_reset_by_owner id=%s operator=%s official_synced=%s",
        uid, current_user.id, synced,
    )
    flash("已重置密码。临时密码（仅显示一次，首登强制改密）：%s" % temp_password, "success")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:uid>/identity", methods=["POST"])
@login_required
@owner_required
def set_identity(uid):
    """站主直接改任意账号（含官方号）的用户名 / 昵称 / 邮箱，不消耗改名额度。"""
    user = db.session.get(User, uid)
    if user is None:
        abort(404)
    username = (request.form.get("username") or "").strip()
    nickname = (request.form.get("nickname") or "").strip()
    email = (request.form.get("email") or "").strip()

    if not valid_username(username):
        flash("用户名只能用英文字母、数字和连字符（2~32 位，首尾须为字母或数字）", "error")
        return redirect(url_for("admin.users"))
    if nickname and not valid_nickname(nickname):
        flash("昵称可用中文、字母、数字、下划线和连字符（2~20 位，不能有空格）", "error")
        return redirect(url_for("admin.users"))
    if email and not EMAIL_RE.fullmatch(email):
        flash("邮箱格式不正确", "error")
        return redirect(url_for("admin.users"))

    taken = User.find_by_username(username) or User.find_by_nickname(username)
    if taken is not None and taken.id != user.id:
        flash("用户名已被占用（昵称与用户名互斥）", "error")
        return redirect(url_for("admin.users"))
    if nickname:
        taken = User.find_by_nickname(nickname) or User.find_by_username(nickname)
        if taken is not None and taken.id != user.id:
            flash("昵称已被占用（昵称与用户名互斥）", "error")
            return redirect(url_for("admin.users"))
    if email:
        taken = User.find_by_email(email)
        if taken is not None and taken.id != user.id:
            flash("邮箱已被其他账号使用", "error")
            return redirect(url_for("admin.users"))

    old = (user.username, user.nickname, user.email)
    user.username = username
    user.username_bidx = blind_index(username)
    user.nickname = nickname or None
    user.nickname_bidx = blind_index(nickname) if nickname else None
    user.email = email or None
    user.email_bidx = blind_index(email) if email else None
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("保存失败：用户名/昵称/邮箱与现有账号冲突", "error")
        return redirect(url_for("admin.users"))
    current_app.logger.info(
        "identity_updated id=%s operator=%s changed=%s",
        uid,
        current_user.id,
        old != (username, nickname or None, email or None),
    )
    flash("已更新该账号的名称与邮箱（不消耗改名额度）", "success")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:uid>/role", methods=["POST"])
@login_required
@owner_required
def set_role(uid):
    user = _user_or_404(uid)
    new_role = request.form.get("role")
    if user.is_owner or new_role not in ("guest", "member", "contributor", "admin"):
        abort(403)
    old_role = user.role
    user.role = new_role
    if new_role == "member":
        user.title = None
        user.title_color = None  # 降级清头衔与颜色
    db.session.commit()
    current_app.logger.info(
        "role_changed id=%s %s->%s operator=%s", uid, old_role, new_role, current_user.id
    )
    flash("角色已更新", "success")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:uid>/title", methods=["POST"])
@login_required
@owner_required
def set_title(uid):
    # 官方号也允许站主设置头衔（其它管理动作仍返回 403）
    user = db.session.get(User, uid)
    if user is None:
        abort(404)
    if not user.can_have_title:
        abort(400)  # 目标无头衔资格
    color = (request.form.get("title_color") or "").strip() or None
    if color:
        check_title_color(user, color, current_user)
    user.title = (request.form.get("title") or "").strip()[:20] or None
    user.title_color = color
    db.session.commit()
    current_app.logger.info("title_set id=%s operator=%s", uid, current_user.id)
    flash("头衔已更新", "success")
    return redirect(url_for("admin.users"))


@bp.route("/users/<int:uid>/2fa/reset", methods=["POST"])
@login_required
@owner_required
def reset_2fa(uid):
    user = _user_or_404(uid)
    if user.is_owner:
        abort(403)  # 站主 2FA 只能本人改
    user.totp_secret = None
    RecoveryCode.query.filter_by(user_id=uid).delete()
    db.session.commit()
    current_app.logger.info("2fa_reset operator=%s target=%s", current_user.id, uid)
    flash("已重置该账号的 2FA，下次登录需重新绑定", "success")
    return redirect(url_for("admin.users"))


# --------------------------------------------------------------------------- #
# 发帖限额（管理员可设：某用户 × 某版面，或全站）
# --------------------------------------------------------------------------- #

def _limit_target_or_404(uid):
    user = _user_or_404(uid)
    if user.is_owner:
        abort(403)  # 站主不受发帖限额约束
    if user.is_admin and not current_user.is_owner:
        abort(403)  # 管理岗的限额只有站主能设
    return user


def _can_limit(user):
    """与 _limit_target_or_404 同规则，供模板判断是否显示入口。"""
    if user.is_owner:
        return False
    if user.is_admin and not current_user.is_owner:
        return False
    return True


def _parse_amounts():
    """解析「帖数 + 时间窗」，返回 (data, error)。"""
    try:
        max_posts = int((request.form.get("max_posts") or "").strip())
        window_value = int((request.form.get("window_value") or "").strip())
    except ValueError:
        return None, "帖数与时间窗都必须填整数"
    unit = request.form.get("window_unit", "hour")
    if unit not in WINDOW_UNITS:
        return None, "时间单位不支持"
    window_seconds = window_value * WINDOW_UNITS[unit]
    if not 0 <= max_posts <= MAX_POSTS:
        return None, "帖数需在 0~%d 之间（0 = 禁止发帖）" % MAX_POSTS
    if not 60 <= window_seconds <= MAX_WINDOW_SECONDS:
        return None, "时间窗需在 1 分钟 ~ 90 天之间"
    return (
        {
            "max_posts": max_posts,
            "window_seconds": window_seconds,
            "is_enabled": request.form.get("is_enabled") in ("1", "on", "true", "yes"),
        },
        None,
    )


def _parse_limit_form():
    """解析「指定用户」限额表单，返回 (data, error)。"""
    board = None
    raw_board = (request.form.get("board") or "all").strip()
    if raw_board not in ("", "all"):
        board = Board.query.filter_by(slug=raw_board).first()
        if board is None:
            return None, "所选版块不存在"
    data, error = _parse_amounts()
    if error:
        return None, error
    data["board"] = board
    return data, None


def _parse_board_limit_form():
    """解析「版面 / 角色」限额表单，返回 (data, error)。"""
    board = None
    raw_board = (request.form.get("board") or "all").strip()
    if raw_board not in ("", "all"):
        board = Board.query.filter_by(slug=raw_board).first()
        if board is None:
            return None, "所选版块不存在"
    role = (request.form.get("role") or "all").strip()
    if role == "all":
        role = None
    elif role not in ROLE_LABELS:
        return None, "所选角色不支持"
    data, error = _parse_amounts()
    if error:
        return None, error
    data["board"] = board
    data["role"] = role
    return data, None


def _limit_rows(user):
    rows = []
    for rule in (
        PostLimit.query.filter_by(user_id=user.id)
        .order_by(PostLimit.board_id.is_(None).desc(), PostLimit.board_id.asc(), PostLimit.id.asc())
        .all()
    ):
        rows.append(
            {
                "rule": rule,
                "scope": "全站"
                if rule.board_id is None
                else (rule.board.name if rule.board else "已删除版面"),
                "desc": describe(rule),
                "used": usage_count(user.id, rule.board_id, rule.window_seconds),
            }
        )
    return rows


def _board_limit_rows():
    rows = []
    for rule in (
        BoardLimit.query.order_by(
            BoardLimit.board_id.is_(None).desc(), BoardLimit.board_id.asc(), BoardLimit.id.asc()
        ).all()
    ):
        rows.append(
            {
                "rule": rule,
                "scope": "全站"
                if rule.board_id is None
                else (rule.board.name if rule.board else "已删除版面"),
                "target": ROLE_LABELS.get(rule.role, rule.role) if rule.role else "全部用户",
                "desc": describe(rule),
            }
        )
    return rows


@bp.route("/limits")
@login_required
@admin_required
def limits():
    keyword = (request.args.get("q") or "").strip()
    users = User.query.order_by(User.id.asc()).all()
    if keyword:
        needle = keyword.lower()
        users = [
            user
            for user in users
            if needle in (user.username or "").lower() or needle in (user.nickname or "").lower()
        ]
    grouped = {}
    for rule in PostLimit.query.order_by(PostLimit.user_id.asc(), PostLimit.id.asc()).all():
        grouped.setdefault(rule.user_id, []).append(rule)
    rows = [{"user": user, "rules": grouped.get(user.id, [])} for user in users]
    boards = Board.query.order_by(Board.sort_order.asc(), Board.id.asc()).all()
    return render_template(
        "admin_limits.html",
        rows=rows,
        q=keyword,
        can_limit=_can_limit,
        boards=boards,
        roles=list(ROLE_LABELS.items()),
        board_rows=_board_limit_rows(),
        max_posts=MAX_POSTS,
        max_window_days=MAX_WINDOW_SECONDS // 86400,
    )


@bp.route("/limits/board", methods=["POST"])
@login_required
@admin_required
def save_board_limit():
    data, error = _parse_board_limit_form()
    if error:
        flash(error, "error")
        return redirect(url_for("admin.limits"))
    board, role = data["board"], data["role"]
    rule = BoardLimit.query.filter_by(
        board_id=board.id if board else None, role=role
    ).first()
    if rule is None:
        rule = BoardLimit(
            board_id=board.id if board else None,
            role=role,
            created_by=current_user.id,
            created_at=utcnow(),
        )
        db.session.add(rule)
    rule.max_posts = data["max_posts"]
    rule.window_seconds = data["window_seconds"]
    rule.is_enabled = data["is_enabled"]
    rule.updated_at = utcnow()
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("保存失败：同一范围已存在规则，请重试", "error")
        return redirect(url_for("admin.limits"))
    current_app.logger.info(
        "board_limit_saved id=%s board=%s role=%s max=%s window=%s enabled=%s operator=%s",
        rule.id,
        board.id if board else "all",
        role or "all",
        rule.max_posts,
        rule.window_seconds,
        rule.is_enabled,
        current_user.id,
    )
    flash(
        "已保存：%s → %s，%s%s"
        % (
            "全站" if board is None else "「%s」" % board.name,
            ROLE_LABELS.get(role, "全部用户") if role else "全部用户",
            describe(rule),
            "" if rule.is_enabled else "（当前停用）",
        ),
        "success",
    )
    return redirect(url_for("admin.limits"))


@bp.route("/limits/board/<int:lid>/toggle", methods=["POST"])
@login_required
@admin_required
def toggle_board_limit(lid):
    rule = db.session.get(BoardLimit, lid)
    if rule is None:
        abort(404)
    rule.is_enabled = not rule.is_enabled
    rule.updated_at = utcnow()
    db.session.commit()
    flash("限额已%s" % ("启用" if rule.is_enabled else "停用"), "success")
    return redirect(url_for("admin.limits"))


@bp.route("/limits/board/<int:lid>/delete", methods=["POST"])
@login_required
@admin_required
def delete_board_limit(lid):
    rule = db.session.get(BoardLimit, lid)
    if rule is None:
        abort(404)
    db.session.delete(rule)
    db.session.commit()
    flash("已移除该限额", "success")
    return redirect(url_for("admin.limits"))


@bp.route("/limits/<int:uid>", methods=["GET", "POST"])
@login_required
@admin_required
def user_limits(uid):
    user = _limit_target_or_404(uid)
    boards = Board.query.order_by(Board.sort_order.asc(), Board.id.asc()).all()

    if request.method == "POST":
        data, error = _parse_limit_form()
        if error:
            flash(error, "error")
            return redirect(url_for("admin.user_limits", uid=uid))
        board = data["board"]
        rule = PostLimit.query.filter_by(
            user_id=user.id, board_id=board.id if board else None
        ).first()
        if rule is None:
            rule = PostLimit(
                user_id=user.id,
                board_id=board.id if board else None,
                created_by=current_user.id,
                created_at=utcnow(),
            )
            db.session.add(rule)
        rule.max_posts = data["max_posts"]
        rule.window_seconds = data["window_seconds"]
        rule.is_enabled = data["is_enabled"]
        rule.updated_at = utcnow()
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("保存失败：同一范围已存在规则，请重试", "error")
            return redirect(url_for("admin.user_limits", uid=uid))
        current_app.logger.info(
            "post_limit_saved id=%s user=%s board=%s max=%s window=%s enabled=%s operator=%s",
            rule.id,
            user.id,
            board.id if board else "all",
            rule.max_posts,
            rule.window_seconds,
            rule.is_enabled,
            current_user.id,
        )
        flash(
            "已保存：%s 在%s的限额为「%s」%s"
            % (
                user.display_name,
                "全站" if board is None else "「%s」" % board.name,
                describe(rule),
                "" if rule.is_enabled else "（当前停用，不生效）",
            ),
            "success",
        )
        return redirect(url_for("admin.user_limits", uid=uid))

    return render_template(
        "admin_user_limits.html",
        user=user,
        boards=boards,
        rows=_limit_rows(user),
        max_posts=MAX_POSTS,
        max_window_days=MAX_WINDOW_SECONDS // 86400,
    )


@bp.route("/limits/<int:uid>/<int:lid>/toggle", methods=["POST"])
@login_required
@admin_required
def toggle_limit(uid, lid):
    user = _limit_target_or_404(uid)
    rule = PostLimit.query.filter_by(id=lid, user_id=user.id).first()
    if rule is None:
        abort(404)
    rule.is_enabled = not rule.is_enabled
    rule.updated_at = utcnow()
    db.session.commit()
    current_app.logger.info(
        "post_limit_toggled id=%s user=%s enabled=%s operator=%s",
        rule.id, user.id, rule.is_enabled, current_user.id,
    )
    flash("限额已%s" % ("启用" if rule.is_enabled else "停用"), "success")
    return redirect(url_for("admin.user_limits", uid=uid))


@bp.route("/limits/<int:uid>/<int:lid>/delete", methods=["POST"])
@login_required
@admin_required
def delete_limit(uid, lid):
    user = _limit_target_or_404(uid)
    rule = PostLimit.query.filter_by(id=lid, user_id=user.id).first()
    if rule is None:
        abort(404)
    db.session.delete(rule)
    db.session.commit()
    current_app.logger.info(
        "post_limit_deleted id=%s user=%s operator=%s", lid, user.id, current_user.id
    )
    flash("已移除该发帖限额", "success")
    return redirect(url_for("admin.user_limits", uid=uid))


# --------------------------------------------------------------------------- #
# 站主：编辑注册页说明
# --------------------------------------------------------------------------- #

@bp.route("/register", methods=["GET", "POST"])
@login_required
@owner_required
def register_page():
    from .auth import DEFAULT_REGISTER_INTRO, REGISTER_INTRO_KEY

    row = db.session.get(Meta, REGISTER_INTRO_KEY)
    if request.method == "POST":
        intro = (request.form.get("intro") or "").strip()[:8000]
        if row is None:
            row = Meta(key=REGISTER_INTRO_KEY, value=intro)
            db.session.add(row)
        else:
            row.value = intro
        db.session.commit()
        flash("注册页说明已保存", "success")
        return redirect(url_for("admin.register_page"))
    return render_template(
        "admin_register.html",
        intro=(row.value if row is not None else ""),
        default_intro=DEFAULT_REGISTER_INTRO,
    )

# --------------------------------------------------------------------------- #
# 站点审核
# --------------------------------------------------------------------------- #

@bp.route("/sites")
@login_required
@admin_required
def sites():
    items = Site.query.order_by(Site.created_at.desc()).all()
    return render_template("admin_sites.html", sites=items)


@bp.route("/sites/<int:sid>/approve", methods=["POST"])
@login_required
@admin_required
def site_approve(sid):
    from .sitehub import publish_or_flash

    site = db.session.get(Site, sid)
    if site is None:
        abort(404)
    publish_or_flash(site)
    return redirect(url_for("admin.sites"))


@bp.route("/sites/<int:sid>/reject", methods=["POST"])
@login_required
@admin_required
def site_reject(sid):
    site = db.session.get(Site, sid)
    if site is None:
        abort(404)
    site.status = "draft"
    db.session.commit()
    flash("已退回草稿", "info")
    return redirect(url_for("admin.sites"))
