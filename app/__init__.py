"""应用工厂：登录墙、蓝图注册、模板过滤器、错误处理、启动自检。"""

import logging

from flask import (
    Flask,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, logout_user
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import Config
from .crypto import key_check_valid, key_check_value
from .extensions import csrf, db, login_manager
from .models import Board, Meta, Notification, Report, User, utcnow

__all__ = ["create_app", "db"]

OPEN_ENDPOINTS = {
    "auth.login",
    "auth.login_2fa",
    "auth.activate",
    "auth.forgot",
    "auth.reset",
    "auth.register",
    "forum.about",
    "api.whoami",
    "api.site_resolve",
    "api.site_auth",
    "api.site_hit",
    "static",
}

# 2FA 绑定 / 改密期间仍允许访问的端点
ALWAYS_ALLOWED = {"auth.logout", "static"}

# 测试账号（用户名含 test）只读：允许的写操作，以及禁止打开的写页面
GUEST_ALLOWED = {
    "auth.profile",
    "auth.change_password",
    "auth.setup_2fa",
    "auth.delete_account",
    "auth.logout",
    "static",
}

TEST_READONLY_ALLOWED = {"auth.change_password", "auth.setup_2fa", "auth.logout"}
TEST_READONLY_BLOCKED_VIEWS = {"forum.new_topic", "forum.edit_topic", "forum.edit_post"}


def create_app(config_overrides=None):
    app = Flask(__name__, instance_relative_config=False)
    app.config.from_object(Config)
    if config_overrides:
        app.config.update(config_overrides)

    _prepare_dirs(app)
    _configure_logging(app)

    db.init_app(app)
    _enable_sqlite_pragmas()
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "请先登录"
    login_manager.login_message_category = "warn"
    login_manager.session_protection = "strong"
    csrf.init_app(app)

    if app.config.get("TRUST_PROXY"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    _register_blueprints(app)
    _register_hooks(app)
    _register_template_helpers(app)
    _register_error_handlers(app)
    _startup_checks(app)
    return app


def _prepare_dirs(app):
    app.config["UPLOAD_DIR"].mkdir(parents=True, exist_ok=True)
    app.config["DB_PATH"].parent.mkdir(parents=True, exist_ok=True)


_PRAGMAS_READY = False


def _enable_sqlite_pragmas():
    """每条 SQLite 连接都开启外键约束与 WAL（方案 §6.2 的 PRAGMA）。"""
    global _PRAGMAS_READY
    if _PRAGMAS_READY:
        return

    import sqlite3

    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    @event.listens_for(Engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _record):
        if not isinstance(dbapi_connection, sqlite3.Connection):
            return
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    _PRAGMAS_READY = True


def _configure_logging(app):
    level = logging.DEBUG if app.debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # 禁止把明文内容 / 密码 / token / 密钥写进日志：调用点自觉只记录 id 与计数


def _register_blueprints(app):
    from .admin import bp as admin_bp
    from .api import bp as api_bp
    from .attachment import bp as attachment_bp
    from .auth import bp as auth_bp
    from .forum import bp as forum_bp
    from .sitehub import bp as sitehub_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(forum_bp)
    app.register_blueprint(sitehub_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(attachment_bp)
    app.register_blueprint(api_bp)


@login_manager.user_loader
def load_user(user_id):
    from .models import User

    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


def _register_hooks(app):
    @app.before_request
    def login_wall():
        # 定时封禁到期：即使访问的是登录页也要先解封
        if (
            current_user.is_authenticated
            and not current_user.is_active
            and current_user.banned_until
            and utcnow() >= current_user.banned_until
        ):
            current_user.is_active = True
            current_user.banned_until = None
            db.session.commit()
        endpoint = request.endpoint
        if endpoint in OPEN_ENDPOINTS or endpoint is None:
            return None
        if not current_user.is_authenticated:
            # 密码已通过、等待 2FA 的半登录会话：只能去 2FA 页
            if session.get("pending_2fa_uid"):
                return redirect(url_for("auth.login_2fa"))
            return redirect(
                url_for("auth.login", next=request.full_path if request.query_string else request.path)
            )
        if not current_user.is_active:
            # 定时封禁到期自动解封
            if current_user.banned_until and utcnow() >= current_user.banned_until:
                current_user.is_active = True
                current_user.banned_until = None
                db.session.commit()
            else:
                logout_user()
                session.clear()
                return redirect(url_for("auth.login"))
        if current_user.must_change_password:
            if endpoint not in ALWAYS_ALLOWED | {"auth.change_password"}:
                return redirect(url_for("auth.change_password"))
            return None
        if current_user.needs_totp and not current_user.totp_secret:
            if endpoint not in ALWAYS_ALLOWED | {"auth.setup_2fa"}:
                return redirect(url_for("auth.setup_2fa"))
        if current_user.is_authenticated and getattr(current_user, "is_guest", False):
            if endpoint not in GUEST_ALLOWED:
                abort(403)
        if current_user.is_test_account:
            # 测试账号（用户名含 test）只读：能看、不能写，也不能打开编辑/发帖表单
            if endpoint in TEST_READONLY_BLOCKED_VIEWS:
                abort(403)
            if request.method not in ("GET", "HEAD", "OPTIONS") and endpoint not in TEST_READONLY_ALLOWED:
                abort(403)
        return None

    @app.after_request
    def set_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response


def _register_template_helpers(app):
    from .helpers import excerpt, fmt_time, humanize, render_markdown, valid_hex_color
    from .limits import humanize_window

    app.jinja_env.filters["markdown"] = render_markdown
    app.jinja_env.filters["excerpt"] = excerpt
    app.jinja_env.filters["fmt_time"] = fmt_time
    app.jinja_env.filters["humanize"] = humanize
    app.jinja_env.filters["duration"] = humanize_window
    app.jinja_env.filters["is_hex_color"] = valid_hex_color

    @app.context_processor
    def inject_globals():
        unread = 0
        pending = 0
        if current_user.is_authenticated:
            unread = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
            if current_user.is_admin:
                pending = Report.query.filter_by(status="pending").count()
        return {
            "SITE_NAME": app.config["SITE_NAME"],
            "SITE_URL": app.config["SITE_URL"],
            "unread_count": unread,
            "reports_pending": pending,
            "CODECARD_MIN_ROLE": app.config["CODECARD_MIN_ROLE"],
            "REPORT_REASONS": _reasons(),
            "mood_avatar": _mood_avatar(),
            "LICENSE_OPTIONS": _license_options(),
            "LICENSE_LINKS": _license_links(),
            "VISIBILITY_OPTIONS": _visibility_options(),
            "MAX_VISIBILITY_USERS": _max_visibility_users(),
        }


def _reasons():
    from .models import REPORT_REASONS

    return REPORT_REASONS


MOOD_PROFILE_ENDPOINTS = {"forum.user_profile", "auth.profile", "admin.users", "admin.user_limits"}


def _mood_avatar():
    """默认头像的表情：活跃=开心，1~3 分钟未动=疑惑，超过 3 分钟=难过；用户资料页用默认头像。"""
    import time

    if request.endpoint in MOOD_PROFILE_ENDPOINTS:
        return "default"
    now = time.time()
    last = session.get("last_seen")
    if last is None:
        mood = "happy"
    else:
        gap = now - last
        mood = "happy" if gap <= 60 else ("puzzled" if gap <= 180 else "sad")
    session["last_seen"] = now
    return mood


def _license_options():
    from .models import LICENSE_OPTIONS

    return LICENSE_OPTIONS


def _license_links():
    from .models import LICENSE_LINKS

    return LICENSE_LINKS


def _visibility_options():
    from .models import VISIBILITY_OPTIONS

    return VISIBILITY_OPTIONS


def _max_visibility_users():
    from .models import MAX_VISIBILITY_USERS

    return MAX_VISIBILITY_USERS


def _register_error_handlers(app):
    def _render(code, title, message):
        if request.path.startswith("/api/"):
            return jsonify(error=title, message=message), code
        return render_template("error.html", code=code, title=title, message=message), code

    @app.errorhandler(400)
    def bad_request(_err):
        return _render(400, "请求无效", "提交的数据不合法，请检查后重试。")

    @app.errorhandler(403)
    def forbidden(_err):
        if getattr(current_user, "is_authenticated", False) and getattr(
            current_user, "is_guest", False
        ):
            return _render(
                403,
                "访客账号尚未开通",
                "你当前是访客权限，只能访问个人设置；等待站主/管理员开通后再浏览论坛。",
            )
        return _render(403, "没有权限", "你没有权限访问这个页面或执行这个操作。")

    @app.errorhandler(404)
    def not_found(_err):
        if getattr(current_user, "is_authenticated", False) and getattr(
            current_user, "is_guest", False
        ):
            return _render(
                403,
                "访客账号尚未开通",
                "你当前是访客权限，只能访问个人设置；等待站主/管理员开通后再浏览论坛。",
            )
        return _render(404, "页面不存在", "你访问的内容不存在，或已被移除。")

    @app.errorhandler(413)
    def too_large(_err):
        return _render(413, "文件过大", "上传内容超出大小限制。")

    @app.errorhandler(429)
    def too_many(_err):
        return _render(429, "操作过于频繁", "请稍后再试。")

    @app.errorhandler(500)
    def server_error(err):
        app.logger.exception("internal_error: %s", err)
        return _render(500, "服务器错误", "服务出现异常，请稍后重试。")


def _startup_checks(app):
    """建表 + 轻量迁移 + 密钥自检：DATA_ENC_KEY 与数据库不匹配时拒绝启动。"""
    with app.app_context():
        db.create_all()
        _ensure_schema()
        row = db.session.get(Meta, "enc_check")
        if row is None:
            db.session.add(Meta(key="enc_check", value=key_check_value()))
            db.session.commit()
        elif not key_check_valid(row.value):
            raise RuntimeError(
                "DATA_ENC_KEY 与数据库不匹配：拒绝启动。请确认密钥未更换，"
                "或使用 rotate_keys.py 完成轮换。"
            )
    if app.config.get("DEV_INSECURE_SECRET"):
        app.logger.warning("SECRET_KEY 未配置，已使用临时随机值（仅适合本地调试）")


def _ensure_schema():
    """SQLite 轻量迁移：老库补昵称列与限额计数索引，不重建表、不动已有数据。"""
    from sqlalchemy import text

    columns = {row[1] for row in db.session.execute(text("PRAGMA table_info(users)"))}
    if "nickname_enc" not in columns:
        db.session.execute(text("ALTER TABLE users ADD COLUMN nickname_enc BLOB"))
    if "nickname_bidx" not in columns:
        db.session.execute(text("ALTER TABLE users ADD COLUMN nickname_bidx TEXT"))
        db.session.execute(
            text("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_nickname_bidx ON users(nickname_bidx)")
        )
    # 发帖限额按作者 + 时间计数，老库补上这两条索引
    db.session.execute(
        text("CREATE INDEX IF NOT EXISTS idx_topics_author_time ON topics(author_id, created_at)")
    )
    db.session.execute(
        text("CREATE INDEX IF NOT EXISTS idx_posts_author_time ON posts(author_id, created_at)")
    )
    # 站点官方号标记（权限同贡献者，发帖不限量，站主不可管辖）
    for name, ddl in (
        ("is_deleted", "BOOLEAN NOT NULL DEFAULT 0"),
        ("deleted_at", "DATETIME"),
        ("banned_until", "DATETIME"),
    ):
        if name not in columns:
            db.session.execute(text("ALTER TABLE users ADD COLUMN %s %s" % (name, ddl)))
    if "is_official" not in columns:
        db.session.execute(
            text("ALTER TABLE users ADD COLUMN is_official BOOLEAN NOT NULL DEFAULT 0")
        )
        db.session.execute(
            text("CREATE INDEX IF NOT EXISTS idx_users_is_official ON users(is_official)")
        )
    # 帖子协议（NULL = 跟随站点默认）
    topic_columns = {row[1] for row in db.session.execute(text("PRAGMA table_info(topics)"))}
    if "license" not in topic_columns:
        db.session.execute(text("ALTER TABLE topics ADD COLUMN license TEXT"))
    # 版块访问级别（低于 min_role 的用户看不到该版块）
    board_columns = {row[1] for row in db.session.execute(text("PRAGMA table_info(boards)"))}
    if "min_role" not in board_columns:
        db.session.execute(
            text("ALTER TABLE boards ADD COLUMN min_role TEXT DEFAULT 'member'")
        )
    # 帖子可见性（public/private/allow/deny，默认 public）
    if "visibility" not in topic_columns:
        db.session.execute(
            text("ALTER TABLE topics ADD COLUMN visibility TEXT DEFAULT 'public'")
        )
    db.session.commit()
    # 站点：访问级别 / 自定义域名 / 页面内容格式（老库补列，否则 SQL 会报 no such column）
    site_columns = {
        row[1] for row in db.session.execute(text("PRAGMA table_info(sites)"))
    }
    if site_columns:
        if "access" not in site_columns:
            db.session.execute(
                text("ALTER TABLE sites ADD COLUMN access TEXT NOT NULL DEFAULT 'public'")
            )
        if "custom_domain" not in site_columns:
            db.session.execute(text("ALTER TABLE sites ADD COLUMN custom_domain TEXT"))
    page_columns = {
        row[1] for row in db.session.execute(text("PRAGMA table_info(site_pages)"))
    }
    if page_columns and "mode" not in page_columns:
        db.session.execute(
            text("ALTER TABLE site_pages ADD COLUMN mode TEXT NOT NULL DEFAULT 'markdown'")
        )
    db.session.commit()
    # 初始「测试版块」：仅 admin 及以上可见，老库缺失时补上
    if Board.query.filter_by(slug="test").first() is None:
        if Board.query.filter_by(name="测试版块").first() is None:
            db.session.add(
                Board(
                    name="测试版块",
                    slug="test",
                    description="仅管理员可见的测试版块",
                    sort_order=30,
                    min_role="admin",
                )
            )
            db.session.commit()
