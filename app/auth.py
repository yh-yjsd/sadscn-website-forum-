"""账号体系：登录 / 退出 / 激活 / 找回密码 / 首登改密 / TOTP 双因素 / 个人设置。"""

import base64
import io
import re
import secrets
from datetime import timedelta

import pyotp
import qrcode
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy.exc import IntegrityError

from .crypto import blind_index, constant_time_equals, hash_token
from .extensions import db
from .helpers import (
    check_title_color,
    clear_login_failures,
    clear_totp_failures,
    client_ip,
    limiter,
    login_blocked,
    login_retry_after,
    record_login_failure,
    record_totp_failure,
    safe_next_url,
    totp_blocked,
    totp_retry_after,
    valid_hex_color,
)
from .mail import send_activation_mail, send_reset_mail, smtp_configured
from .models import Attachment, EmailToken, Meta, RecoveryCode, User, utcnow
from .names import (
    name_change_state,
    normalized,
    record_change,
    valid_nickname,
    valid_username,
)

bp = Blueprint("auth", __name__)

PASSWORD_MIN = 8
PASSWORD_MAX = 128

ACTIVATE_TTL = timedelta(hours=48)
RESET_TTL = timedelta(minutes=30)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

REGISTER_INTRO_KEY = "register_intro"
DEFAULT_REGISTER_INTRO = """## 如何加入豆浆论坛

1. 在下方输入你的**邮箱**并提交，系统会自动为你创建一个临时账号；
2. 查收激活邮件（48 小时内有效），点开链接**设置密码**，完成后会自动登录；
3. 刚注册的账号是**访客权限**：只能访问个人设置，暂时看不到论坛内容；
4. 等待站主/管理员在后台为你开通权限，开通后即可正常浏览、发帖。

没有收到邮件？先检查垃圾箱；若仍没有，可在本页重新提交，或联系站主提供邮箱手动处理。
建议首次登录后顺手绑定两步验证（2FA）。"""


def _guest_username(email):
    """由邮箱本地部分生成可用用户名；重名时加随机后缀。"""
    import secrets

    base = re.sub(r"[^a-z0-9-]", "", email.split("@")[0].lower())[:20]
    if len(base) < 2:
        base = "user"
    if len(base) < 2 or base[0].isdigit() or base[-1] == "-":
        base = "u" + base
    candidate = base[:24]
    for _ in range(20):
        if User.find_by_username(candidate) is None:
            return candidate
        candidate = "%s-%s" % (base[:18], secrets.token_hex(2))
    return "user-" + secrets.token_hex(4)


def register_intro():
    row = db.session.get(Meta, REGISTER_INTRO_KEY)
    return (row.value if row is not None and row.value.strip() else DEFAULT_REGISTER_INTRO)


# --------------------------------------------------------------------------- #
# 内部工具
# --------------------------------------------------------------------------- #

def _valid_password(password):
    return isinstance(password, str) and PASSWORD_MIN <= len(password) <= PASSWORD_MAX


def sync_official_password(raw_password):
    """站主改密时，把同一个明文密码同步给站点官方号（保持「密码同站主」）。

    只在改密者是站主时生效；返回是否发生了同步。
    """
    if not current_user.is_authenticated or not current_user.is_owner:
        return False
    official = User.query.filter_by(is_official=True).first()
    if official is None:
        return False
    official.set_password(raw_password)
    return True


def _issue_email_token(user, purpose, ttl):
    """作废同类旧 token，签发一次性新 token（库里只存 SHA-256）。"""
    EmailToken.query.filter_by(user_id=user.id, purpose=purpose, used_at=None).update(
        {"used_at": utcnow()}
    )
    raw = secrets.token_urlsafe(32)
    db.session.add(
        EmailToken(
            user_id=user.id,
            purpose=purpose,
            token_hash=hash_token(raw),
            expires_at=utcnow() + ttl,
        )
    )
    db.session.commit()
    return raw


def _load_email_token(raw, purpose):
    if not raw:
        return None
    row = EmailToken.query.filter_by(token_hash=hash_token(raw), purpose=purpose).first()
    if row is None or row.used_at is not None or row.expires_at < utcnow():
        return None
    return row


def _complete_login(user, remember=False):
    session.pop("pending_2fa_uid", None)
    session.pop("pending_next", None)
    session.pop("pending_totp_secret", None)
    session.permanent = True
    login_user(user, remember=remember)
    clear_login_failures(user.username)
    clear_totp_failures(user.id)


def _next_target():
    return request.form.get("next") or request.args.get("next")


# --------------------------------------------------------------------------- #
# 登录 / 退出
# --------------------------------------------------------------------------- #

@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("forum.index"))
    if session.get("pending_2fa_uid") and request.method == "GET":
        return redirect(url_for("auth.login_2fa"))

    username = ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        remember = request.form.get("remember") == "1"

        if login_blocked(username):
            current_app.logger.info("login_locked ip=%s", client_ip())
            flash("登录尝试过于频繁，请 %d 秒后再试" % login_retry_after(username), "error")
            return render_template("login.html", username=username, next=_next_target()), 429

        user = User.find_by_login(username)
        if user is None or not user.check_password(password):
            record_login_failure(username)
            current_app.logger.info("login_failed ip=%s", client_ip())
            flash("用户名/昵称或密码不正确", "error")
            return render_template("login.html", username=username, next=_next_target())

        if not user.is_active:
            # 定时封禁到期：登录时自动解封
            if user.banned_until and utcnow() >= user.banned_until:
                user.is_active = True
                user.banned_until = None
                db.session.commit()
            else:
                flash("账号尚未激活，请联系站主", "error")
                return render_template("login.html", username=username, next=_next_target())

        clear_login_failures(username)
        session["pending_next"] = safe_next_url(_next_target())

        # 首登必须改密；管理岗未绑定 TOTP 必须先绑定
        if user.must_change_password or (user.needs_totp and not user.totp_secret):
            session.permanent = True
            login_user(user, remember=False)
            target = "auth.change_password" if user.must_change_password else "auth.setup_2fa"
            current_app.logger.info("login_first_step uid=%s target=%s", user.id, target)
            return redirect(url_for(target))

        if user.needs_totp:
            session.clear()
            session["pending_2fa_uid"] = user.id
            session["pending_next"] = safe_next_url(_next_target())
            return redirect(url_for("auth.login_2fa"))

        target = safe_next_url(session.get("pending_next"))
        _complete_login(user, remember)
        current_app.logger.info("login_ok uid=%s", user.id)
        return redirect(target)

    return render_template("login.html", username=username, next=_next_target())


@bp.route("/login/2fa", methods=["GET", "POST"])
def login_2fa():
    if current_user.is_authenticated:
        return redirect(url_for("forum.index"))
    uid = session.get("pending_2fa_uid")
    if not uid:
        return redirect(url_for("auth.login"))
    user = db.session.get(User, uid)
    if user is None or not user.is_active:
        session.pop("pending_2fa_uid", None)
        return redirect(url_for("auth.login"))

    if totp_blocked(uid):
        return (
            render_template(
                "login_2fa.html",
                locked=True,
                retry_after=totp_retry_after(uid),
            ),
            429,
        )

    if request.method == "POST":
        code = re.sub(r"\s+", "", request.form.get("code", ""))
        if not code:
            flash("请输入动态码或恢复码", "error")
            return render_template("login_2fa.html")

        if user.totp_secret and len(code) == 6 and code.isdigit():
            if pyotp.TOTP(user.totp_secret).verify(code, valid_window=1):
                target = safe_next_url(session.get("pending_next"))
                _complete_login(user, remember=True)
                current_app.logger.info("login_2fa_ok uid=%s", uid)
                return redirect(target)

        # 恢复码兜底：只存 SHA-256、一次性、常数时间比较
        for row in RecoveryCode.query.filter_by(user_id=uid, used_at=None).all():
            if constant_time_equals(row.code_hash, hash_token(code)):
                row.used_at = utcnow()
                db.session.commit()
                clear_totp_failures(uid)
                session.pop("pending_2fa_uid", None)
                session.permanent = True
                login_user(user, remember=True)
                current_app.logger.info("login_2fa_recovery uid=%s", uid)
                flash("已使用恢复码登录，请立即重新绑定 2FA 并保存新的恢复码", "warn")
                return redirect(url_for("auth.setup_2fa"))

        record_totp_failure(uid)
        current_app.logger.info("login_2fa_failed uid=%s ip=%s", uid, client_ip())
        flash("动态码或恢复码不正确", "error")
        return render_template("login_2fa.html", attempts_left=_attempts_left(uid))

    return render_template("login_2fa.html")


def _attempts_left(uid):
    from .helpers import limiter

    return limiter.remaining(
        "totp:%s" % uid,
        current_app.config["TOTP_MAX_FAILURES"],
        current_app.config["TOTP_LOCK_SECONDS"],
    )


@bp.route("/logout")
def logout():
    if current_user.is_authenticated:
        current_app.logger.info("logout uid=%s", current_user.id)
    session.clear()
    logout_user()
    return redirect(url_for("auth.login"))


# --------------------------------------------------------------------------- #
# 激活 / 找回密码
# --------------------------------------------------------------------------- #

@bp.route("/activate/<token>", methods=["GET", "POST"])
def activate(token):
    row = _load_email_token(token, "activate")
    if row is None:
        flash("激活链接无效或已过期，请联系站主重新发送", "error")
        return redirect(url_for("auth.login"))
    user = db.session.get(User, row.user_id)
    if user is None or user.is_active:
        flash("该账号已激活或不存在", "error")
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        if not _valid_password(password):
            flash("密码至少 %d 位" % PASSWORD_MIN, "error")
        elif password != confirm:
            flash("两次输入的密码不一致", "error")
        else:
            user.set_password(password)
            user.is_active = True
            user.must_change_password = False
            row.used_at = utcnow()
            db.session.commit()
            current_app.logger.info("account_activated uid=%s", user.id)
            login_user(user)
            flash("账号已激活并已登录；当前为访客权限，等待站主开通", "success")
            return redirect(url_for("auth.profile"))
    return render_template("set_password.html", mode="activate", token=token, user=user)


@bp.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        user = User.find_by_email(email)
        # 模糊提示防枚举：无论是否存在都返回同一句话
        if user is not None and user.is_active and user.email:
            token = _issue_email_token(user, "reset", RESET_TTL)
            sent = send_reset_mail(user, token, current_app.config["SITE_URL"])
            current_app.logger.info("password_reset_requested uid=%s sent=%s", user.id, sent)
        flash("如果该邮箱对应一个账号，重置邮件已发送（30 分钟内有效）", "info")
        return redirect(url_for("auth.login"))
    return render_template("forgot.html")


@bp.route("/reset/<token>", methods=["GET", "POST"])
def reset(token):
    row = _load_email_token(token, "reset")
    if row is None:
        flash("重置链接无效或已过期，请重新申请", "error")
        return redirect(url_for("auth.forgot"))
    user = db.session.get(User, row.user_id)
    if user is None:
        flash("账号不存在", "error")
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        if not _valid_password(password):
            flash("密码至少 %d 位" % PASSWORD_MIN, "error")
        elif password != confirm:
            flash("两次输入的密码不一致", "error")
        else:
            user.set_password(password)
            user.must_change_password = False
            row.used_at = utcnow()
            db.session.commit()
            current_app.logger.info("password_reset_done uid=%s", user.id)
            flash("密码已重置，请登录", "success")
            return redirect(url_for("auth.login"))
    return render_template("set_password.html", mode="reset", token=token, user=user)


# --------------------------------------------------------------------------- #
# 修改密码（首登强制）
# --------------------------------------------------------------------------- #

@bp.route("/settings/password", methods=["GET", "POST"])
@login_required
def change_password():
    forced = bool(current_user.must_change_password)
    if request.method == "POST":
        old = request.form.get("old_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm", "")
        if not forced and not current_user.check_password(old):
            flash("当前密码不正确", "error")
        elif not _valid_password(new):
            flash("新密码至少 %d 位" % PASSWORD_MIN, "error")
        elif new != confirm:
            flash("两次输入的新密码不一致", "error")
        elif not forced and old == new:
            flash("新密码不能与当前密码相同", "error")
        else:
            current_user.set_password(new)
            current_user.must_change_password = False
            synced = sync_official_password(new)
            db.session.commit()
            current_app.logger.info(
                "password_changed uid=%s forced=%s official_synced=%s",
                current_user.id, forced, synced,
            )
            flash("密码已更新", "success")
            if current_user.needs_totp and not current_user.totp_secret:
                return redirect(url_for("auth.setup_2fa"))
            return redirect(session.pop("pending_next", None) or url_for("forum.index"))
    return render_template("change_password.html", forced=forced)


# --------------------------------------------------------------------------- #
# 修改用户名 / 昵称（滚动 5 个月内最多 2 次，两者共用额度）
# --------------------------------------------------------------------------- #

@bp.route("/settings/name", methods=["GET", "POST"])
@login_required
def change_name():
    state = name_change_state(current_user)

    if request.method == "POST":
        if not current_user.check_password(request.form.get("password", "")):
            flash("当前密码不正确", "error")
            return redirect(url_for("auth.change_name"))

        new_username = normalized(request.form.get("username"))
        new_nickname = normalized(request.form.get("nickname"))
        current_nickname = current_user.nickname or ""

        changed = []
        error = None

        if new_username and new_username != current_user.username:
            if not valid_username(new_username):
                error = "用户名只能用英文字母、数字和连字符（2~32 位，首尾须为字母或数字）"
            elif User.find_by_username(new_username) or User.find_by_nickname(new_username):
                error = "该用户名已被占用"
            else:
                changed.append("username")

        if error is None and new_nickname != current_nickname:
            if new_nickname:
                if not valid_nickname(new_nickname):
                    error = "昵称可用中文、字母、数字、下划线和连字符（2~20 位，不能有空格）"
                elif User.find_by_nickname(new_nickname) or User.find_by_username(new_nickname):
                    error = "该昵称已被占用"
            if error is None:
                changed.append("nickname")

        if error:
            flash(error, "error")
            return redirect(url_for("auth.change_name"))
        if not changed:
            flash("用户名和昵称都没有变化", "info")
            return redirect(url_for("auth.change_name"))
        if len(changed) > state["remaining"]:
            flash(
                "5 个月内最多修改 %d 次名称，当前只剩 %d 次额度；本次需要 %d 次。"
                % (state["limit"], state["remaining"], len(changed)),
                "error",
            )
            return redirect(url_for("auth.change_name"))

        try:
            if "username" in changed:
                current_user.username = new_username
                current_user.username_bidx = blind_index(new_username)
            if "nickname" in changed:
                current_user.nickname = new_nickname or None
                current_user.nickname_bidx = blind_index(new_nickname) if new_nickname else None
            for kind in changed:
                record_change(current_user, kind)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("该名称已被占用，请换一个", "error")
            return redirect(url_for("auth.change_name"))

        current_app.logger.info(
            "name_changed uid=%s kinds=%s", current_user.id, ",".join(changed)
        )
        flash("名称已更新", "success")
        return redirect(url_for("auth.change_name"))

    return render_template("settings_name.html", state=state)


# --------------------------------------------------------------------------- #
# TOTP 双因素
# --------------------------------------------------------------------------- #

@bp.route("/settings/2fa", methods=["GET", "POST"])
@login_required
def setup_2fa():
    if not current_user.needs_totp and request.method == "POST":
        abort(403)  # 非管理岗 V1 不开放

    if request.method == "POST":
        secret = session.get("pending_totp_secret")
        code = re.sub(r"\s+", "", request.form.get("code", ""))
        if not current_user.needs_totp:
            abort(403)
        if not secret or not (len(code) == 6 and code.isdigit()) or not pyotp.TOTP(secret).verify(code, valid_window=1):
            flash("动态码不正确，请重试（确认认证器时间准确）", "error")
            return redirect(url_for("auth.setup_2fa"))

        current_user.totp_secret = secret
        session.pop("pending_totp_secret", None)
        RecoveryCode.query.filter_by(user_id=current_user.id).delete()
        codes = [secrets.token_hex(5) for _ in range(10)]
        for code_value in codes:
            db.session.add(RecoveryCode(user_id=current_user.id, code_hash=hash_token(code_value)))
        db.session.commit()
        clear_totp_failures(current_user.id)
        current_app.logger.info("2fa_bound uid=%s", current_user.id)
        # 恢复码仅此一次展示，不落日志
        return render_template("recovery_codes.html", codes=codes)

    secret = pyotp.random_base32()
    session["pending_totp_secret"] = secret
    uri = pyotp.TOTP(secret).provisioning_uri(
        name=current_user.display_name, issuer_name=current_app.config["SITE_NAME"]
    )
    image = qrcode.make(uri)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    qr = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    return render_template(
        "setup_2fa.html",
        qr=qr,
        secret=secret,
        already_bound=bool(current_user.totp_secret),
    )


# --------------------------------------------------------------------------- #
# 个人设置：头像 / 头衔 / 两种背景
# --------------------------------------------------------------------------- #

def _owned_attachment(att_id, kind):
    if not att_id:
        return None
    att = db.session.get(Attachment, att_id)
    if att is None or att.uploader_id != current_user.id or att.kind != kind:
        abort(403)
    return att


@bp.route("/settings/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        avatar_id = request.form.get("avatar_att_id", type=int)
        if avatar_id:
            att = _owned_attachment(avatar_id, "avatar")
            current_user.avatar_att_id = att.id
        if request.form.get("clear_avatar") == "1":
            current_user.avatar_att_id = None

        # 邮箱：用于找回密码 / 激活，本人可改
        if "email" in request.form:
            email = (request.form.get("email") or "").strip()
            if email and not EMAIL_RE.fullmatch(email):
                flash("邮箱格式不正确", "error")
                return redirect(url_for("auth.profile"))
            if email:
                other = User.find_by_email(email)
                if other is not None and other.id != current_user.id:
                    flash("该邮箱已被其他账号使用", "error")
                    return redirect(url_for("auth.profile"))
            changed = (email or None) != current_user.email
            current_user.email = email or None
            current_user.email_bidx = blind_index(email) if email else None
            if changed:
                current_app.logger.info(
                    "email_updated uid=%s has_email=%s", current_user.id, bool(email)
                )

        # 头衔：仅贡献者及以上；非资格者提交 → 403
        title_submitted = "title" in request.form
        if title_submitted:
            if not current_user.can_have_title:
                abort(403)
            current_user.title = (request.form.get("title") or "").strip()[:20] or None

        color = (request.form.get("title_color") or "").strip()
        if color:
            if not current_user.can_have_title:
                abort(403)
            check_title_color(current_user, color, current_user)
            current_user.title_color = color
        elif request.form.get("clear_title_color") == "1":
            current_user.title_color = None

        # 主页背景图：全员可设
        profile_bg_id = request.form.get("profile_bg_att_id", type=int)
        if profile_bg_id:
            att = _owned_attachment(profile_bg_id, "profile_bg")
            current_user.profile_bg_att_id = att.id
        if request.form.get("clear_profile_bg") == "1":
            current_user.profile_bg_att_id = None

        # 全站个人背景：贡献者+
        site_bg_id = request.form.get("site_bg_att_id", type=int)
        site_bg_color = (request.form.get("site_bg_color") or "").strip()
        if site_bg_id or site_bg_color or request.form.get("clear_site_bg") == "1":
            if not current_user.can_customize_bg:
                abort(403)
            if site_bg_id:
                att = _owned_attachment(site_bg_id, "site_bg")
                current_user.site_bg_att_id = att.id
                current_user.site_bg_color = None
            elif site_bg_color:
                if not valid_hex_color(site_bg_color):
                    flash("背景色需为 #RRGGBB 格式", "error")
                    return redirect(url_for("auth.profile"))
                current_user.site_bg_color = site_bg_color
                current_user.site_bg_att_id = None
            if request.form.get("clear_site_bg") == "1":
                current_user.site_bg_color = None
                current_user.site_bg_att_id = None

        db.session.commit()
        current_app.logger.info("profile_updated uid=%s", current_user.id)
        flash("已保存", "success")
        return redirect(url_for("auth.profile"))

    return render_template("settings_profile.html", state=name_change_state(current_user))


# --------------------------------------------------------------------------- #
# 注册说明页（公开；仅站主可编辑说明；已登录用户 404）
# --------------------------------------------------------------------------- #

@bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        abort(404)
    if request.method == "POST":
        email = (request.form.get("email") or "").strip()
        user = User.find_by_email(email) if EMAIL_RE.fullmatch(email) else None
        if not EMAIL_RE.fullmatch(email):
            flash("邮箱格式不正确", "error")
        elif user is None:
            # 自助开号：创建「访客」账号并发送激活邮件
            from .crypto import blind_index

            guest_name = _guest_username(email)
            user = User(
                username=guest_name,
                username_bidx=blind_index(guest_name),
                role="guest",
                email=email,
                email_bidx=blind_index(email),
                is_active=False,
                must_change_password=False,
                created_at=utcnow(),
            )
            db.session.add(user)
            db.session.commit()
            token = _issue_email_token(user, "activate", ACTIVATE_TTL)
            if send_activation_mail(user, token, current_app.config["SITE_URL"]):
                flash("激活邮件已发送，请查收（含垃圾箱）；激活后为访客权限", "success")
            else:
                flash("邮件发送失败，请稍后再试", "error")
        elif not smtp_configured():
            flash("站点暂未配置邮件服务，请直接联系站主开通账号", "warn")
        elif limiter.too_many("register:%s" % client_ip(), 5, 3600):
            flash("操作过于频繁，请稍后再试", "error")
        else:
            limiter.hit("register:%s" % client_ip(), 3600)
            if not user.is_active or not user.password_hash:
                token = _issue_email_token(user, "activate", ACTIVATE_TTL)
                if send_activation_mail(user, token, current_app.config["SITE_URL"]):
                    flash("激活邮件已发送，请查收（含垃圾箱）", "success")
                else:
                    flash("邮件发送失败，请稍后再试", "error")
            else:
                token = _issue_email_token(user, "reset", RESET_TTL)
                if send_reset_mail(user, token, current_app.config["SITE_URL"]):
                    flash("该邮箱已激活，已发送重置密码邮件（30 分钟内有效）", "success")
                else:
                    flash("邮件发送失败，请稍后再试", "error")
        return redirect(url_for("auth.register"))
    return render_template("register.html", intro=register_intro())


# --------------------------------------------------------------------------- #
# 注销自己的账号
# --------------------------------------------------------------------------- #

@bp.route("/settings/delete", methods=["GET", "POST"])
@login_required
def delete_account():
    from .models import soft_delete_user

    if current_user.is_owner or current_user.is_official:
        abort(403)
    if request.method == "POST":
        if not current_user.check_password(request.form.get("password", "")):
            flash("密码不正确", "error")
        else:
            user = current_user._get_current_object()
            soft_delete_user(user)
            db.session.commit()
            logout_user()
            session.clear()
            return redirect(url_for("auth.login"))
    return render_template("settings_delete.html")
