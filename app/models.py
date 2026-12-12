"""数据模型：与方案 §6.2 DDL 一一对应；`*_enc` 列由 Encrypted 类型透明加解密。"""

from datetime import datetime, timezone

from flask_login import UserMixin
from sqlalchemy import Index, UniqueConstraint, text
from sqlalchemy.types import LargeBinary, TypeDecorator
from werkzeug.security import check_password_hash, generate_password_hash

from .crypto import aes_decrypt, aes_encrypt, blind_index
from .extensions import db


def utcnow():
    """统一使用「无时区 UTC」，与 SQLite TEXT 时间戳排序一致。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


ROLE_RANK = {"guest": 0, "member": 1, "contributor": 2, "admin": 3, "owner": 4}
ROLE_LABELS = {"guest": "访客", "member": "会员", "contributor": "贡献者", "admin": "管理员", "owner": "站主"}
TITLE_ROLES = ("contributor", "admin", "owner")
BG_ROLES = ("contributor", "admin", "owner")
TFA_ROLES = ("admin", "owner")
# 帖子可见性：public 公开 / private 仅作者与站主管理员 / allow 指定可见 / deny 对部分人隐藏
VISIBILITY_OPTIONS = {
    "public": "公开",
    "private": "私密",
    "allow": "指定可见",
    "deny": "对部分人隐藏",
}
VISIBILITY_VALUES = tuple(VISIBILITY_OPTIONS)
MAX_VISIBILITY_USERS = 20
REPORT_REASONS = {
    "spam": "垃圾广告",
    "abuse": "辱骂攻击",
    "porn": "色情低俗",
    "illegal": "违法信息",
    "privacy": "泄露隐私",
    "other": "其他",
}
REPORT_STATUS_LABELS = {"pending": "待处理", "resolved": "已处理", "dismissed": "已驳回"}

# 帖子协议：None/空 = 跟随站点默认（页脚声明）
LICENSE_OPTIONS = {
    "default": "跟随站点默认（CC BY-NC-SA 4.0）",
    "cc0": "CC0 1.0（公共领域贡献）",
    "cc-by": "CC BY 4.0",
    "cc-by-sa": "CC BY-SA 4.0",
    "cc-by-nc-sa": "CC BY-NC-SA 4.0",
    "cc-by-nc-nd": "CC BY-NC-ND 4.0",
    "arr": "保留所有权利（转载请先联系作者）",
}
LICENSE_LINKS = {
    "cc0": "https://creativecommons.org/publicdomain/zero/1.0/deed.zh-hans",
    "cc-by": "https://creativecommons.org/licenses/by/4.0/deed.zh-hans",
    "cc-by-sa": "https://creativecommons.org/licenses/by-sa/4.0/deed.zh-hans",
    "cc-by-nc-sa": "https://creativecommons.org/licenses/by-nc-sa/4.0/deed.zh-hans",
    "cc-by-nc-nd": "https://creativecommons.org/licenses/by-nc-nd/4.0/deed.zh-hans",
}


class Encrypted(TypeDecorator):
    """透明字段加密：写入 AES-GCM 加密，读出解密。"""

    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        return aes_encrypt(value.encode("utf-8"))

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return aes_decrypt(value).decode("utf-8")


class Meta(db.Model):
    __tablename__ = "meta"

    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.Text, nullable=False)


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column("username_enc", Encrypted, nullable=False)
    username_bidx = db.Column(db.String(64), unique=True, nullable=False)
    nickname = db.Column("nickname_enc", Encrypted)
    nickname_bidx = db.Column(db.String(64), unique=True)
    email = db.Column("email_enc", Encrypted)
    email_bidx = db.Column(db.String(64), unique=True)
    password_hash = db.Column(db.String(256))
    role = db.Column(db.String(16), nullable=False, default="member")
    title = db.Column("title_enc", Encrypted)
    title_color = db.Column(db.String(7))
    totp_secret = db.Column("totp_secret_enc", Encrypted)
    avatar_att_id = db.Column(db.Integer, db.ForeignKey("attachments.id"))
    site_bg_color = db.Column(db.String(7))
    site_bg_att_id = db.Column(db.Integer, db.ForeignKey("attachments.id"))
    profile_bg_att_id = db.Column(db.Integer, db.ForeignKey("attachments.id"))
    is_active = db.Column(db.Boolean, nullable=False, default=False)
    must_change_password = db.Column(db.Boolean, nullable=False, default=False)
    # 站点官方号：权限同贡献者，发帖不受限额约束，站主无权封禁/降级/重置
    is_official = db.Column(
        db.Boolean, nullable=False, default=False, server_default="0", index=True
    )
    # 已注销（保留内容，账号不可再用）
    is_deleted = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    deleted_at = db.Column(db.DateTime)
    # 定时封禁到期时间；NULL 且 is_active=False 表示永久封禁/未激活
    banned_until = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    def set_password(self, raw):
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw):
        return bool(self.password_hash) and check_password_hash(self.password_hash, raw)

    @staticmethod
    def find_by_username(name):
        if not name:
            return None
        return User.query.filter_by(username_bidx=blind_index(name)).first()

    @staticmethod
    def find_by_email(email):
        if not email:
            return None
        return User.query.filter_by(email_bidx=blind_index(email)).first()

    @staticmethod
    def find_by_nickname(name):
        if not name:
            return None
        return User.query.filter_by(nickname_bidx=blind_index(name)).first()

    @staticmethod
    def find_by_login(value):
        """登录 / @提及 的统一入口：先按用户名，再按昵称。"""
        return User.find_by_username(value) or User.find_by_nickname(value)

    @property
    def display_name(self):
        """界面上正常只显示昵称；未设昵称时回退到用户名。"""
        if self.is_deleted:
            return "已注销用户"
        return self.nickname or self.username

    @property
    def is_test_account(self):
        """用户名里含 test（不区分大小写）即测试账号：只读，不能发帖/回帖/修改。"""
        return "test" in (self.username or "").lower()

    # --- 角色 ---
    @property
    def rank(self):
        return ROLE_RANK.get(self.role, 0)

    @property
    def account_state(self):
        """账号状态：deleted / active / banned / pending（未激活）。"""
        if self.is_deleted:
            return "deleted"
        if self.is_active:
            return "active"
        if self.password_hash:
            return "banned"
        return "pending"

    @property
    def state_label(self):
        return {
            "deleted": "已注销",
            "active": "正常",
            "banned": "封禁",
            "pending": "未激活",
        }[self.account_state]

    @property
    def is_guest(self):
        return self.role == "guest"

    @property
    def role_label(self):
        if self.is_deleted:
            return "已注销"
        if self.is_guest:
            return "访客"
        if self.is_official:
            return "官方号"
        if self.is_test_account:
            return "测试账号"
        return ROLE_LABELS.get(self.role, self.role)

    @property
    def is_owner(self):
        return self.role == "owner"

    @property
    def is_admin(self):
        return self.role in ("owner", "admin")

    @property
    def can_have_title(self):
        return self.role in TITLE_ROLES

    @property
    def can_customize_bg(self):
        return self.role in BG_ROLES

    @property
    def needs_totp(self):
        return self.role in TFA_ROLES or bool(self.is_official)

    def can_use_codecard(self, min_role="member"):
        return self.rank >= ROLE_RANK.get(min_role, 1)

    def has_site_background(self):
        return bool(self.site_bg_att_id or self.site_bg_color)


class RecoveryCode(db.Model):
    __tablename__ = "recovery_codes"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    code_hash = db.Column(db.String(64), nullable=False)
    used_at = db.Column(db.DateTime)

    __table_args__ = (Index("idx_recovery_user", "user_id"),)


class EmailToken(db.Model):
    __tablename__ = "email_tokens"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    purpose = db.Column(db.String(16), nullable=False)  # activate / reset
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime)


class Board(db.Model):
    __tablename__ = "boards"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(64), nullable=False, unique=True)
    slug = db.Column(db.String(64), nullable=False, unique=True)
    description = db.Column(db.String(255), nullable=False, default="")
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    # 版块访问级别：member/contributor/admin/owner；低于该角色的用户看不到本版
    min_role = db.Column(db.String(16), nullable=False, default="member")

    @property
    def topic_count(self):
        return Topic.query.filter_by(board_id=self.id, is_deleted=False).count()


class Topic(db.Model):
    __tablename__ = "topics"

    id = db.Column(db.Integer, primary_key=True)
    board_id = db.Column(db.Integer, db.ForeignKey("boards.id"), nullable=False)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    title = db.Column("title_enc", Encrypted, nullable=False)
    content = db.Column("content_enc", Encrypted, nullable=False)
    reply_count = db.Column(db.Integer, nullable=False, default=0)
    is_pinned = db.Column(db.Boolean, nullable=False, default=False)
    is_digest = db.Column(db.Boolean, nullable=False, default=False)
    is_deleted = db.Column(db.Boolean, nullable=False, default=False)
    # 帖子协议：NULL = 跟随站点默认；见 LICENSE_OPTIONS
    license = db.Column(db.String(16))
    # 帖子可见性：public/private/allow/deny；回复继承主题可见性
    visibility = db.Column(db.String(16), nullable=False, default="public")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    last_reply_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        Index("idx_topics_list", "board_id", "is_deleted", "is_pinned", "last_reply_at"),
        Index("idx_topics_author_time", "author_id", "created_at"),
    )

    board = db.relationship("Board", lazy="joined")
    author = db.relationship("User", lazy="joined")

    def is_visible_to(self, user):
        """主题对某用户是否可见（版块门槛由 can_access_board 单独判断）。

        管理员/站主与作者永远可见；public 所有人可见；private 仅前者可见；
        allow 仅名单内可见；deny 仅名单外可见。
        """
        if user is None or not getattr(user, "is_authenticated", False):
            return (self.visibility or "public") == "public"
        if getattr(user, "is_admin", False):
            return True
        if self.author_id == user.id:
            return True
        visibility = self.visibility or "public"
        if visibility == "public":
            return True
        if visibility == "private":
            return False
        if visibility in ("allow", "deny"):
            rows = TopicVisibilityUser.query.filter_by(
                topic_id=self.id, user_id=user.id, kind=visibility
            ).first()
            if visibility == "allow":
                return rows is not None
            return rows is None
        return False


class TopicVisibilityUser(db.Model):
    """主题可见性名单：kind='allow' 指定可见 / kind='deny' 对部分人隐藏。"""

    __tablename__ = "topic_visibility_users"

    id = db.Column(db.Integer, primary_key=True)
    topic_id = db.Column(db.Integer, db.ForeignKey("topics.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    kind = db.Column(db.String(8), nullable=False)  # allow / deny

    __table_args__ = (
        UniqueConstraint("topic_id", "user_id", name="ux_topic_visibility_user"),
        Index("idx_topic_visibility_topic", "topic_id", "kind"),
    )

    user = db.relationship("User", lazy="joined")


class Post(db.Model):
    __tablename__ = "posts"

    id = db.Column(db.Integer, primary_key=True)
    topic_id = db.Column(db.Integer, db.ForeignKey("topics.id"), nullable=False)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    floor = db.Column(db.Integer, nullable=False)
    content = db.Column("content_enc", Encrypted, nullable=False)
    is_deleted = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("topic_id", "floor", name="ux_posts_topic_floor"),
        Index("idx_posts_topic", "topic_id", "floor"),
        Index("idx_posts_author_time", "author_id", "created_at"),
    )

    author = db.relationship("User", lazy="joined")
    topic = db.relationship("Topic", lazy="joined")


class Like(db.Model):
    __tablename__ = "likes"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("posts.id"), primary_key=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class AttachmentTopic(db.Model):
    __tablename__ = "attachment_topics"

    attachment_id = db.Column(
        db.Integer, db.ForeignKey("attachments.id"), primary_key=True
    )
    topic_id = db.Column(db.Integer, db.ForeignKey("topics.id"), primary_key=True)


class TopicLike(db.Model):
    __tablename__ = "topic_likes"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    topic_id = db.Column(db.Integer, db.ForeignKey("topics.id"), primary_key=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


SITE_STATUSES = ("draft", "review", "published", "offline")
MAX_SITES_PER_USER = 2


class Site(db.Model):
    """贡献者创建的静态站点（发布到 Cloudflare Pages）。"""

    __tablename__ = "sites"

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    slug = db.Column(db.String(40), nullable=False, unique=True)
    name = db.Column(db.String(60), nullable=False)
    description = db.Column(db.String(200), default="")
    status = db.Column(db.String(16), nullable=False, default="draft")
    # 访问级别：public 任何人 / member 登录会员 / contributor 贡献者+ / owner 仅站主
    access = db.Column(db.String(16), nullable=False, default="public")
    custom_domain = db.Column(db.String(120))
    domain = db.Column(db.String(120))
    repo_path = db.Column(db.String(120))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    published_at = db.Column(db.DateTime)

    owner = db.relationship("User", lazy="joined")
    pages = db.relationship(
        "SitePage",
        backref="site",
        cascade="all, delete-orphan",
        order_by="SitePage.sort_order",
        lazy="selectin",
    )

    @property
    def url(self):
        return "https://%s.sadscn.com/" % self.slug if self.status == "published" else None

    @property
    def page_count(self):
        return len(self.pages)


class SitePage(db.Model):
    __tablename__ = "site_pages"
    __table_args__ = (db.UniqueConstraint("site_id", "slug", name="ux_site_page_slug"),)

    id = db.Column(db.Integer, primary_key=True)
    site_id = db.Column(db.Integer, db.ForeignKey("sites.id"), nullable=False, index=True)
    slug = db.Column(db.String(60), nullable=False)
    title = db.Column(db.String(120), nullable=False)
    content = db.Column(db.Text, nullable=False, default="")
    mode = db.Column(db.String(16), nullable=False, default="markdown")
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class SiteAsset(db.Model):
    __tablename__ = "site_assets"
    __table_args__ = (db.UniqueConstraint("site_id", "attachment_id", name="ux_site_asset"),)

    id = db.Column(db.Integer, primary_key=True)
    site_id = db.Column(db.Integer, db.ForeignKey("sites.id"), nullable=False, index=True)
    attachment_id = db.Column(db.Integer, db.ForeignKey("attachments.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    site = db.relationship("Site", backref="assets", lazy="selectin")


class SiteHit(db.Model):
    __tablename__ = "site_hits"
    __table_args__ = (db.UniqueConstraint("site_id", "path", name="ux_site_hit"),)

    id = db.Column(db.Integer, primary_key=True)
    site_id = db.Column(db.Integer, db.ForeignKey("sites.id"), nullable=False, index=True)
    path = db.Column(db.String(120), nullable=False, default="/")
    count = db.Column(db.Integer, nullable=False, default=0)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class Favorite(db.Model):
    __tablename__ = "favorites"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), primary_key=True)
    topic_id = db.Column(db.Integer, db.ForeignKey("topics.id"), primary_key=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class Draft(db.Model):
    __tablename__ = "drafts"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    board_id = db.Column(db.Integer, db.ForeignKey("boards.id"))
    title = db.Column("title_enc", Encrypted)
    content = db.Column("content_enc", Encrypted)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (Index("idx_drafts_user", "user_id", "updated_at"),)


class Attachment(db.Model):
    __tablename__ = "attachments"

    id = db.Column(db.Integer, primary_key=True)
    uploader_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    topic_id = db.Column(db.Integer, db.ForeignKey("topics.id"))
    orig_name = db.Column("orig_name_enc", Encrypted, nullable=False)
    stored_name = db.Column(db.String(64), nullable=False, unique=True)
    mime = db.Column(db.String(128), nullable=False)
    size = db.Column(db.Integer, nullable=False)
    kind = db.Column(db.String(16), nullable=False)  # image/file/avatar/site_bg/profile_bg
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class CodeCard(db.Model):
    __tablename__ = "code_cards"

    id = db.Column(db.Integer, primary_key=True)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    topic_id = db.Column(db.Integer, db.ForeignKey("topics.id"), nullable=False)
    post_id = db.Column(db.Integer, db.ForeignKey("posts.id"))  # NULL = 挂在主题首楼
    html = db.Column("html_enc", Encrypted)
    css = db.Column("css_enc", Encrypted)
    js = db.Column("js_enc", Encrypted)
    is_disabled = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (Index("idx_codecards_topic", "topic_id", "post_id"),)

    author = db.relationship("User", lazy="joined")


class Report(db.Model):
    """举报记录：永久保留，系统不提供任何删除接口。"""

    __tablename__ = "reports"

    id = db.Column(db.Integer, primary_key=True)
    reporter_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    target_type = db.Column(db.String(8), nullable=False)  # topic / post
    target_id = db.Column(db.Integer, nullable=False)  # 逻辑外键，内容软删除后可回溯
    reason = db.Column(db.String(16), nullable=False)
    detail = db.Column("detail_enc", Encrypted)
    status = db.Column(db.String(16), nullable=False, default="pending")
    handled_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    handled_at = db.Column(db.DateTime)
    handle_note = db.Column("handle_note_enc", Encrypted)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        Index("idx_reports_status", "status", "created_at"),
        Index("idx_reports_target", "target_type", "target_id"),
    )

    reporter = db.relationship("User", foreign_keys=[reporter_id], lazy="joined")
    handler = db.relationship("User", foreign_keys=[handled_by], lazy="joined")


class Notification(db.Model):
    __tablename__ = "notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    kind = db.Column(db.String(16), nullable=False, default="mention")  # mention / report
    topic_id = db.Column(db.Integer, db.ForeignKey("topics.id"))  # 首楼 @ 用
    post_id = db.Column(db.Integer, db.ForeignKey("posts.id"))
    report_id = db.Column(db.Integer, db.ForeignKey("reports.id"))
    is_read = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "post_id", name="ux_notify_user_post"),
        UniqueConstraint("user_id", "report_id", name="ux_notify_user_report"),
        Index("idx_notify_user", "user_id", "is_read", "created_at"),
    )

    actor = db.relationship("User", foreign_keys=[actor_id], lazy="joined")
    report = db.relationship("Report", lazy="joined")
    post = db.relationship("Post", lazy="joined")
    topic = db.relationship("Topic", lazy="joined")

    @property
    def url(self):
        if self.kind == "report" and self.report_id:
            return "/admin/reports"
        if self.post_id:
            return "/topic/%s#floor-%s" % (self.post.topic_id, self.post.floor) if self.post else "/"
        if self.topic_id:
            return "/topic/%s" % self.topic_id
        return "/"


class NameChange(db.Model):
    """改名记录：只存「谁、改的是用户名还是昵称、什么时候」，用于改名配额与审计。"""

    __tablename__ = "name_changes"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    kind = db.Column(db.String(16), nullable=False)  # username / nickname
    changed_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (Index("idx_name_changes_user", "user_id", "changed_at"),)


class PostLimit(db.Model):
    """发帖限额：管理员限定「某用户 × 某版面」在滚动时间窗内最多发几帖。

    board_id 为空表示全站规则；同一用户按「版面规则优先于全站规则」生效。
    """

    __tablename__ = "post_limits"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    board_id = db.Column(db.Integer, db.ForeignKey("boards.id"))  # NULL = 全站
    max_posts = db.Column(db.Integer, nullable=False)
    window_seconds = db.Column(db.Integer, nullable=False)
    is_enabled = db.Column(db.Boolean, nullable=False, default=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # (user_id, board_id) 唯一；SQLite 视 NULL 互不相等，全站规则另用部分唯一索引兜底
        Index("ux_post_limits_user_board", "user_id", "board_id", unique=True),
        Index(
            "ux_post_limits_global",
            "user_id",
            unique=True,
            sqlite_where=text("board_id IS NULL"),
        ),
        Index("idx_post_limits_board", "board_id"),
    )

    board = db.relationship("Board")
    user = db.relationship("User", foreign_keys=[user_id])


def soft_delete_user(user):
    """注销账号：停止登录、清掉敏感信息，保留用户名与历史内容（显示为已注销用户）。"""
    user.is_active = False
    user.is_deleted = True
    user.deleted_at = utcnow()
    user.email = None
    user.email_bidx = None
    user.totp_secret = None
    user.avatar_att_id = None
    RecoveryCode.query.filter_by(user_id=user.id).delete()
    return user


class BoardLimit(db.Model):
    """版面 / 角色发帖限额：不指定具体用户，按版面或角色整体生效。

    - board_id 为空 → 全站；否则只在该版面生效
    - role 为空 → 该范围内所有用户；否则只对该角色生效
    优先级（高 → 低）：指定用户规则 > 角色规则 > 全部用户规则；版面规则高于全站规则。
    """

    __tablename__ = "board_limits"

    id = db.Column(db.Integer, primary_key=True)
    board_id = db.Column(db.Integer, db.ForeignKey("boards.id"))  # NULL = 全站
    role = db.Column(db.String(16))  # NULL = 全部用户；否则 member/contributor/admin/owner
    max_posts = db.Column(db.Integer, nullable=False)
    window_seconds = db.Column(db.Integer, nullable=False)
    is_enabled = db.Column(db.Boolean, nullable=False, default=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # SQLite 视 NULL 互不相等，唯一性在应用层兜底；这里只加速按版面查询
        Index("idx_board_limits_board", "board_id"),
        Index("ux_board_limits_scope", "board_id", "role", unique=True),
    )

    board = db.relationship("Board")

