"""应用配置：环境变量优先，其次读取项目根目录的 .env。"""

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def load_env_file(path=None):
    """极简 .env 加载器：KEY=VALUE，已有的环境变量优先。"""
    path = Path(path) if path else BASE_DIR / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


load_env_file()


def _env_bool(name, default):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


class Config:
    # --- 基础 ---
    SITE_NAME = os.environ.get("SITE_NAME", "豆浆论坛")

    # --- 密钥（DATA_ENC_KEY / BIDX_KEY 缺失时由 crypto 层报错）---
    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    DEV_INSECURE_SECRET = not bool(os.environ.get("SECRET_KEY"))

    # --- 路径 ---
    DATA_DIR = Path(os.environ.get("FORUM_DATA_DIR", str(BASE_DIR)))
    DB_PATH = Path(os.environ.get("FORUM_DB", str(DATA_DIR / "forum.db")))
    UPLOAD_DIR = Path(os.environ.get("FORUM_UPLOADS", str(DATA_DIR / "uploads")))

    SQLALCHEMY_DATABASE_URI = "sqlite:///" + str(DB_PATH)
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "connect_args": {"timeout": 15},
        "pool_pre_ping": True,
    }

    # --- 安全 ---
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "None"  # 站点跨域读取 /api/whoami 需要
    # 站点子域（<slug>.sadscn.com）需要把登录 Cookie 带到子域，Worker 才能转发给 /api/site-auth
    # 生产 .env 设 SESSION_COOKIE_DOMAIN=.sadscn.com；本地/测试留空（host-only）
    SESSION_COOKIE_DOMAIN = os.environ.get("SESSION_COOKIE_DOMAIN") or None
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 24 * 7
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_DURATION = 60 * 60 * 24 * 7
    MAX_CONTENT_LENGTH = 22 * 1024 * 1024  # Nginx client_max_body_size 21m，留余量
    WTF_CSRF_TIME_LIMIT = None

    TRUST_PROXY = _env_bool("TRUST_PROXY", False)

    # --- 站点 ---
    SITE_URL = os.environ.get("SITE_URL", "https://90.example.com").rstrip("/")
    # 公开技术文档站（未登录看使用指南时跳转过去）
    DOCS_URL = os.environ.get("DOCS_URL", "https://docs90.sadscn.com").rstrip("/")
    # ClamAV（可选）：clamd 的 host:port，留空则跳过病毒扫描
    CLAMD_ADDRESS = os.environ.get("CLAMD_ADDRESS", "")
    # 本地 http 调试自动关闭 Secure Cookie，HTTPS 部署默认开启
    SESSION_COOKIE_SECURE = _env_bool(
        "SESSION_COOKIE_SECURE", SITE_URL.startswith("https://")
    )
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    PREFERRED_URL_SCHEME = "https" if SITE_URL.startswith("https://") else "http"

    # --- 业务开关 ---
    CODECARD_MIN_ROLE = os.environ.get("CODECARD_MIN_ROLE", "member")
    CODECARD_MAX_BYTES = 50 * 1024

    # --- SMTP ---
    SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
    SMTP_PORT = _env_int("SMTP_PORT", 465)
    SMTP_USER = os.environ.get("SMTP_USER", "").strip()
    SMTP_PASS = os.environ.get("SMTP_PASS", "")
    MAIL_FROM = os.environ.get("MAIL_FROM", "").strip()
    # 密码类邮件（重置等）用这个地址；留空则回退到 MAIL_FROM
    MAIL_FROM_NOREPLY = os.environ.get("MAIL_FROM_NOREPLY", "").strip()

    # --- 限速参数（秒）---
    LOGIN_MAX_FAILURES = 5
    LOGIN_LOCK_SECONDS = 600
    TOTP_MAX_FAILURES = 5
    TOTP_LOCK_SECONDS = 600
    POST_INTERVAL_SECONDS = 15
    REPORT_DAILY_LIMIT = 10

    # --- 名称修改额度（滚动窗口，用户名与昵称共用）---
    NAME_CHANGE_LIMIT = 2
    NAME_CHANGE_WINDOW_MONTHS = 5
